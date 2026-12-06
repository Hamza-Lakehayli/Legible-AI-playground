"use client";

import {
  ArrowUpRight,
  Check,
  ChevronDown,
  CircleCheck,
  CircleDot,
  CircleX,
  Clock3,
  Copy,
  PauseCircle,
} from "lucide-react";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { Button } from "@/components/ui/button";
import { RunTrace, eventDetail } from "@/components/console/run-trace";
import type { RunEvent } from "@/components/console/use-run-session";
import type { RunStateKind } from "@/components/console/run-state";
import { evaluateRefundRun } from "./run-evaluation";
import { guardrailLabel } from "@/lib/guardrail-labels";
import { describeProviderUsage } from "@/lib/provider-usage";
import {
  getCompletedRunOutput,
  getCompletedRunUsage,
  getLatestRunFailure,
  groupWorkflowSteps,
  type WorkflowRunStep,
  type WorkflowStepStatus,
} from "./run-details";

type RunDetailsTab = "steps" | "output" | "usage" | "evaluation";

const tabItems: { id: RunDetailsTab; label: string }[] = [
  { id: "steps", label: "Steps" },
  { id: "output", label: "Output" },
  { id: "usage", label: "Usage" },
  { id: "evaluation", label: "Evaluation" },
];

const statusPresentation: Record<
  WorkflowStepStatus,
  { label: string; icon: typeof CircleDot; className: string }
> = {
  running: { label: "Running", icon: CircleDot, className: "text-accent-ink" },
  waiting: { label: "Needs approval", icon: PauseCircle, className: "text-warning" },
  completed: { label: "Done", icon: CircleCheck, className: "text-success" },
  failed: { label: "Failed", icon: CircleX, className: "text-danger" },
  expired: { label: "Expired", icon: Clock3, className: "text-warning" },
};

function activityLabel(event: RunEvent): string | null {
  switch (event.type) {
    case "model.completed":
      return "Model";
    case "tool.requested":
      return "Tool requested";
    case "tool.denied":
      return "Tool denied";
    case "policy.evaluated":
      return "Policy";
    case "approval.required":
      return "Approval required";
    case "approval.resolved":
      return "Approval decision";
    case "tool.completed":
      return "Tool completed";
    default:
      return null;
  }
}

function activitySummary(event: RunEvent): string {
  const payload = event.payload;
  const tool = typeof payload.tool === "string" ? payload.tool : null;

  switch (event.type) {
    case "model.completed":
      return eventDetail(event);
    case "tool.requested":
    case "tool.denied":
    case "tool.completed":
      return tool ?? "Tool";
    case "policy.evaluated": {
      const policy = typeof payload.policy === "string" ? payload.policy : null;
      const risk = typeof payload.risk === "string" ? payload.risk : null;
      return [tool, policy, risk ? `${risk} risk` : null]
        .filter(Boolean)
        .join(" · ");
    }
    case "approval.required":
      return typeof payload.reason === "string"
        ? payload.reason
        : "A human decision is required.";
    case "approval.resolved":
      return typeof payload.decision === "string"
        ? `Decision: ${payload.decision}`
        : "Decision recorded";
    default:
      return "";
  }
}

function eventPayloadDetails(event: RunEvent): {
  label: string;
  value: unknown;
} | null {
  if (event.type === "model.completed" && typeof event.payload.provider === "string" &&
      Array.isArray(event.payload.attempts)) {
    return { label: "Model attempts", value: event.payload.attempts };
  }
  if (event.type === "tool.requested" && event.payload.arguments !== undefined) {
    return { label: "Arguments", value: event.payload.arguments };
  }
  if (
    event.type === "approval.resolved" &&
    event.payload.arguments !== undefined &&
    event.payload.arguments !== null
  ) {
    return { label: "Approved arguments", value: event.payload.arguments };
  }
  return null;
}

function formatPayload(value: unknown): string {
  return JSON.stringify(value, null, 2) ?? String(value);
}

function formatCount(value: number): string {
  return new Intl.NumberFormat().format(value);
}

function displayStatus(
  step: WorkflowRunStep,
  runState: RunStateKind | null,
): { label: string; icon: typeof CircleDot; className: string } {
  if (
    (step.status === "running" || step.status === "waiting") &&
    runState &&
    !["queued", "running", "waiting"].includes(runState)
  ) {
    return { label: "Stopped", icon: CircleDot, className: "text-muted" };
  }
  return statusPresentation[step.status];
}

function WorkflowStepRow({
  step,
  runState,
  canShowOnCanvas,
  onShowOnCanvas,
}: {
  step: WorkflowRunStep;
  runState: RunStateKind | null;
  canShowOnCanvas: boolean;
  onShowOnCanvas: (nodeId: string) => void;
}) {
  const status = displayStatus(step, runState);
  const StatusIcon = status.icon;
  const activities = step.events.filter((event) => activityLabel(event));
  const output = step.output === step.branch ? null : step.output;

  return (
    <li className="border-b border-line last:border-0">
      <details className="group">
        <summary className="flex min-h-12 list-none cursor-pointer items-center gap-2 rounded-control px-2 py-2 text-left focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-accent [&::-webkit-details-marker]:hidden">
          <StatusIcon
            className={`size-4 shrink-0 ${status.className}`}
            aria-hidden="true"
          />
          <span className="min-w-0 flex-1">
            <span className="block truncate text-sm font-medium text-ink">
              {step.label}
            </span>
            {step.error ? (
              <span className="block truncate text-xs text-danger">
                {step.error}
              </span>
            ) : null}
          </span>
          <span className={`shrink-0 text-xs ${status.className}`}>
            {status.label}
          </span>
          <ChevronDown
            className="size-4 shrink-0 text-muted transition-transform group-open:rotate-180"
            aria-hidden="true"
          />
        </summary>

        <div className="space-y-3 px-7 pb-3 pt-1">
          <div className="flex flex-wrap items-center justify-between gap-2">
            {step.number !== null ? (
              <p className="font-mono text-[10px] text-muted uppercase">
                Step {step.number}
              </p>
            ) : <span />}
            {canShowOnCanvas ? (
              <Button
                variant="ghost"
                size="sm"
                className="min-h-11 px-2"
                onClick={() => onShowOnCanvas(step.nodeId)}
              >
                Show on canvas
                <ArrowUpRight className="size-3.5" aria-hidden="true" />
              </Button>
            ) : null}
          </div>

          {step.branch ? (
            <div className="rounded-control border border-line bg-surface px-3 py-2">
              <p className="font-mono text-[10px] text-muted uppercase">Branch</p>
              <p className="mt-1 text-sm font-medium text-ink">{step.branch}</p>
            </div>
          ) : null}

          {output ? (
            <div className="rounded-control border border-line bg-surface px-3 py-2">
              <p className="font-mono text-[10px] text-muted uppercase">Output</p>
              <p className="mt-1 whitespace-pre-wrap break-words text-sm/6 text-ink">
                {output}
              </p>
            </div>
          ) : null}

          {activities.length ? (
            <div>
              <p className="mb-1 font-mono text-[10px] text-muted uppercase">
                Activity
              </p>
              <ul className="space-y-1.5">
                {activities.map((event) => {
                  const label = activityLabel(event);
                  if (!label) return null;
                  const payloadDetails = eventPayloadDetails(event);

                  return (
                    <li
                      key={`${event.run_id}-${event.seq}`}
                      className="border-l border-line pl-3"
                    >
                      <p className="text-xs font-medium text-ink">{label}</p>
                      <p className="text-xs/5 text-muted">
                        {activitySummary(event)}
                      </p>
                      {payloadDetails ? (
                        <details className="mt-1">
                          <summary className="min-h-11 cursor-pointer py-2 text-xs font-medium text-accent-ink focus-visible:outline-2 focus-visible:outline-accent">
                            {payloadDetails.label}
                          </summary>
                          <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words rounded-control bg-page p-2 font-mono text-[11px]/5 text-muted">
                            {formatPayload(payloadDetails.value)}
                          </pre>
                        </details>
                      ) : null}
                    </li>
                  );
                })}
              </ul>
            </div>
          ) : null}
        </div>
      </details>
    </li>
  );
}

export function RunDetailsPanel({
  events,
  runId,
  runState,
  busy,
  error,
  nodeIds,
  onShowNode,
}: {
  events: RunEvent[];
  runId: string | null;
  runState: RunStateKind | null;
  busy: boolean;
  error: string | null;
  nodeIds: ReadonlySet<string>;
  onShowNode: (nodeId: string) => void;
}) {
  const [activeTab, setActiveTab] = useState<RunDetailsTab>("steps");
  const [copyNotice, setCopyNotice] = useState<{
    output: string;
    message: string;
  } | null>(null);
  const [showJumpToLatest, setShowJumpToLatest] = useState(false);
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const stepsScrollerRef = useRef<HTMLDivElement>(null);
  const stepsContentRef = useRef<HTMLDivElement>(null);
  const showJumpToLatestRef = useRef(false);
  const steps = groupWorkflowSteps(events);
  const output = getCompletedRunOutput(events);
  const usage = getCompletedRunUsage(events);
  const inputUsage = usage?.providerUsage ? describeProviderUsage(usage.providerUsage.input)
    : typeof usage?.inputTokens === "number" ? formatCount(usage.inputTokens) : null;
  const outputUsage = usage?.providerUsage ? describeProviderUsage(usage.providerUsage.output)
    : typeof usage?.outputTokens === "number" ? formatCount(usage.outputTokens) : null;
  const guardrailVersion = events.find((event) => event.type === "run.started")?.payload.guardrail_version;
  const guardrailFindings = events.filter((event) => event.type === "guardrail.applied");
  const runStart = events.find((event) => event.type === "run.started")?.payload;
  const inferenceMode = runStart?.funding_mode;
  const latestModel = events.findLast((event) => event.type === "model.completed")?.payload;
  const failure = getLatestRunFailure(events);
  const failureIsInStep =
    failure !== null &&
    steps.some((step) => step.events.some((event) => event.seq === failure.seq));
  const hasStepFailure = steps.some(
    (step) => step.status === "failed" || step.status === "expired",
  );
  const runError =
    error ?? (failureIsInStep || hasStepFailure ? null : failure?.message ?? null);

  useEffect(() => {
    if (activeTab !== "steps") return;
    const scroller = stepsScrollerRef.current;
    const content = stepsContentRef.current;
    if (!scroller || !content) return;

    const updateJumpButton = () => {
      const remaining =
        scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
      const next = remaining > 24;
      if (showJumpToLatestRef.current === next) return;
      showJumpToLatestRef.current = next;
      setShowJumpToLatest(next);
    };
    const observer = new ResizeObserver(updateJumpButton);
    observer.observe(content);
    scroller.addEventListener("scroll", updateJumpButton, { passive: true });

    return () => {
      observer.disconnect();
      scroller.removeEventListener("scroll", updateJumpButton);
    };
  }, [activeTab]);

  async function copyOutput() {
    if (!output) return;
    try {
      await navigator.clipboard.writeText(output);
      setCopyNotice({ output, message: "Output preview copied." });
    } catch {
      setCopyNotice({ output, message: "Clipboard access is unavailable." });
    }
  }

  function handleTabKeyDown(
    event: KeyboardEvent<HTMLButtonElement>,
    index: number,
  ) {
    let nextIndex: number | null = null;
    if (event.key === "ArrowRight") nextIndex = (index + 1) % tabItems.length;
    if (event.key === "ArrowLeft") {
      nextIndex = (index - 1 + tabItems.length) % tabItems.length;
    }
    if (event.key === "Home") nextIndex = 0;
    if (event.key === "End") nextIndex = tabItems.length - 1;
    if (nextIndex === null) return;

    event.preventDefault();
    setActiveTab(tabItems[nextIndex].id);
    tabRefs.current[nextIndex]?.focus();
  }

  function jumpToLatest() {
    const scroller = stepsScrollerRef.current;
    if (!scroller) return;
    scroller.scrollTo({
      top: scroller.scrollHeight,
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches
        ? "auto"
        : "smooth",
    });
    showJumpToLatestRef.current = false;
    setShowJumpToLatest(false);
  }

  return (
    <div className="border-t border-line">
      {runError ? (
        <p
          role="alert"
          className="mx-4 mt-3 border-l-2 border-danger bg-danger/10 px-3 py-2 text-sm text-ink"
        >
          {runError}
        </p>
      ) : null}
      {(inferenceMode === "byok" || inferenceMode === "hosted_free") && (
        <p className="px-4 py-2 text-xs text-muted">
          {inferenceMode === "byok" ? "Funding: Your provider account" : "Funding: Legible Free"}
          {typeof latestModel?.provider === "string" && typeof latestModel.model === "string"
            ? ` · Served by ${latestModel.provider} · ${latestModel.model}` : ""}
        </p>
      )}
      {typeof guardrailVersion === "number" && (
        <details className="mx-4 my-2 rounded-control border border-line px-3 py-2 text-xs">
          <summary className="cursor-pointer font-medium">Guardrails v{guardrailVersion}</summary>
          {guardrailFindings.length ? (
            <ul className="mt-2 max-h-36 space-y-1 overflow-y-auto">
              {guardrailFindings.map(({ seq, payload }) => {
                const label = guardrailLabel(payload.category, payload.action);
                const stages: Record<string, string> = {
                  admission: "Run input", model_input: "Before model call", model_output: "Model reply",
                  tool_arguments: "Tool arguments", tool_output: "Tool result", tool_policy: "Tool policy",
                  approval: "Approval", approval_edit: "Approval edit",
                };
                const stage = typeof payload.stage === "string" && Object.hasOwn(stages, payload.stage) ? stages[payload.stage] : null;
                return label && stage && typeof payload.count === "number" && (
                  <li key={seq}>{stage}: {label} ({payload.count})</li>
                );
              })}
            </ul>
          ) : <p className="mt-2 text-muted">No decisions recorded for supported patterns so far.</p>}
        </details>
      )}

      <div
        role="tablist"
        aria-label="Run details"
        className="flex border-b border-line px-3"
      >
        {tabItems.map((tab, index) => (
          <button
            key={tab.id}
            ref={(element) => {
              tabRefs.current[index] = element;
            }}
            id={`run-details-tab-${tab.id}`}
            type="button"
            role="tab"
            aria-selected={activeTab === tab.id}
            aria-controls={`run-details-panel-${tab.id}`}
            tabIndex={activeTab === tab.id ? 0 : -1}
            onClick={() => setActiveTab(tab.id)}
            onKeyDown={(event) => handleTabKeyDown(event, index)}
            className={`min-h-11 flex-1 border-b-2 px-2 text-xs font-medium focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-accent ${
              activeTab === tab.id
                ? "border-accent text-ink"
                : "border-transparent text-muted hover:text-ink"
            }`}
          >
            {tab.label}
            {tab.id === "steps" && steps.length ? (
              <span className="ml-1.5 font-mono text-[10px] text-muted">
                {steps.length}
              </span>
            ) : null}
          </button>
        ))}
      </div>

      <div>
        <div
          ref={stepsScrollerRef}
          id="run-details-panel-steps"
          role="tabpanel"
          aria-labelledby="run-details-tab-steps"
          tabIndex={0}
          hidden={activeTab !== "steps"}
          className="max-h-[min(44dvh,24rem)] overflow-y-auto px-3 py-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
        >
          {showJumpToLatest ? (
            <div className="sticky top-0 z-10 flex justify-end bg-surface/95 py-1">
              <Button
                variant="secondary"
                size="sm"
                className="min-h-11"
                onClick={jumpToLatest}
              >
                Jump to latest
                <ChevronDown className="size-3.5" aria-hidden="true" />
              </Button>
            </div>
          ) : null}
          <div ref={stepsContentRef}>
            {steps.length ? (
              <ol aria-label="Workflow steps" className="divide-y divide-line">
                {steps.map((step) => (
                  <WorkflowStepRow
                    key={step.key}
                    step={step}
                    runState={runState}
                    canShowOnCanvas={nodeIds.has(step.nodeId)}
                    onShowOnCanvas={onShowNode}
                  />
                ))}
              </ol>
            ) : (
              <p className="px-2 py-3 text-sm text-muted">
                {busy ||
                runState === "queued" ||
                runState === "running" ||
                runState === "waiting"
                  ? "Waiting for the first step…"
                  : "Run the workflow to see each step here."}
              </p>
            )}

            {events.length || runId ? (
              <details className="mt-2 border-t border-line px-2">
                <summary className="min-h-11 cursor-pointer py-3 text-xs font-medium text-muted focus-visible:outline-2 focus-visible:outline-accent">
                  View raw events{events.length ? ` · ${events.length}` : ""}
                </summary>
                {runId ? (
                  <p className="mb-2 break-all font-mono text-[10px] text-muted">
                    Run ID · {runId}
                  </p>
                ) : null}
                {events.length ? (
                  <RunTrace events={events} />
                ) : (
                  <p className="pb-3 text-xs text-muted">No events recorded yet.</p>
                )}
              </details>
            ) : null}
          </div>
        </div>

        <div
          id="run-details-panel-output"
          role="tabpanel"
          aria-labelledby="run-details-tab-output"
          tabIndex={0}
          hidden={activeTab !== "output"}
          className="max-h-[min(44dvh,24rem)] overflow-y-auto px-3 py-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
        >
          {output ? (
            <div>
              <div className="flex items-center justify-between gap-3">
                <p className="font-mono text-[10px] text-muted uppercase">
                  Output preview
                </p>
                <Button
                  variant="ghost"
                  size="sm"
                  className="min-h-11 px-2"
                  aria-label="Copy output preview"
                  onClick={() => void copyOutput()}
                >
                  {copyNotice?.output === output &&
                  copyNotice.message === "Output preview copied." ? (
                    <Check className="size-3.5" aria-hidden="true" />
                  ) : (
                    <Copy className="size-3.5" aria-hidden="true" />
                  )}
                  {copyNotice?.output === output &&
                  copyNotice.message === "Output preview copied."
                    ? "Copied"
                    : "Copy"}
                </Button>
              </div>
              <p className="text-xs text-muted">
                Recorded output is limited to the first 1,000 characters.
              </p>
              {copyNotice?.output === output ? (
                <p
                  role="status"
                  className={`mt-1 text-xs ${
                    copyNotice.message === "Output preview copied."
                      ? "text-success"
                      : "text-danger"
                  }`}
                >
                  {copyNotice.message}
                </p>
              ) : null}
              <p className="mt-2 whitespace-pre-wrap break-words rounded-control border border-line bg-page px-3 py-2.5 text-sm/6 text-ink">
                {output}
              </p>
            </div>
          ) : (
            <p className="px-2 py-3 text-sm text-muted">
              {runState === "failed" || runState === "expired"
                ? "This run ended before a final output was recorded."
                : runState === "completed"
                  ? "No final output was recorded for this run."
                  : runState || busy
                    ? "Final output appears when the run completes."
                    : "Run the workflow to see its final output here."}
            </p>
          )}
        </div>

        <div
          id="run-details-panel-usage"
          role="tabpanel"
          aria-labelledby="run-details-tab-usage"
          tabIndex={0}
          hidden={activeTab !== "usage"}
          className="max-h-[min(44dvh,24rem)] overflow-y-auto px-3 py-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
        >
          {usage ? (
            <dl className="flex flex-wrap gap-x-8 gap-y-3 px-2 py-3">
              {inputUsage !== null ? (
                <div>
                  <dt className="font-mono text-[10px] text-muted uppercase">
                    Input tokens
                  </dt>
                  <dd className="mt-1 text-sm font-medium text-ink">
                    {inputUsage}
                  </dd>
                </div>
              ) : null}
              {outputUsage !== null ? (
                <div>
                  <dt className="font-mono text-[10px] text-muted uppercase">
                    Output tokens
                  </dt>
                  <dd className="mt-1 text-sm font-medium text-ink">
                    {outputUsage}
                  </dd>
                </div>
              ) : null}
            </dl>
          ) : (
            <p className="px-2 py-3 text-sm text-muted">
              {runState === "completed" || runState === "failed" || runState === "expired"
                ? "Token usage wasn’t recorded for this run."
                : runState || busy
                  ? "Token totals appear when the run completes."
                  : "Run the workflow to see reported token totals."}
            </p>
          )}
        </div>

        <div
          id="run-details-panel-evaluation"
          role="tabpanel"
          aria-labelledby="run-details-tab-evaluation"
          tabIndex={0}
          hidden={activeTab !== "evaluation"}
          className="max-h-[min(44dvh,24rem)] overflow-y-auto px-3 py-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
        >
          {activeTab === "evaluation" && (
            <>
              <p className="px-2 py-2 text-xs text-muted">
                Refund demo checks · expected branch: yes
              </p>
              <ul className="divide-y divide-line">
                {evaluateRefundRun(events).map(({ name, verdict, evidence }) => (
                  <li key={name}>
                    <details className="group">
                      <summary className="flex min-h-11 cursor-pointer list-none items-center gap-2 rounded-control px-2 text-sm focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-accent [&::-webkit-details-marker]:hidden">
                        <span className="min-w-0 flex-1">{name}</span>
                        <span className={`shrink-0 text-xs ${verdict === "Passed" ? "text-success" : verdict === "Failed" ? "text-danger" : "text-muted"}`}>
                          {verdict}
                        </span>
                        <ChevronDown className="size-4 shrink-0 text-muted group-open:rotate-180" aria-hidden="true" />
                      </summary>
                      <p className="px-2 pb-3 text-sm/6 text-muted break-words">{evidence}</p>
                    </details>
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
