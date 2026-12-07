import { describe, expect, it, vi } from "vitest";
import {
  agentCardSchema,
  collectAgents,
  emptyAgentCard,
  newId,
  parseBundle,
  toRuntimeAgent,
  toRuntimeGraph,
  validateWorkflow,
  workflowSchema,
  type WorkflowEdge,
  type WorkflowNode,
} from "@/lib/builder/schema";
import { TEMPLATE_WORKFLOW } from "@/lib/builder/templates";
import { exportBundle, getGraphDraftSnapshot, importBundle, saveGraphDraft } from "@/lib/builder/store";

function node(
  id: string,
  type: WorkflowNode["type"],
  label = id,
  config: WorkflowNode["config"] = {},
): WorkflowNode {
  return { id, type, label, position: { x: 0, y: 0 }, config };
}

function edge(source: string, target: string, label?: string): WorkflowEdge {
  return { id: `${source}-${target}`, source, target, label };
}

describe("builder templates", () => {
  it("is a valid spec the canvas and runtime can both read", () => {
    expect(workflowSchema.safeParse(TEMPLATE_WORKFLOW).success).toBe(true);
  });

  it("ships a runnable workflow with no validation issues", () => {
    expect(validateWorkflow(TEMPLATE_WORKFLOW)).toEqual([]);
  });

  it("embeds an agent card in every agent node", () => {
    const agentNodes = TEMPLATE_WORKFLOW.nodes.filter((n) => n.type === "agent");
    expect(agentNodes.length).toBeGreaterThan(0);
    for (const node of agentNodes) {
      expect(node.config.agent).toBeDefined();
    }
  });
});

describe("agentCardSchema", () => {
  it("parses leniently while the card is half-typed", () => {
    const parsed = agentCardSchema.safeParse({ name: "", systemPrompt: "" });
    expect(parsed.success).toBe(true);
    if (parsed.success) {
      expect(parsed.data.tools).toEqual([]);
      expect(parsed.data.approval).toEqual({});
    }
  });

  it("fills a fresh agent card with a starter prompt", () => {
    const card = emptyAgentCard();
    expect(card.systemPrompt).not.toBe("");
    expect(agentCardSchema.safeParse(card).success).toBe(true);
  });
});

describe("validateWorkflow", () => {
  it("requires exactly one Start and at least one End", () => {
    const errors = validateWorkflow({
      nodes: [
        node("a", "start", "Start"),
        node("b", "start", "Start 2"),
        node("c", "end", "End"),
      ],
      edges: [edge("a", "c")],
    });
    expect(errors.some((error) => error.includes("exactly one Start"))).toBe(true);
  });

  it("reports unreachable nodes", () => {
    const errors = validateWorkflow({
      nodes: [
        node("a", "start", "Start"),
        node("b", "llm", "Orphan", { prompt: "hi" }),
        node("c", "end", "End"),
      ],
      edges: [edge("a", "c")],
    });
    expect(errors.some((error) => error.includes("unreachable"))).toBe(true);
  });

  it("requires a label on every decision branch", () => {
    const errors = validateWorkflow({
      nodes: [
        node("a", "start", "Start"),
        node("d", "decision", "Check"),
        node("c", "end", "End"),
      ],
      edges: [edge("a", "d"), edge("d", "c")],
    });
    expect(errors.some((error) => error.includes("Every branch"))).toBe(true);
  });

  it("requires the configured yes/no labels on decision branches", () => {
    const errors = validateWorkflow({
      nodes: [
        node("a", "start", "Start"),
        node("d", "decision", "Check", {
          mode: "contains",
          value: "refund",
          trueLabel: "yes",
          falseLabel: "no",
        }),
        node("e1", "end", "End yes"),
        node("e2", "end", "End no"),
      ],
      edges: [
        edge("a", "d"),
        edge("d", "e1", "approve"),
        edge("d", "e2", "reject"),
      ],
    });
    expect(errors.some((error) => error.includes("needs a “yes” branch"))).toBe(true);
    expect(errors.some((error) => error.includes("needs a “no” branch"))).toBe(true);
  });

  it("accepts a default branch for the false side", () => {
    const errors = validateWorkflow({
      nodes: [
        node("a", "start", "Start"),
        node("d", "decision", "Check", {
          mode: "contains",
          value: "refund",
          trueLabel: "  yes ",
          falseLabel: " ",
        }),
        node("e1", "end", "End yes"),
        node("e2", "end", "End other"),
      ],
      edges: [
        edge("a", "d"),
        edge("d", "e1", " YES "),
        edge("d", "e2", " DEFAULT "),
      ],
    });
    expect(errors).toEqual([]);
  });

  it("requires an agent card, a tool, and a prompt where the node needs one", () => {
    const errors = validateWorkflow({
      nodes: [
        node("a", "start", "Start"),
        node("b", "agent", "No card"),
        node("c", "tool", "No tool"),
        node("d", "llm", "No prompt"),
        node("e", "end", "End"),
      ],
      edges: [edge("a", "b"), edge("b", "c"), edge("c", "d"), edge("d", "e")],
    });
    expect(errors.some((error) => error.includes("needs its config card"))).toBe(true);
    expect(errors.some((error) => error.includes("no tool selected"))).toBe(true);
    expect(errors.some((error) => error.includes("needs a prompt"))).toBe(true);
  });

  it("flags an agent card whose prompt was cleared", () => {
    const errors = validateWorkflow({
      nodes: [
        node("a", "start", "Start"),
        node("b", "agent", "Empty prompt", {
          agent: { ...emptyAgentCard(), systemPrompt: "  " },
        }),
        node("c", "end", "End"),
      ],
      edges: [edge("a", "b"), edge("b", "c")],
    });
    expect(errors.some((error) => error.includes("needs a system prompt"))).toBe(true);
  });

  it("does not let an End node continue", () => {
    const errors = validateWorkflow({
      nodes: [node("a", "start", "Start"), node("b", "end", "End")],
      edges: [edge("a", "b"), edge("b", "a")],
    });
    expect(errors.some((error) => error.includes("cannot have outgoing"))).toBe(true);
  });

  it("accepts a cycle inside the step budget (loops are legal)", () => {
    const errors = validateWorkflow({
      nodes: [
        node("a", "start", "Start"),
        node("d", "decision", "Continue?", { mode: "contains" }),
        node("b", "llm", "Loop", { prompt: "{{last}}" }),
        node("c", "end", "End"),
      ],
      edges: [edge("a", "d"), edge("d", "b", "yes"), edge("b", "d"), edge("d", "c", "no")],
    });
    expect(errors).toEqual([]);
  });

  it("catches invalid mock tool arguments before sending a run", () => {
    const start = node("start", "start");
    const end = node("end", "end");
    const edges = [edge("start", "tool"), edge("tool", "end")];
    const validate = (config: WorkflowNode["config"]) =>
      validateWorkflow({ nodes: [start, node("tool", "tool", "Refund", config), end], edges });
    expect(validate({ tool: "orders.refund", arguments: { order_id: "4821" } }).join(" ")).toContain("needs an amount");
    expect(validate({ tool: "orders.refund", arguments: { order_id: "4821", amount: "49.90" } })).toEqual([]);
    expect(validate({ tool: "orders.lookup", arguments: { order_id: "4821", amount: "49.90" } }).join(" "))
      .toContain("unsupported arguments");
    expect(validate({ tool: "orders.lookup", arguments: { order_id: "" } }).join(" ")).toContain("needs an order_id");
  });

  it("accepts an always decision with only its true route or a default", () => {
    const nodes = [node("start", "start"), node("branch", "decision", "Check", { trueLabel: " " }), node("end", "end")];
    for (const label of [" YES ", " DEFAULT "]) {
      expect(validateWorkflow({ nodes, edges: [edge("start", "branch"), edge("branch", "end", label)] })).toEqual([]);
    }
  });

  it("flags duplicate routing, fan-out and unknown modes while keeping the draft readable", () => {
    const graph = {
      ...TEMPLATE_WORKFLOW,
      nodes: [node("start", "start"), node("branch", "decision", "Check", { mode: "legacy" }), node("end", "end")],
      edges: [edge("start", "branch"), edge("start", "end"), edge("branch", "end", "yes"), edge("branch", "end", " YES ")],
    };
    expect(workflowSchema.safeParse(graph).success).toBe(true);
    expect(validateWorkflow(graph)).toEqual(expect.arrayContaining([
      "Edge ids must be unique.",
      "Node “start” must have exactly one outgoing edge.",
      "Decision “Check” has an unknown mode.",
      "Decision “Check” has duplicate branch labels.",
    ]));
  });

  it("blocks oversized drafts at run time while keeping them readable", () => {
    const graph = {
      ...TEMPLATE_WORKFLOW,
      nodes: Array.from({ length: 41 }, (_, i) => node(`node-${i}`, "end")),
      edges: Array.from({ length: 81 }, (_, i) => ({ ...edge("node-0", "node-1"), id: `edge-${i}` })),
    };
    expect(workflowSchema.safeParse(graph).success).toBe(true);
    expect(validateWorkflow(graph)).toEqual(expect.arrayContaining([
      "A run supports at most 40 nodes.", "A run supports at most 80 edges.",
    ]));
  });
});

describe("runtime payloads", () => {
  it("strip canvas-only fields and mark agent configs with the node id", () => {
    const payload = toRuntimeGraph(TEMPLATE_WORKFLOW);
    expect(payload.nodes[0]).not.toHaveProperty("position");
    expect(payload.nodes[0]).toMatchObject({
      id: "node_start",
      type: "start",
    });
    const agentPayload = payload.nodes.find((n) => n.id === "node_agent");
    expect(agentPayload?.config).toMatchObject({ agentId: "node_agent" });
    expect(agentPayload?.config).not.toHaveProperty("agent");
    expect(payload.edges.find((edge) => edge.id === "edge_decision_summary")).toMatchObject({
      label: "yes",
    });
  });

  it("build the agents map keyed by node id", () => {
    const agents = collectAgents(TEMPLATE_WORKFLOW);
    expect(Object.keys(agents)).toEqual(["node_agent"]);
    expect(agents.node_agent.system_prompt).toBe(
      TEMPLATE_WORKFLOW.nodes[1].config.agent?.systemPrompt,
    );
    // Agent nodes without cards are absent from the map; validateWorkflow
    // already stops the run before a payload gets built.
    expect(collectAgents({ nodes: [node("x", "llm", "L", { prompt: "p" })] })).toEqual({});
  });

  it("snake_case the agent card and drop builder-only lists", () => {
    const card = TEMPLATE_WORKFLOW.nodes[1].config.agent!;
    const payload = toRuntimeAgent(card);
    expect(payload.name).toBe(card.name);
    expect(payload.system_prompt).toBe(card.systemPrompt);
    expect(payload).not.toHaveProperty("systemPrompt");
    expect(payload).not.toHaveProperty("mcpServers");
    expect(payload.approval).toEqual({ "orders.refund": "ask" });
    expect(payload.name).not.toBe("");
  });
});

describe("bundle import", () => {
  it("saves and round-trips an unfinished tool without allowing execution", () => {
    const stored = new Map<string, string>();
    vi.stubGlobal("window", { localStorage: {
      getItem: (key: string) => stored.get(key) ?? null,
      setItem: (key: string, value: string) => stored.set(key, value),
    } });
    try {
      const bundle = JSON.stringify({ version: 1, graphs: [{
        ...TEMPLATE_WORKFLOW, nodes: [...TEMPLATE_WORKFLOW.nodes,
          { id: "unfinished-tool", type: "tool", position: { x: 0, y: 0 }, config: { tool: "" } }],
      }] });
      const imported = importBundle(bundle, { graphs: [] });
      expect(imported.ok).toBe(true);
      if (!imported.ok) return;
      const graph = imported.graphs[0];
      expect(graph.nodes.some((node) => node.type === "tool" && node.config.tool === undefined)).toBe(true);
      expect(saveGraphDraft(graph)).toBe(true);
      expect(getGraphDraftSnapshot()).toEqual(graph);
      const roundTrip = importBundle(exportBundle([graph]), { graphs: [] });
      expect(roundTrip.ok && roundTrip.graphs).toEqual([graph]);
      expect(validateWorkflow(graph)).toContainEqual(
        expect.stringContaining("has no tool selected"),
      );
    } finally {
      vi.unstubAllGlobals();
    }
  });
  it("round-trips portable funding without exporting a connection or consent", () => {
    const preference = { funding_mode: "byok", provider_id: "openai", model_id: "fixture" } as const;
    const text = exportBundle([{ ...TEMPLATE_WORKFLOW, inferencePreference: {
      ...preference, ...{ connection_id: "private-binding", generation: 17, consent: true, api_key: "canary" },
    } }]);
    expect(text).not.toMatch(/private-binding|generation|consent|canary/);
    const imported = importBundle(text, { graphs: [] });
    expect(imported.ok && imported.graphs[0].inferencePreference).toEqual(preference);
    expect(importBundle(text.replace('"openai"', '"unapproved"'), { graphs: [] }).ok).toBe(false);
    const unresolved = exportBundle([{ ...TEMPLATE_WORKFLOW, inferencePreference: { funding_mode: "byok" } }]);
    expect(importBundle(unresolved, { graphs: [] })).toMatchObject({
      ok: true, graphs: [{ inferencePreference: { funding_mode: "byok" } }],
    });
  });
  it("round-trips a versioned bundle (graphs carry their agent cards)", () => {
    const text = JSON.stringify({
      version: 1,
      graphs: [TEMPLATE_WORKFLOW],
    });
    const result = parseBundle(text);
    expect("bundle" in result).toBe(true);
    if ("bundle" in result) {
      expect(result.bundle.graphs[0].id).toBe(TEMPLATE_WORKFLOW.id);
      const agentNode = result.bundle.graphs[0].nodes.find((n) => n.type === "agent");
      expect(agentNode?.config.agent).toBeDefined();
    }
  });

  it("strips unknown keys such as an older bundle's agents", () => {
    const result = parseBundle(
      JSON.stringify({ version: 1, agents: [{ id: "stale" }], graphs: [] }),
    );
    expect("bundle" in result).toBe(true);
  });

  it("rejects non-JSON and foreign documents", () => {
    expect(parseBundle("not json")).toEqual({ error: "That file is not valid JSON." });
    expect(parseBundle("{}")).toEqual({
      error: "That file is not a Legible builder bundle.",
    });
    expect(
      parseBundle(JSON.stringify({ version: 2, graphs: [] })),
    ).toEqual({ error: "That file is not a Legible builder bundle." });
  });
});

describe("newId", () => {
  it("prefixes and stays unique", () => {
    const ids = new Set(Array.from({ length: 50 }, () => newId("node")));
    expect(ids.size).toBe(50);
    for (const id of ids) expect(id.startsWith("node_")).toBe(true);
  });
});
