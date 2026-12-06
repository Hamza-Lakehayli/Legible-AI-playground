import type { RunEvent } from "@/components/console/use-run-session";
import { parseProviderUsage, type ProviderUsage } from "@/lib/provider-usage";

export type WorkflowStepStatus =
  | "running"
  | "waiting"
  | "completed"
  | "failed"
  | "expired";

export type WorkflowRunStep = {
  key: string;
  nodeId: string;
  label: string;
  number: number | null;
  status: WorkflowStepStatus;
  branch: string | null;
  output: string | null;
  error: string | null;
  events: RunEvent[];
};

export type RunUsage = {
  inputTokens: number | null;
  outputTokens: number | null;
  providerUsage?: ProviderUsage;
};

export type RunFailure = {
  seq: number;
  nodeId: string | null;
  message: string;
};

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function stringValue(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value : null;
}

function nodeIdFromPayload(payload: Record<string, unknown>): string | null {
  return stringValue(record(payload.node)?.id);
}

function labelFor(payload: Record<string, unknown>): string {
  const label = stringValue(payload.node_label);
  if (label) return label;

  const type = stringValue(payload.node_type);
  const defaults: Record<string, string> = {
    start: "Start",
    agent: "Agent",
    llm: "Model",
    tool: "Tool",
    decision: "Decision",
    end: "End",
  };
  return (type && defaults[type]) || "Workflow step";
}

function numericValue(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value >= 0
    ? value
    : null;
}

/** Group only events carrying an exact node ID into that node's active execution. */
export function groupWorkflowSteps(events: RunEvent[]): WorkflowRunStep[] {
  const steps: WorkflowRunStep[] = [];
  const byExecution = new Map<string, WorkflowRunStep>();
  const activeByNode = new Map<string, WorkflowRunStep>();

  for (const event of [...events].sort((left, right) => left.seq - right.seq)) {
    const payload = event.payload;

    if (event.type === "workflow.step") {
      const nodeId = stringValue(payload.node_id);
      if (!nodeId) continue;

      const number =
        typeof payload.step === "number" && Number.isFinite(payload.step)
          ? payload.step
          : null;
      const key =
        number === null
          ? `${nodeId}:event:${event.seq}`
          : `${nodeId}:step:${number}`;

      if (payload.status === "entered") {
        let step = byExecution.get(key);
        if (!step) {
          step = {
            key,
            nodeId,
            label: labelFor(payload),
            number,
            status: "running",
            branch: null,
            output: null,
            error: null,
            events: [],
          };
          byExecution.set(key, step);
          steps.push(step);
        }
        step.events.push(event);
        activeByNode.set(nodeId, step);
        continue;
      }

      if (payload.status === "completed") {
        let step = byExecution.get(key);
        if (!step && number === null) step = activeByNode.get(nodeId);
        if (!step) {
          step = {
            key,
            nodeId,
            label: labelFor(payload),
            number,
            status: "completed",
            branch: null,
            output: null,
            error: null,
            events: [],
          };
          byExecution.set(key, step);
          steps.push(step);
        }
        step.events.push(event);
        step.status = "completed";
        step.branch = stringValue(payload.branch);
        step.output = stringValue(payload.output);
        if (activeByNode.get(nodeId) === step) activeByNode.delete(nodeId);
      }
      continue;
    }

    const nodeId = nodeIdFromPayload(payload);
    if (!nodeId) continue;
    const step = activeByNode.get(nodeId);
    if (!step) continue;

    step.events.push(event);
    if (event.type === "approval.required") {
      step.status = "waiting";
    } else if (event.type === "approval.resolved") {
      const decision = payload.decision;
      if (decision === "rejected") {
        step.status = "failed";
        step.error = "Approval was rejected.";
      } else if (decision === "expired") {
        step.status = "expired";
        step.error = "Approval expired.";
      } else {
        step.status = "running";
      }
      if (step.status === "failed" || step.status === "expired") {
        activeByNode.delete(nodeId);
      }
    } else if (event.type === "run.failed" || event.type === "run.expired") {
      step.status = event.type === "run.expired" ? "expired" : "failed";
      step.error =
        stringValue(payload.message) ??
        stringValue(payload.code) ??
        "The workflow step did not complete.";
      activeByNode.delete(nodeId);
    }
  }

  return steps;
}

export function getCompletedRunOutput(events: RunEvent[]): string | null {
  const completed = [...events]
    .reverse()
    .find((event) => event.type === "run.completed");
  return stringValue(completed?.payload.output);
}

export function getCompletedRunUsage(events: RunEvent[]): RunUsage | null {
  const summary = events.findLast((event) => event.type.startsWith("run.")
    && Object.hasOwn(event.payload, "provider_usage_summary"));
  if (summary) {
    const providerUsage = parseProviderUsage(summary.payload.provider_usage_summary);
    return {
      inputTokens: providerUsage.input.status === "unknown" ? null : providerUsage.input.knownTokens,
      outputTokens: providerUsage.output.status === "unknown" ? null : providerUsage.output.knownTokens,
      providerUsage,
    };
  }
  const completed = [...events]
    .reverse()
    .find((event) => event.type === "run.completed");
  if (!completed) return null;

  const inputTokens = numericValue(completed.payload.tokens_in);
  const outputTokens = numericValue(completed.payload.tokens_out);
  return inputTokens === null && outputTokens === null
    ? null
    : { inputTokens, outputTokens };
}

export function getLatestRunFailure(events: RunEvent[]): RunFailure | null {
  const failed = [...events]
    .reverse()
    .find((event) => event.type === "run.failed" || event.type === "run.expired");
  if (!failed) return null;

  const expired = failed.type === "run.expired";
  return {
    seq: failed.seq,
    nodeId: nodeIdFromPayload(failed.payload),
    message:
      stringValue(failed.payload.message) ??
      stringValue(failed.payload.code) ??
      (expired ? "The run expired before it completed." : "The run failed."),
  };
}
