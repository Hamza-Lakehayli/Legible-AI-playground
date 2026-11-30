"""Capture a portable copy of the Python modules used by the workflow worker."""

import json
from functools import lru_cache
from pathlib import Path

from .builder import AgentSpec, WorkflowGraph
from .config import get_settings

_APP = Path(__file__).resolve().parent


@lru_cache
def _workflow_modules() -> str:
    paths = ("builder.py", "config.py", "db.py", "demos/governed_agent.py", "model_requests.py")
    modules = []
    for path in paths:
        lines = (_APP / path).read_text(encoding="utf-8").splitlines(keepends=True)
        modules.append(f"    {'app/' + path!r}: (\n" + "".join(f"        {line!r}\n" for line in lines) + "    ),")
    return "\n".join(modules)


def workflow_source(graph: WorkflowGraph, agents: dict[str, AgentSpec]) -> str:
    settings = get_settings()
    # Only execution settings needed for parity. Credentials and hosted URLs
    # are never read into the artifact; the local process supplies its own key.
    spec = json.dumps({
        "graph": graph.model_dump(mode="json"),
        "agents": {key: value.model_dump(mode="json") for key, value in agents.items()},
        "model": settings.nvidia_model,
        "fallback_model": settings.fallback_model,
        "budget": settings.model_request_budget_seconds,
    }, indent=2)
    manifest = "\n".join(f"    {line!r}" for line in spec.splitlines(keepends=True))
    return f'''# Legible workflow snapshot. Python 3.13.
# Install: python -m pip install langgraph==1.2.24 langchain-core==1.8.5 "pydantic-settings>=2.6" "asyncpg>=0.30" "httpx>=0.28"
# Set NVIDIA_API_KEY in your environment. Tools use seeded mock data only.
import asyncio
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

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

    settings = get_settings()
    settings.nvidia_model = spec["model"]
    settings.fallback_model = spec["fallback_model"]
    settings.model_request_budget_seconds = spec["budget"]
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
    await execute_workflow(run_id, task, graph, agents, emit, set_status, local_approval=approve)
    return outcome


if __name__ == "__main__":
    with TemporaryDirectory(prefix="legible-workflow-") as directory:
        for path, source in MODULES.items():
            file = Path(directory, path)
            file.parent.mkdir(parents=True, exist_ok=True)
            (file.parent / "__init__.py").touch()
            file.write_text(source, encoding="utf-8")
        sys.path.insert(0, directory)
        raise SystemExit(asyncio.run(run_local()))
'''
