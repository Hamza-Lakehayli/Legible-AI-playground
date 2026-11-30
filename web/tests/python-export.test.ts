import { describe, expect, it } from "vitest";
import { exportPythonWorkflow } from "@/lib/builder/python-export";
import { createWorkflowTemplate, TEMPLATE_WORKFLOW } from "@/lib/builder/templates";

describe("Python export preview", () => {
  it("preserves a draft prompt as data", () => {
    const graph = createWorkflowTemplate("blank");
    const prompt = `Say "hello"\n{{input}} — 中文`;
    graph.nodes.splice(1, 0, {
      id: "model",
      type: "llm",
      label: "Draft response",
      position: { x: 0, y: 0 },
      config: { prompt },
    });
    graph.edges = [
      { id: "first", source: "node_start", target: "model" },
      { id: "second", source: "model", target: "node_end" },
    ];
    const result = exportPythonWorkflow(graph);
    expect(result).toHaveProperty("source");
    expect("source" in result && result.source).toContain(
      `PROMPTS = json.loads(${JSON.stringify(JSON.stringify([prompt]))})`,
    );
  });

  it("refuses the refund graph rather than exporting it without approval", () => {
    expect(exportPythonWorkflow(TEMPLATE_WORKFLOW)).toMatchObject({
      error: expect.stringContaining("approvals are not exportable yet"),
    });
  });
});
