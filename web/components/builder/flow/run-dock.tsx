"use client";

import { useState } from "react";
import { ChevronDown } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button, ButtonLink } from "@/components/ui/button";
import { ApprovalCard } from "@/components/console/approval-card";
import { RunState } from "@/components/console/run-state";
import type { useRunSession } from "@/components/console/use-run-session";
import type { WorkflowSpec } from "@/lib/builder/schema";
import { RunDetailsPanel } from "./run-details-panel";
import { FundingPicker } from "./funding-picker";
import type { InferenceSelection, ProviderRoute } from "@/lib/providers";

type Session = ReturnType<typeof useRunSession>;

/** Compact run input and the Playground-only step-oriented details panel. */
export function RunDock({
  session,
  runInput,
  onRunInput,
  issues,
  graph,
  onShowNode,
  onFunding,
  onModelOptions,
  fundingIncomplete,
  modelTools,
}: {
  session: Session;
  runInput: string;
  onRunInput: (next: string) => void;
  issues: string[];
  graph: Pick<WorkflowSpec, "nodes" | "edges">;
  onShowNode: (nodeId: string) => void;
  onFunding: (selection: InferenceSelection | null | undefined) => void;
  onModelOptions: (routes: ProviderRoute[]) => void;
  fundingIncomplete: boolean;
  modelTools: boolean;
}) {
  const { busy, runState, error, approval, runId, events, runActive } = session;
  const [openedManually, setOpenedManually] = useState(false);
  const [hiddenRunId, setHiddenRunId] = useState<string | null>(null);

  // Keep the details open through completion, but let the author dismiss a
  // finished run without losing its events.
  const forcedOpen =
    Boolean(error) || runState === "failed" || runState === "expired";
  const hasRunDetails = runId !== null || events.length > 0;
  const runKey = runId ?? "draft";
  const showRunDetails =
    forcedOpen || runActive || openedManually || hasRunDetails;
  const detailsExpanded =
    forcedOpen || openedManually || (hasRunDetails && hiddenRunId !== runKey);
  const nodeIds = new Set(graph.nodes.map((node) => node.id));

  const canRun =
    issues.length === 0 && !fundingIncomplete && !busy && !runActive &&
    session.connection !== "uncertain" && session.connection !== "checking" && runInput.trim().length > 0;

  return (
    <section
      aria-label="Run deck"
      className="absolute inset-x-0 bottom-0 z-40 rounded-t-panel border-t border-line bg-surface shadow-[0_-8px_24px_rgba(0,0,0,0.06)]"
    >
      {issues.length && !runActive ? (
        <div className="border-b border-warning/30 bg-warning/5 px-4 py-1.5">
          <p className="font-mono text-[10px] text-warning uppercase">
            Before you run · {issues.length}
          </p>
          <ul className="text-[12px]/5 text-ink">
            {issues.map((issue) => (
              <li key={issue}>— {issue}</li>
            ))}
          </ul>
        </div>
      ) : null}
      <FundingPicker disabled={busy || runActive} tools={modelTools} refreshKey={runId}
        onChange={onFunding} onOptions={onModelOptions} />

      <div className="flex items-end gap-3 px-4 py-2.5">
        <div className="hidden shrink-0 pb-2 sm:block">
          <p className="font-mono text-[10px] text-muted uppercase">
            Run · {graph.nodes.length} nodes
          </p>
        </div>
        <label htmlFor="run-input" className="sr-only">
          Run input
        </label>
        <textarea
          id="run-input"
          value={runInput}
          rows={1}
          maxLength={5000}
          placeholder="Describe the task for this run…"
          disabled={busy || runActive}
          onChange={(event) => onRunInput(event.target.value)}
          className="min-h-0 max-h-24 min-w-0 flex-1 resize-none rounded-[4px] border border-line bg-surface px-2.5 py-2 text-[13px]/5 text-ink transition-colors focus:border-accent focus:outline-2 focus:-outline-offset-2 focus:outline-accent disabled:opacity-60"
        />
        <span className="hidden shrink-0 self-center font-mono text-[10px] text-muted md:block">
          {runInput.length} / 5000
        </span>

        {!showRunDetails && hasRunDetails ? (
          <Button
            variant="ghost"
            size="sm"
            className="shrink-0"
            onClick={() => {
              setHiddenRunId(null);
              setOpenedManually(true);
            }}
          >
            Run details
          </Button>
        ) : null}

        {runState ? <RunState state={runState} className="shrink-0" /> : null}
        {session.connection === "checking" ? <span role="status" className="text-xs text-muted">Checking connection…</span> : null}
        {session.connection === "unreachable" ? (
          <Button variant="ghost" size="sm" disabled={busy} onClick={() => void session.retryConnection()}>Retry connection</Button>
        ) : null}

        <Button
          size="sm"
          className="shrink-0"
          onClick={() => {
            setHiddenRunId(null);
            setOpenedManually(true);
            void session.start(runInput);
          }}
          disabled={!canRun}
          title={issues[0]}
        >
          {busy || runActive ? "Run active" : "Run workflow"}
        </Button>
      </div>

      {showRunDetails ? (
        <div className="border-t border-line">
          <div className="flex items-center justify-between gap-2 px-4 py-1.5">
            <p className="text-xs font-medium text-ink">Run details</p>
            {!forcedOpen ? (
              <Button
                variant="ghost"
                size="sm"
                className="min-h-11 px-2"
                aria-expanded={detailsExpanded}
                onClick={() => {
                  if (detailsExpanded) {
                    setOpenedManually(false);
                    setHiddenRunId(runKey);
                  } else {
                    setHiddenRunId(null);
                    setOpenedManually(true);
                  }
                }}
              >
                <ChevronDown
                  className={`size-3.5 transition-transform ${
                    detailsExpanded ? "rotate-180" : ""
                  }`}
                  aria-hidden="true"
                />
                {detailsExpanded ? "Collapse" : "Show details"}
              </Button>
            ) : null}
          </div>

          {error && session.signInRequired ? (
            <div className="px-4 pb-2">
              <ButtonLink href="/login?intent=playground" size="sm" className="min-h-11">
                Sign in to run your workflow
              </ButtonLink>
            </div>
          ) : null}

          {session.canDismissSavedRun ? (
            <div className="px-4 pb-2">
              <Button variant="secondary" size="sm" className="min-h-11" onClick={session.dismissSavedRun}>
                Dismiss saved run
              </Button>
            </div>
          ) : null}

          {session.modelWait ? (
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-2">
              <div role="status" className="text-sm">
                <p className="font-medium">The model is taking longer than usual.</p>
                <p className="text-muted">
                  {session.modelWait.action === "cancel" ? "Cancelling the run…" :
                    session.modelWait.action === "keep" ? "Wait extended by five minutes." :
                      "The request is still running. Keep waiting to add five minutes to its limit."}
                </p>
              </div>
              {session.modelWait.action !== "cancel" ? (
                <div className="flex flex-wrap gap-2">
                  <Button size="sm" variant="secondary" className="min-h-11" disabled={busy}
                    onClick={() => void session.decideModelWait("cancel")}>
                    Cancel run
                  </Button>
                  {session.modelWait.action === "pending" ? (
                    <Button size="sm" className="min-h-11" disabled={busy}
                      onClick={() => void session.decideModelWait("keep")}>
                      Keep waiting
                    </Button>
                  ) : null}
                </div>
              ) : null}
            </div>
          ) : null}

          {approval ? (
            <div className="px-4 pb-3">
              <ApprovalCard
                approval={approval}
                editedArguments={session.editedArguments}
                onEditedArguments={session.setEditedArguments}
                busy={busy}
                onDecide={(decision) => void session.decideApproval(decision)}
              />
            </div>
          ) : null}

          <div hidden={!detailsExpanded}>
            <RunDetailsPanel
              key={runId ?? "draft"}
              events={events}
              runId={runId}
              runState={runState}
              busy={busy}
              error={error}
              nodeIds={nodeIds}
              onShowNode={onShowNode}
            />
          </div>
        </div>
      ) : null}

      {!runState && !forcedOpen && !openedManually ? (
        <div className="px-4 pb-2">
          <Badge variant="neutral">Ready · mock tools only · no external side effects</Badge>
        </div>
      ) : null}
    </section>
  );
}
