"""Capture a portable copy of the Python modules used by the workflow worker."""

import json
from functools import lru_cache
from pathlib import Path

from .builder import AgentSpec, WorkflowGraph
from .config import get_settings
from .guardrails import BASELINE, Policy

_APP = Path(__file__).resolve().parent

_LOCAL_REQUIREMENTS = """\
annotated-types==0.8.0
anyio==4.16.0
asyncpg==0.32.0
certifi==2026.11.20
charset-normalizer==3.5.3
distro==1.9.0
h11==0.16.0
httpcore==1.0.9
httpcore2==2.17.0
httpx==0.29.0
httpx2==2.17.0
idna==3.20
jsonpatch==1.48
jsonpointer==3.12
langchain-core==1.8.5
langchain-protocol==0.0.22
langgraph==1.2.24
langgraph-checkpoint==4.3.2
langgraph-prebuilt==1.1.3
langgraph-sdk==0.4.14
langsmith==0.16.3
orjson==3.13.0
ormsgpack==1.13.1
packaging==26.4
pydantic==2.14.4
pydantic-settings==2.16.3
pydantic-core==2.50.5
python-dotenv==1.2.4
PyYAML==6.0.4
requests==2.34.2
requests-toolbelt==1.0.0
sniffio==1.3.1
tenacity==9.2.1
truststore==0.10.5
typing-inspection==0.4.5
typing-extensions==4.16.0
urllib3==2.8.0
uuid-utils==0.20.0
websockets==17.4
xxhash==4.1.0
zstandard==0.25.0
"""


@lru_cache
def _workflow_modules() -> str:
    paths = ("builder.py", "config.py", "db.py", "demos/governed_agent.py", "guardrails.py",
             "model_requests.py", "providers/__init__.py")
    modules = []
    for path in paths:
        lines = (_APP / path).read_text(encoding="utf-8").splitlines(keepends=True)
        modules.append(f"    {'app/' + path!r}: (\n" + "".join(f"        {line!r}\n" for line in lines) + "    ),")
    return "\n".join(modules)


def workflow_source(graph: WorkflowGraph, agents: dict[str, AgentSpec], *, policy: Policy = BASELINE, inference=None) -> str:
    settings = get_settings()
    # Only execution settings needed for parity. Credentials and hosted URLs
    # are never read into the artifact; the local process supplies its own key.
    spec = json.dumps({
        "graph": graph.model_dump(mode="json"),
        "agents": {key: value.model_dump(mode="json") for key, value in agents.items()},
        "model": settings.nvidia_model,
        "fallback_model": settings.fallback_model,
        "budget": settings.model_request_budget_seconds,
        "guardrails": policy.snapshot(),
        **({"inference": {
            "funding_mode": inference.mode,
            "routes": [route.model_dump() for route in inference.routes],
            "overrides": [route.model_dump() for route in inference.overrides],
        }} if inference else {}),
    }, indent=2)
    manifest = "\n".join(f"    {line!r}" for line in spec.splitlines(keepends=True))
    key_name = f"{inference.routes[0].provider_id.upper()}_API_KEY" if inference else "NVIDIA_API_KEY"
    return f'''# Legible workflow snapshot. Python 3.13.
# Print pinned dependencies: python workflow.py --requirements
# Set {key_name} in your environment. Tools use seeded mock data only.
import asyncio
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

REQUIREMENTS = {_LOCAL_REQUIREMENTS!r}

MANIFEST = (
{manifest}
)

# Verbatim source modules from the hosted workflow worker.
MODULES = {{
{_workflow_modules()}
}}


async def run_local():
    spec = json.loads(MANIFEST)
    from app.builder import AgentSpec, WorkflowGraph, execute_workflow
    from app.config import get_settings
    from app.guardrails import GuardrailBlocked, Guardrails, Policy, enforcement
    from app.model_requests import DispatchTarget, ProviderUnavailable, inference_targets
    from app.providers import ChatAdapter, ENDPOINTS
    from langsmith import tracing_context

    settings = get_settings()
    settings.nvidia_model = spec["model"]
    settings.fallback_model = spec["fallback_model"]
    settings.model_request_budget_seconds = spec["budget"]
    route_token = None
    if "inference" in spec:
        # A local copy always uses the recipient's account, never Legible's.
        # Pin the original primary; opting into charging another account is
        # deliberately not automatic in the standalone launcher.
        route = spec["inference"]["routes"][0]
        provider = route["provider_id"]

        async def authorize(_max_tokens):
            key = os.environ.get(provider.upper() + "_API_KEY")
            if not key:
                raise ProviderUnavailable("Set your own " + provider.upper() + "_API_KEY to run this snapshot.")
            return key, None

        endpoint = ENDPOINTS[provider]
        fixture = os.environ.get("LEGIBLE_LOCAL_FIXTURE_BASE")
        if fixture:
            from urllib.parse import urlsplit
            parts = urlsplit(fixture)
            if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "::1") or parts.username or parts.password:
                raise SystemExit("The local fixture endpoint must use HTTP loopback.")
            endpoint = fixture.rstrip("/")
        def target(pinned, override=False):
            adapter = ChatAdapter(provider, endpoint, pinned["upstream"], pinned["serving_name"])
            return DispatchTarget(pinned["model_id"], adapter, pinned["max_input_tokens"],
                                  pinned["max_output_tokens"], authorize, override=override)

        route_token = inference_targets.set((target(route), *(target(pinned, True) for pinned in spec["inference"]["overrides"])))
    graph = WorkflowGraph.model_validate(spec["graph"])
    agents = {{key: AgentSpec.model_validate(value) for key, value in spec["agents"].items()}}
    run_id = uuid4().hex
    outcome = 1

    async def emit(_run_id, kind, payload):
        nonlocal outcome
        if kind == "run.completed":
            print(payload["output"])
            outcome = 0
        elif kind in ("run.failed", "run.expired"):
            print(payload["message"], file=sys.stderr)
        return payload

    async def set_status(_run_id, _status, **_options):
        pass

    async def approve(_run_id, _workspace, _user, tool, arguments, emit, _status, *, node=None):
        approval_id = uuid4().hex
        await emit(run_id, "approval.required", {{"approval_id": approval_id, "tool": tool, "arguments": arguments, "node": node}})
        print("Review:", tool, json.dumps(arguments))
        edited = None
        try:
            answer = (await asyncio.to_thread(input, "Approve? [y/N/e to edit] ")).strip().lower()
            decision = {{"y": "approved", "e": "edited"}}.get(answer, "rejected")
            if decision == "edited":
                edited = json.loads(await asyncio.to_thread(input, "Replacement arguments (JSON): "))
                if not isinstance(edited, dict):
                    raise ValueError("Replacement arguments must be an object.")
        except (EOFError, ValueError):
            decision = "rejected"
        await emit(run_id, "approval.resolved", {{"approval_id": approval_id, "decision": decision, "node": node}})
        return decision, edited

    task = input("Workflow input: ").strip()
    if not 1 <= len(task) <= 5000:
        raise SystemExit("Enter a workflow input of 1–5000 characters.")
    guard = Guardrails(Policy(**spec["guardrails"]))
    try:
        with enforcement(guard), tracing_context(enabled=False):
            task = guard.scan(task, "admission", free_text=lambda _: True)
            await execute_workflow(run_id, task, graph, agents, emit, set_status, local_approval=approve)
    except GuardrailBlocked as exc:
        print(str(exc), file=sys.stderr)
    finally:
        if route_token is not None:
            inference_targets.reset(route_token)
    return outcome


if __name__ == "__main__":
    if sys.argv[1:] == ["--requirements"]:
        print(REQUIREMENTS, end="")
        raise SystemExit(0)
    with TemporaryDirectory(prefix="legible-workflow-") as directory:
        for path, source in MODULES.items():
            file = Path(directory, path)
            file.parent.mkdir(parents=True, exist_ok=True)
            (file.parent / "__init__.py").touch()
            file.write_text(source, encoding="utf-8")
        sys.path.insert(0, directory)
        raise SystemExit(asyncio.run(run_local()))
'''
