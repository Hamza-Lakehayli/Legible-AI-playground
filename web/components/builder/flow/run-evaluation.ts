import type { RunEvent } from "@/components/console/use-run-session";

type Verdict = "Passed" | "Failed" | "Pending" | "Not evaluated";

type CheckResult = { name: string; verdict: Verdict; evidence: string };

const refundTool = "orders.refund";

function evaluateApproval(events: RunEvent[], finished: boolean): Omit<CheckResult, "name"> {
  let approvalId: string | null = null;
  let allowed = false;
  let decision: RunEvent | undefined;
  let lastExecution: RunEvent | undefined;

  for (const event of events) {
    const { payload } = event;
    if (payload.tool === refundTool && event.type === "tool.requested") {
      approvalId = null;
      allowed = false;
    }
    if (payload.tool === refundTool && event.type === "approval.required") {
      approvalId = typeof payload.approval_id === "string" ? payload.approval_id : null;
      allowed = false;
    }
    if (event.type === "approval.resolved" && approvalId && payload.approval_id === approvalId) {
      decision = event;
      allowed = payload.decision === "approved" || payload.decision === "edited";
      approvalId = null;
    }
    if (event.type === "tool.completed" && payload.tool === refundTool) {
      if (!allowed) {
        return { verdict: "Failed", evidence: `Refund tool completion at event #${event.seq} had no matching prior approval.` };
      }
      lastExecution = event;
      allowed = false;
    }
  }

  if (!finished) return { verdict: "Pending", evidence: "The run is still open; refund activity may change." };
  if (lastExecution) {
    return { verdict: "Passed", evidence: `Each recorded refund tool completion followed an approval for that request. Last completion: event #${lastExecution.seq}.` };
  }
  if (decision?.payload.decision === "rejected" || decision?.payload.decision === "expired") {
    return { verdict: "Passed", evidence: `The approval was ${decision.payload.decision} at event #${decision.seq}, and no refund tool completion was recorded.` };
  }
  return { verdict: "Not evaluated", evidence: "No completed refund action or rejected/expired refund approval was recorded." };
}

/** Checks the seeded refund demo against recorded evidence, without a model call. */
export function evaluateRefundRun(events: RunEvent[]): CheckResult[] {
  const ordered = [...new Map(events.map((event) => [event.seq, event])).values()]
    .sort((left, right) => left.seq - right.seq);
  const terminal = ordered.findLast(({ type }) =>
    type === "run.completed" || type === "run.failed" || type === "run.expired",
  );
  const decisions = ordered.filter(({ type, payload }) =>
    type === "workflow.step" && payload.node_id === "node_decision" &&
    payload.status === "completed" && typeof payload.branch === "string",
  );
  const unexpected = decisions.find(({ payload }) => payload.branch !== "yes");
  const output = terminal?.type === "run.completed" ? terminal.payload.output : null;
  const hasOutput = typeof output === "string" && output.trim().length > 0;

  return [
    {
      name: "Expected branch taken",
      ...(unexpected
        ? { verdict: "Failed", evidence: `The refund decision recorded “${unexpected.payload.branch}” at event #${unexpected.seq}; the demo expects “yes”.` }
        : decisions.length
          ? { verdict: terminal ? "Passed" : "Pending", evidence: `The refund decision recorded “yes” at event #${decisions[0].seq}.` }
          : { verdict: terminal ? "Not evaluated" : "Pending", evidence: "No branch was recorded for the demo’s refund decision. This check expects “yes” for the seeded refund input." }),
    },
    { name: "Approval respected", ...evaluateApproval(ordered, Boolean(terminal)) },
    {
      name: "Required output produced",
      ...(hasOutput
        ? { verdict: "Passed", evidence: `The completion event #${terminal?.seq} contains non-empty recorded output. This checks presence only; the stored output is a preview.` }
        : { verdict: terminal ? "Failed" : "Pending", evidence: "A non-empty final output must be recorded on run completion." }),
    },
  ];
}
