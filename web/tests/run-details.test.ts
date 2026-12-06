import { describe, expect, it } from "vitest";
import type { RunEvent } from "@/components/console/use-run-session";
import {
  getCompletedRunOutput,
  getCompletedRunUsage,
  getLatestRunFailure,
  groupWorkflowSteps,
} from "@/components/builder/flow/run-details";

function event(
  seq: number,
  type: string,
  payload: Record<string, unknown>,
): RunEvent {
  return { run_id: "run-1", seq, type, payload, ts: seq };
}

describe("Playground run details", () => {
  it("groups activity only into the matching active workflow step", () => {
    const events = [
      event(4, "workflow.step", {
        node_id: "agent",
        node_label: "Support triage",
        node_type: "agent",
        status: "completed",
        step: 1,
        output: "Refund is appropriate.",
      }),
      event(2, "model.completed", {
        model: "nemotron",
        node: { id: "agent", label: "Support triage" },
      }),
      event(3, "message.delta", {
        text: "Unrelated output.",
        node: { id: "other-node", label: "Unrelated" },
      }),
      event(1, "workflow.step", {
        node_id: "agent",
        node_label: "Support triage",
        node_type: "agent",
        status: "entered",
        step: 1,
      }),
    ];

    const steps = groupWorkflowSteps(events);

    expect(steps).toHaveLength(1);
    expect(steps[0]).toMatchObject({
      nodeId: "agent",
      label: "Support triage",
      status: "completed",
      output: "Refund is appropriate.",
    });
    expect(steps[0].events.map(({ seq }) => seq)).toEqual([1, 2, 4]);
  });

  it("keeps repeated executions of the same node as separate steps", () => {
    const events = [1, 2].flatMap((step) => [
      event(step * 2 - 1, "workflow.step", {
        node_id: "decision",
        node_label: "Refund mentioned?",
        node_type: "decision",
        status: "entered",
        step,
      }),
      event(step * 2, "workflow.step", {
        node_id: "decision",
        node_label: "Refund mentioned?",
        node_type: "decision",
        status: "completed",
        step,
        branch: step === 1 ? "yes" : "no",
      }),
    ]);

    const steps = groupWorkflowSteps(events);

    expect(steps).toHaveLength(2);
    expect(steps.map(({ key }) => key)).toEqual([
      "decision:step:1",
      "decision:step:2",
    ]);
    expect(steps.map(({ branch }) => branch)).toEqual(["yes", "no"]);
  });

  it("keeps approval state on its node and does not attach a run-level failure", () => {
    const events = [
      event(1, "workflow.step", {
        node_id: "refund",
        node_label: "Issue refund",
        node_type: "tool",
        status: "entered",
        step: 3,
      }),
      event(2, "approval.required", {
        reason: "A human decision is required.",
        node: { id: "refund", label: "Issue refund" },
      }),
      event(3, "approval.resolved", {
        decision: "rejected",
        node: { id: "refund", label: "Issue refund" },
      }),
      event(4, "run.failed", {
        message: "The requested action was not executed.",
      }),
    ];

    const steps = groupWorkflowSteps(events);

    expect(steps).toHaveLength(1);
    expect(steps[0]).toMatchObject({
      status: "failed",
      error: "Approval was rejected.",
    });
    expect(steps[0].events.map(({ seq }) => seq)).toEqual([1, 2, 3]);
    expect(getLatestRunFailure(events)).toEqual({
      seq: 4,
      nodeId: null,
      message: "The requested action was not executed.",
    });
  });

  it("does not invent output or token counts when the run did not record them", () => {
    const noUsage = [event(1, "run.completed", { output: "done" })];
    const withUsage = [
      event(1, "run.completed", {
        output: "done",
        tokens_in: 1250,
        tokens_out: 76,
      }),
    ];

    expect(getCompletedRunOutput(noUsage)).toBe("done");
    expect(getCompletedRunUsage(noUsage)).toBeNull();
    expect(getCompletedRunUsage(withUsage)).toEqual({
      inputTokens: 1250,
      outputTokens: 76,
    });
  });

  it("does not substitute a legacy aggregate for an unknown provider dimension", () => {
    const usage = getCompletedRunUsage([event(1, "run.completed", {
      tokens_in: 1200,
      tokens_out: 65,
      provider_usage_summary: {
        input: { status: "unknown", known_tokens: null },
        output: { status: "reported", known_tokens: 0 },
      },
    })]);
    expect(usage).toEqual({
      inputTokens: null, outputTokens: 0,
      providerUsage: { input: { status: "unknown" }, output: { status: "reported", knownTokens: 0 } },
    });
    expect(getCompletedRunUsage([event(2, "run.failed", { provider_usage_summary: "invalid" })])).toEqual({
      inputTokens: null, outputTokens: null,
      providerUsage: { input: { status: "unknown" }, output: { status: "unknown" } },
    });
  });
});
