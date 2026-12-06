"""Exercise three real runtime workers over HTTP on an isolated staging stack."""

import argparse
import asyncio
import base64
import json
import math
import os
from contextlib import aclosing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
import subprocess
import sys
from threading import Event, Lock, Thread
import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


TERMINAL = {"run.completed", "run.failed", "run.expired", "run.cancelled"}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def encoded(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def issue_fixture_token(key, workspace, *, purpose="run"):
    now = int(time.time())
    body = json.dumps({
        "sub": str(uuid4()), "ws": workspace, "demo": "governed-agent",
        "iat": now, "exp": now + (300 if purpose == "run" else 30),
        "aud": "legible-runtime", "purpose": purpose,
        "jti": str(uuid4()), "plan": "free", "limits": {"runs_per_week": 10},
    }).encode()
    return f"{encoded(body)}.{encoded(key.sign(body))}"


class ProviderFixture:
    def __init__(self):
        self.lock = Lock()
        self.release = Event()
        self.three_entered = Event()
        self.timings = {}
        self.in_flight = 0
        self.peak = 0

    def reset(self):
        with self.lock:
            require(self.in_flight == 0, "Previous provider requests are still active")
            self.release.clear()
            self.three_entered.clear()
            self.timings.clear()
            self.peak = 0

    def reply(self, identifier):
        with self.lock:
            require(identifier not in self.timings, "Unexpected repeated model request")
            self.timings[identifier] = [time.monotonic()]
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)
            if self.in_flight == 3:
                self.three_entered.set()
        try:
            require(self.release.wait(timeout=15), "Provider barrier timed out")
        finally:
            with self.lock:
                self.timings[identifier].append(time.monotonic())
                self.in_flight -= 1

    @contextmanager
    def serve(self):
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                if self.path != "/v1/chat/completions":
                    self.send_error(404)
                    return
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                try:
                    fixture.reply(body["messages"][-1]["content"])
                except RuntimeError:
                    self.send_error(503)
                    return
                result = json.dumps({
                    "model": "fixture", "choices": [{"message": {"content": "Reviewed seeded order."}}],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 4},
                }).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(result)))
                self.end_headers()
                self.wfile.write(result)

            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                yield f"http://127.0.0.1:{server.server_port}/v1"
            finally:
                self.release.set()
                server.shutdown()
                worker.join()


def workflow(marker, *, approval):
    nodes = [
        {"id": "start", "type": "start"},
        {"id": "model", "type": "llm", "config": {"prompt": marker}},
    ]
    if approval:
        nodes.append({
            "id": "refund", "type": "tool",
            "config": {"tool": "orders.refund", "approval": "ask",
                       "arguments": {"order_id": "4821", "amount": "49.90"}},
        })
    nodes.append({"id": "end", "type": "end"})
    edges = [
        {"id": f"edge-{index}", "source": source["id"], "target": target["id"]}
        for index, (source, target) in enumerate(zip(nodes, nodes[1:]))
    ]
    return {
        "request_id": str(uuid4()), "kind": "workflow", "input": "Review seeded order 4821.",
        "graph": {"name": "Refund concurrency check", "nodes": nodes, "edges": edges},
    }


def headers(token, cursor=0):
    return {"Authorization": f"Bearer {token}", "Last-Event-ID": str(cursor)}


async def events(client, run_id, token, cursor=0, opened=None):
    async with client.stream("GET", f"/runs/{run_id}/events", headers=headers(token, cursor)) as response:
        require(response.status_code == 200, f"SSE returned HTTP {response.status_code}")
        if opened:
            opened.set()
        async for line in response.aiter_lines():
            if line.startswith("data: "):
                yield json.loads(line[6:])


async def observe(client, run_id, token, started, opened, other_runs=None):
    seen = []
    cursor = 0
    first = None
    approval_time = None
    model_window = {}
    revision = None
    for attempt in range(2):
        approval_id = None
        async with aclosing(events(client, run_id, token, cursor, opened)) as stream:
            async for event in stream:
                if "seq" not in event:
                    require(event.get("status") == "completed" and seen.count("run.completed") == 1,
                            f"Expected one completed terminal event for {run_id}: {seen}")
                    require(seen.count("tool.completed") == int(other_runs is not None),
                            f"Unexpected tool effect count for {run_id}: {seen}")
                    require(set(model_window) == {"entered", "completed"}, "Missing model step timing")
                    return {"run": run_id, "first_event_s": first, "completed_s": time.monotonic() - started,
                            "approval_s": approval_time, "model_step_ts": model_window, "policy_revision": revision}
                require(event.get("run_id") == run_id and event.get("seq") == cursor + 1,
                        f"Duplicate or missing event after {cursor} for {run_id}")
                cursor = event["seq"]
                kind = event["type"]
                seen.append(kind)
                if kind == "run.started":
                    revision = event["payload"].get("guardrail_revision")
                if first is None:
                    first = time.monotonic() - started
                if kind in TERMINAL and kind != "run.completed":
                    raise RuntimeError(f"{run_id} ended with {kind}")
                if kind == "workflow.step" and event["payload"]["node_id"] == "model" and event["payload"]["status"] == "entered":
                    model_window["entered"] = event["ts"]
                if kind == "model.completed":
                    model_window["completed"] = event["ts"]
                if kind == "approval.required":
                    require(other_runs is not None and approval_time is None, "Unexpected approval")
                    approval_time = time.monotonic() - started
                    approval_id = event["payload"]["approval_id"]
                    break
        if attempt != 0 or approval_id is None:
            break
        # Let both independent runs finish while the approval remains pending.
        await asyncio.gather(*other_runs)
        decision = await client.post(f"/approvals/{approval_id}", headers=headers(token),
                                     json={"decision": "approved"})
        require(decision.status_code == 200, f"Approval returned HTTP {decision.status_code}")
    raise RuntimeError(f"SSE ended before completion for {run_id}")


async def batch(client, tokens, fixture=None):
    marker = f"Summarize seeded order only. Verification batch {uuid4()}"
    bodies = [workflow(f"{marker} / {index}", approval=index == 0) for index in range(len(tokens))]

    async def start(index):
        began = time.monotonic()
        response = await client.post("/runs", headers=headers(tokens[index]), json=bodies[index])
        require(response.status_code == 201, f"Admission {index + 1} returned HTTP {response.status_code}")
        return response.json()["run_id"], began, time.monotonic() - began

    if fixture:
        fixture.reset()
    async with asyncio.TaskGroup() as group:
        admissions = [group.create_task(start(index)) for index in range(3)]
    runs = [admission.result() for admission in admissions]
    require(len({run[0] for run in runs}) == 3, "Admissions must return distinct run IDs")
    opened = [asyncio.Event() for _ in runs]
    async with asyncio.TaskGroup() as group:
        workers = [
            group.create_task(observe(client, runs[index][0], tokens[index], runs[index][1], opened[index]))
            for index in (1, 2)
        ]
        workers.insert(0, group.create_task(observe(
            client, runs[0][0], tokens[0], runs[0][1], opened[0], tuple(workers)
        )))
        if fixture:
            await asyncio.gather(*(signal.wait() for signal in opened))
            require(await asyncio.to_thread(fixture.three_entered.wait, 10), "Three model requests did not overlap")
            try:
                overflow = await client.post("/runs", headers=headers(tokens[3]), json=bodies[3])
                require(overflow.status_code == 503 and overflow.headers.get("Retry-After") == "5"
                        and overflow.json()["detail"]["code"] == "run_capacity", "Fourth run was not refused")
                repeated, _, _ = await start(0)
                require(repeated == runs[0][0], "Same-ID retry created another run")
            finally:
                fixture.release.set()
    output = [dict(worker.result(), admission_s=run[2]) for worker, run in zip(workers, runs)]
    if fixture:
        require(fixture.peak == len(fixture.timings) == 3, "Expected exactly three overlapping model calls")
        for index, result in enumerate(output):
            entered, left = fixture.timings[f"{marker} / {index}"]
            result["provider_start_s"] = entered - runs[index][1]
            result["provider_end_s"] = left - runs[index][1]
    return output


async def verify(url, fixture=None, key=None):
    async with httpx.AsyncClient(base_url=url, timeout=320, trust_env=False) as client:
        async with asyncio.timeout(20):
            while True:
                try:
                    if (await client.get("/healthz", timeout=1)).is_success:
                        break
                except httpx.RequestError:
                    pass
                await asyncio.sleep(0.1)
        for topology in ("shared", "split"):
            results = []
            for number in range(10 if fixture else 1):
                if fixture:
                    count = 4 if topology == "split" else 1
                    workspaces = [str(uuid4()) for _ in range(count)]
                    if number % 2:
                        for workspace in workspaces:
                            response = await client.put("/workspace-guardrails", headers=headers(
                                issue_fixture_token(key, workspace, purpose="policy:write"),
                            ), json={"pii_mode": "block", "require_refund_approval": True, "revision": 0})
                            require(response.status_code == 200, "Could not initialize strict fixture workspace")
                    tokens = [issue_fixture_token(key, workspace) for workspace in workspaces] * (4 // count)
                else:
                    tokens = json.loads(os.environ[f"LEGIBLE_SMOKE_{topology.upper()}_TOKENS"])
                    require(isinstance(tokens, list) and len(tokens) == 3
                            and all(isinstance(token, str) for token in tokens), "Expected three staging tokens")
                async with asyncio.timeout(25 if fixture else 330):
                    output = await batch(client, tokens, fixture)
                if fixture:
                    require(all(run["policy_revision"] == number % 2 for run in output), "Wrong pinned fixture policy")
                results.extend(output)
                print(json.dumps({"topology": topology, "batch": number + 1, "runs": output}), flush=True)
            if fixture:
                def p95(field):
                    return sorted(result[field] for result in results)[math.ceil(len(results) * .95) - 1]

                admission, first = p95("admission_s"), p95("first_event_s")
                print(f"{topology}: {len(results)} completed; peak_in_flight=3; "
                      f"p95 admission={admission:.3f}s, p95 first event={first:.3f}s")
                require(admission < 2 and first < 3, "Fixture p95 exceeds the staging targets")
            else:
                windows = [result["model_step_ts"] for result in results]
                require(max(window["entered"] for window in windows) < min(window["completed"] for window in windows),
                        f"No three-way model-step overlap in the {topology} run")
                print(f"{topology}: 3 completed with overlapping model steps; upstream timings require provider metrics")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fixture", action="store_true", help="Start a loopback runtime and fake provider")
    mode.add_argument("--provider-smoke", action="store_true", help="Use an authorized isolated staging provider")
    parser.add_argument("--port", type=int, default=8017)
    args = parser.parse_args()
    url = f"http://127.0.0.1:{args.port}"
    if args.provider_smoke:
        require(os.environ.get("LEGIBLE_AUTHORIZE_PROVIDER_SMOKE") == "true", "Explicit smoke authorization required")
        asyncio.run(verify(url))
        return

    db = urlsplit(os.environ["DATABASE_URL"])
    require(db.hostname == "127.0.0.1" and db.path == "/legible_test",
            "The fixture requires a loopback database named legible_test")
    with socket.socket() as probe:
        require(probe.connect_ex(("127.0.0.1", args.port)) != 0, "Choose an unused fixture port")
    key = Ed25519PrivateKey.generate()
    fixture = ProviderFixture()
    with fixture.serve() as provider:
        env = {**os.environ, "RUNTIME_TOKEN_PUBLIC_KEY": encoded(key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )), "MAX_ACTIVE_RUNS": "3", "MAX_ACTIVE_RUNS_PER_WORKSPACE": "3",
            "NVIDIA_BASE_URL": provider, "NVIDIA_API_KEY": "fixture", "NVIDIA_MODEL": "fixture",
            "FALLBACK_MODEL": "fixture", "MODEL_REQUEST_BUDGET_SECONDS": "20", "LEGACY_INFERENCE_ENABLED": "true",
            "HOSTED_MODEL_RATES": json.dumps({"fixture": {
                "input_microusd_per_million": 1_000_000, "output_microusd_per_million": 1_000_000,
                "max_billable_input_tokens": 1000, "max_billable_output_tokens": 1000,
            }}),
            "HOSTED_RUN_BUDGET_MICROUSD": "10000", "HOSTED_WORKSPACE_MONTH_BUDGET_MICROUSD": "100000",
            "HOSTED_GLOBAL_MONTH_BUDGET_MICROUSD": "10000000"}
        with subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
             "--port", str(args.port), "--workers", "1", "--log-level", "warning"],
            cwd=Path(__file__).resolve().parents[1], env=env,
        ) as process:
            try:
                asyncio.run(verify(url, fixture, key))
            finally:
                process.terminate()


if __name__ == "__main__":
    try:
        main()
    except ExceptionGroup as errors:
        # Individual failures above intentionally contain no tokens or payloads.
        raise SystemExit(str(errors.exceptions[0])) from None
