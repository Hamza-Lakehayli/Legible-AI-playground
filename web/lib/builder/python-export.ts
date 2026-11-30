import { validateWorkflow, type WorkflowSpec } from "./schema";

export const PYTHON_EXPORT_INSTALL = "python -m pip install langgraph==1.2.24 langchain-openai==1.8.5";

/** First migration slice: linear model calls only. Never drop unsupported nodes. */
export function exportPythonWorkflow(graph: WorkflowSpec): { source: string } | { error: string } {
  const issues = validateWorkflow(graph);
  if (issues.length) return { error: issues[0] };
  const byId = new Map(graph.nodes.map((node) => [node.id, node]));
  const prompts: string[] = [];
  const visited = new Set<string>();
  let node = graph.nodes.find((item) => item.type === "start");
  const unsupported = { error: "This preview supports linear Start → LLM call → End workflows. Agents, branches, tools, and approvals are not exportable yet." };

  while (node && !visited.has(node.id)) {
    visited.add(node.id);
    if (node.type === "end") break;
    if (node.type === "llm") prompts.push(node.config.prompt ?? "");
    else if (node.type !== "start") return unsupported;
    const nodeId = node.id;
    const outgoing = graph.edges.filter((edge) => edge.source === nodeId);
    if (outgoing.length !== 1) return unsupported;
    node = byId.get(outgoing[0].target);
  }
  if (node?.type !== "end" || visited.size !== graph.nodes.length || visited.size > 24) {
    return { error: "Export requires a linear workflow that reaches End within 24 steps." };
  }

  // Encode JSON as a Python-compatible string literal; prompts are never code.
  const encoded = JSON.stringify(JSON.stringify(prompts));
  return { source: `import json
import os
from typing import TypedDict

from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph

PROMPTS = json.loads(${encoded})


class State(TypedDict):
    input: str
    last: str


def build_workflow(model):
    graph = StateGraph(State)
    graph.add_node("start_workflow", lambda state: {"last": state["input"]})
    graph.add_edge(START, "start_workflow")
    previous = "start_workflow"
    for index, prompt in enumerate(PROMPTS):
        def call_model(state: State, template=prompt):
            text = template.replace("{{input}}", state["input"]).replace("{{last}}", state["last"])
            output = model.invoke(text).content
            if not isinstance(output, str) or not output.strip():
                raise ValueError("The model returned no text.")
            return {"last": output}

        name = f"model_{index}"
        graph.add_node(name, call_model)
        graph.add_edge(previous, name)
        previous = name
    graph.add_edge(previous, END)
    return graph.compile()


if __name__ == "__main__":
    model = ChatOpenAI(
        model=os.environ["NVIDIA_MODEL"],
        api_key=os.environ["NVIDIA_API_KEY"],
        base_url="https://integrate.api.nvidia.com/v1",
        temperature=0.2,
        max_tokens=700,
        timeout=60,
        max_retries=0,
    ) if PROMPTS else None
    text = input("Workflow input: ")
    result = build_workflow(model).invoke(
        {"input": text, "last": text},
        config={"recursion_limit": 26},
    )
    print(result["last"])
` };
}
