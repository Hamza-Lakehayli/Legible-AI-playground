import { createElement, type ComponentProps } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { RunDock } from "@/components/builder/flow/run-dock";
import { RunDetailsPanel } from "@/components/builder/flow/run-details-panel";
import type { RunEvent } from "@/components/console/use-run-session";
import { TEMPLATE_WORKFLOW } from "@/lib/builder/templates";

function event(
  seq: number,
  type: string,
  payload: Record<string, unknown>,
): RunEvent {
  return { run_id: "run-1", seq, type, payload, ts: seq };
}

describe("RunDetailsPanel", () => {
  it("labels partial provider usage and keeps reported zero visible", () => {
    const markup = renderToStaticMarkup(createElement(RunDetailsPanel, {
      events: [event(1, "run.completed", { provider_usage_summary: {
        input: { status: "partial", known_tokens: 12 },
        output: { status: "reported", known_tokens: 0 },
      } })],
      runId: "run-1", runState: "completed", busy: false, error: null,
      nodeIds: new Set<string>(), onShowNode: vi.fn(),
    }));
    expect(markup).toContain("Partially reported: 12 known");
    expect(markup).toMatch(/<dd[^>]*>0<\/dd>/);
  });

  it("renders the run details when a tool completion has no result", () => {
    const markup = renderToStaticMarkup(createElement(RunDetailsPanel, {
      events: [event(1, "tool.completed", { tool: "orders.refund" })],
      runId: "run-1",
      runState: "running",
      busy: false,
      error: null,
      nodeIds: new Set<string>(),
    onShowNode: vi.fn(),
    }));

    expect(markup).toContain("No result recorded");
  });

  it("starts on concise, collapsed steps and keeps output and usage in separate tabs", () => {
    const events = [
      event(1, "workflow.step", {
        node_id: "summary",
        node_label: "Summarize outcome",
        node_type: "llm",
        status: "entered",
        step: 1,
      }),
      event(2, "message.delta", {
        text: "The order qualifies for a refund.",
        node: { id: "summary", label: "Summarize outcome" },
      }),
      event(3, "workflow.step", {
        node_id: "summary",
        node_label: "Summarize outcome",
        node_type: "llm",
        status: "completed",
        step: 1,
        output: "The order qualifies for a refund.",
      }),
      event(4, "run.completed", {
        output: "The order qualifies for a refund.",
        tokens_in: 612,
        tokens_out: 28,
      }),
    ];

    const markup = renderToStaticMarkup(
      createElement(RunDetailsPanel, {
        events,
        runId: "run-1",
        runState: "completed",
        busy: false,
        error: null,
        nodeIds: new Set(["summary"]),
        onShowNode: vi.fn(),
      }),
    );

    expect(markup).toContain('role="tablist"');
    expect(markup).toContain('aria-selected="true"');
    expect(markup).toContain('aria-label="Workflow steps"');
    expect(markup).toContain("Summarize outcome");
    expect(markup).toContain("Show on canvas");
    expect(markup).toContain('aria-label="Copy output preview"');
    expect(markup).toContain("Recorded output is limited to the first 1,000 characters.");
    expect(markup).toContain("Output");
    expect(markup).toContain("Usage");
    expect(markup).toContain("612");
    expect(markup).toContain("28");
    expect(markup).not.toMatch(/<details[^>]* open(?:="")?>/);
  });

  it("keeps an active approval actionable above the detail tabs", () => {
    const stepNode = TEMPLATE_WORKFLOW.nodes.find((node) => node.type === "agent");
    if (!stepNode) throw new Error("The test workflow needs an agent node.");

    const session = {
      events: [
        event(1, "workflow.step", {
          node_id: stepNode.id,
          node_label: stepNode.label,
          node_type: stepNode.type,
          status: "entered",
          step: 2,
        }),
        event(2, "approval.required", {
          approval_id: "approval-1",
          tool: "orders.refund",
          arguments: { order_id: "4821" },
          risk: "high",
          reason: "A human decision is required.",
          node: { id: stepNode.id, label: stepNode.label },
        }),
      ],
      runId: "run-1",
      runState: "waiting",
      approval: {
        id: "approval-1",
        tool: "orders.refund",
        arguments: { order_id: "4821" },
        risk: "high",
        reason: "A human decision is required.",
      },
      editedArguments: "{\"order_id\":\"4821\"}",
      setEditedArguments: vi.fn(),
      busy: false,
      error: null,
      connection: "connected",
      retryConnection: vi.fn(),
      runActive: true,
      start: vi.fn(),
      decideApproval: vi.fn(),
    } as unknown as ComponentProps<typeof RunDock>["session"];

    const markup = renderToStaticMarkup(
      createElement(RunDock, {
        session,
        runInput: "Review the order.",
        onRunInput: vi.fn(),
        issues: [],
         graph: TEMPLATE_WORKFLOW,
         onShowNode: vi.fn(),
        funding: { mode: "hosted_free", model: "", options: [], overrides: [], loading: false,
          refresh: vi.fn(), setConsent: vi.fn(), consent: false, selection: undefined, chosen: undefined,
          connection: undefined, allowances: undefined, unavailable: false, disclosures: [], canConfirm: false },
        onPreference: vi.fn(),
      }),
    );

    const approvalPosition = markup.indexOf("HUMAN DECISION REQUIRED");
    const tabsPosition = markup.indexOf('role="tablist"');

    expect(markup).toContain("Collapse");
    expect(markup).toContain("Approve as proposed");
    expect(approvalPosition).toBeGreaterThanOrEqual(0);
    expect(approvalPosition).toBeLessThan(tabsPosition);
  });
});
