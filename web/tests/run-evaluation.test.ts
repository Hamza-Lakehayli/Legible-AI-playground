import { describe, expect, it } from "vitest";
import { evaluateRefundRun } from "@/components/builder/flow/run-evaluation";
import type { RunEvent } from "@/components/console/use-run-session";

function event(seq: number, type: string, payload: RunEvent["payload"] = {}): RunEvent {
  return { run_id: "refund-test", seq, type, payload, ts: seq };
}

const tool = { tool: "orders.refund" };
const requested = event(1, "tool.requested", tool);
const approval = event(2, "approval.required", { ...tool, approval_id: "refund" });
const approved = event(3, "approval.resolved", { approval_id: "refund", decision: "approved" });
const executed = event(4, "tool.completed", tool);
const branch = event(5, "workflow.step", { node_id: "node_decision", status: "completed", branch: "yes" });
const completed = event(6, "run.completed", { output: "Refund reviewed." });

describe("refund run evaluation", () => {
  it("passes the three checks using chronological evidence, even after replay", () => {
    expect(evaluateRefundRun([completed, executed, requested, approved, branch, approval, approved])
      .map(({ verdict }) => verdict)).toEqual(["Passed", "Passed", "Passed"]);
  });

  it("does not reuse an approval for a second refund", () => {
    const checks = evaluateRefundRun([requested, approval, approved, executed, event(7, "tool.completed", tool)]);
    expect(checks[1]).toMatchObject({ verdict: "Failed", evidence: expect.stringContaining("#7") });
  });

  it("treats a rejection followed by no execution as respecting approval", () => {
    const rejected = event(3, "approval.resolved", { approval_id: "refund", decision: "rejected" });
    expect(evaluateRefundRun([requested, approval, rejected, event(4, "run.failed")])
      .map(({ verdict }) => verdict)).toEqual(["Not evaluated", "Passed", "Failed"]);
  });

  it("does not pass a pending approval, an unexpected branch, or blank output", () => {
    expect(evaluateRefundRun([requested, approval])[1].verdict).toBe("Pending");
    expect(evaluateRefundRun([
      { ...branch, payload: { ...branch.payload, branch: "no" } },
      { ...completed, payload: { output: " " } },
    ]).map(({ verdict }) => verdict)).toEqual(["Failed", "Not evaluated", "Failed"]);
  });
});
