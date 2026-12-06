import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

from app import builder
from app.builder import AgentSpec, WorkflowGraph
from app.guardrails import Policy
from app.provider_routing import PinnedRoute, RunInference
from app.workflow_source import workflow_source


def _export_python():
    return os.environ.get("LEGIBLE_EXPORT_PYTHON", sys.executable)


def test_provider_snapshot_executes_with_local_key_and_no_connection_binding(tmp_path, monkeypatch):
    authenticated = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            authenticated.append(self.headers.get("Authorization") == "Bearer fixture-local-recipient")
            data = json.dumps({"model": request["model"],
                               "choices": [{"message": {"content": "Portable provider fixture."}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    graph = WorkflowGraph.model_validate({
        "nodes": [{"id": "start", "type": "start"}, {"id": "model", "type": "llm", "config": {"prompt": "{{input}}"}},
                  {"id": "end", "type": "end"}],
        "edges": [{"id": "a", "source": "start", "target": "model"}, {"id": "b", "source": "model", "target": "end"}],
    })
    connection = "c842d0fc-7c7b-414a-ae4d-2c8686dc8031"
    export = workflow_source(graph, {}, inference=RunInference(mode="byok", connection=connection, generation=9, routes=[
        PinnedRoute(provider_id="openai", model_id="fixture-openai", revision="fixture", upstream=None, serving_name=None,
                    max_input_tokens=8192, max_output_tokens=1000),
    ]))
    assert connection not in export and "fixture-local-recipient" not in export
    script = tmp_path / "provider-workflow.py"
    script.write_text(export, encoding="utf-8")
    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        monkeypatch.setenv("LEGIBLE_LOCAL_FIXTURE_BASE", f"http://127.0.0.1:{server.server_port}/v1")
        monkeypatch.setenv("OPENAI_API_KEY", "fixture-local-recipient")
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            result = subprocess.run([_export_python(), str(script)], input="Synthetic export\n",
                                    text=True, capture_output=True, timeout=30, cwd=tmp_path)
        finally:
            server.shutdown()
            worker.join()
    assert result.returncode == 0, result.stderr
    assert authenticated == [True]
    assert "Portable provider fixture." in result.stdout


@pytest.mark.parametrize(("task", "answer", "exit_code"), [
    ("Refund order 4821", "y", 0), ("Refund order 4821", "n", 1),
    ("Test synthetic-export@example.test", "y", 1),
])
def test_copied_workflow_runs_with_local_approval(tmp_path, task, answer, exit_code):
    graph = WorkflowGraph.model_validate({
        "nodes": [
            {"id": "start", "type": "start"},
            {
                "id": "refund",
                "type": "tool",
                "config": {
                    "tool": "orders.refund",
                    "approval": "auto",
                    "arguments": {"order_id": "4821", "amount": "49.90"},
                },
            },
            {"id": "end", "type": "end"},
        ],
        "edges": [
            {"id": "a", "source": "start", "target": "refund"},
            {"id": "b", "source": "refund", "target": "end"},
        ],
    })
    script = tmp_path / "workflow.py"
    source = workflow_source(graph, {}, policy=Policy(pii_mode="block", require_refund_approval=True))
    script.write_text(source, encoding="utf-8")
    snapshot = {}
    exec(compile(source, str(script), "exec"), snapshot)
    assert snapshot["MODULES"]["app/builder.py"] == Path(builder.__file__).read_text(encoding="utf-8")

    result = subprocess.run(
        [_export_python(), str(script)],
        cwd=tmp_path,
        input=f"{task}\n{answer}\n",
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == exit_code, result.stderr
    if "@" in task:
        assert "Approve?" not in result.stdout
        assert "guardrail blocked" in result.stderr and task not in result.stderr
        return
    assert "Approve?" in result.stdout
    if exit_code:
        assert "not executed" in result.stderr
        assert '"refund_id"' not in result.stdout
    else:
        assert '"success": true' in result.stdout


def test_copied_agent_workflow_runs_model_tools_and_branch(tmp_path, monkeypatch):
    requests = []
    responses = iter([
        {
            "role": "assistant", "content": None,
            "tool_calls": [{
                "id": "refund_call", "type": "function",
                "function": {
                    "name": "orders_refund",
                    "arguments": '{"order_id":"4821","amount":"49.90"}',
                },
            }],
        },
        {"role": "assistant", "content": "The mock refund succeeded."},
        {"role": "assistant", "content": "Refund reviewed."},
    ])

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            body = json.dumps({"choices": [{"message": next(responses)}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    graph = WorkflowGraph.model_validate({
        "nodes": [
            {"id": "start", "type": "start"},
            {"id": "agent", "type": "agent", "config": {"agentId": "triage"}},
            {"id": "branch", "type": "decision", "config": {
                "mode": "contains", "value": "refund", "trueLabel": "  refund  ", "falseLabel": " ",
            }},
            {"id": "summary", "type": "llm", "config": {"prompt": "Summarize: {{last}}"}},
            {"id": "end", "type": "end"},
        ],
        "edges": [
            {"id": "a", "source": "start", "target": "agent"},
            {"id": "b", "source": "agent", "target": "branch"},
            {"id": "c", "source": "branch", "target": "summary", "label": " REFUND "},
            {"id": "d", "source": "branch", "target": "end", "label": " DEFAULT "},
            {"id": "e", "source": "summary", "target": "end"},
        ],
    })
    agent = AgentSpec(name="Triage", system_prompt="Use mock tools.", tools=["orders.refund"])
    script = tmp_path / "workflow.py"
    script.write_text(workflow_source(graph, {"triage": agent}), encoding="utf-8")
    requirements = subprocess.run(
        [_export_python(), str(script), "--requirements"],
        cwd=tmp_path, capture_output=True, text=True, check=True, timeout=10,
    ).stdout.splitlines()
    assert "langgraph==1.2.24" in requirements
    assert all("==" in line for line in requirements)

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
        monkeypatch.setenv("NVIDIA_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
        monkeypatch.setenv("NVIDIA_API_KEY", "local-fixture")
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            result = subprocess.run(
                [_export_python(), str(script)],
                cwd=tmp_path, input="Review refund\n y\n",
                capture_output=True, text=True, timeout=30,
            )
        finally:
            server.shutdown()
            worker.join()
    assert result.returncode == 0, result.stderr
    assert "Approve?" in result.stdout
    assert "Refund reviewed." in result.stdout
    assert '"success": true' in requests[1]["messages"][-1]["content"]
    assert requests[2]["messages"][-1]["content"] == "Summarize: The mock refund succeeded."
