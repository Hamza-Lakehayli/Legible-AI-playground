"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { RunStateKind } from "@/components/console/run-state";
import { createRunClient, LAST_WORKFLOW_SOURCE_RUN, responseError, RunCreationUncertain, type ConnectionState } from "@/lib/run-client";
import { isTerminalRunState, watchRunStream, type RunEvent, type TerminalRunState } from "@/lib/run-stream";

export type { RunEvent } from "@/lib/run-stream";

export type Approval = {
  id: string;
  tool: string;
  arguments: Record<string, unknown>;
  risk: string;
  reason: string;
};

const ACTIVE_RUN = "legible.activeRun";

function savedRunId(raw: string | null): string | null {
  if (raw === null) return null;
  try {
    const value = JSON.parse(raw);
    return typeof value?.runId === "string" && value.runId.trim() ? value.runId : null;
  } catch {
    return null;
  }
}

function clearSavedRun(id: string) {
  if (savedRunId(sessionStorage.getItem(ACTIVE_RUN)) === id) sessionStorage.removeItem(ACTIVE_RUN);
}

export function useRunSession(buildBody: (input: string) => Record<string, unknown>) {
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [runId, setRunId] = useState<string | null>(null);
  const [runState, setRunState] = useState<RunStateKind | null>(null);
  const [approval, setApproval] = useState<Approval | null>(null);
  const [editedArguments, setEditedArguments] = useState("");
  const [busy, setBusy] = useState(false);
  const [creationPending, setCreationPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [unavailableRun, setUnavailableRun] = useState<string | null>(null);
  const [client] = useState(() => createRunClient());
  const [connection, setConnection] = useState<ConnectionState>("idle");
  const startingRef = useRef(false);
  const uncertainRef = useRef(false);
  const controllerRef = useRef<AbortController | null>(null);
  const bodyRef = useRef(buildBody);

  useEffect(() => {
    bodyRef.current = buildBody;
  });

  const runActive = runState === "queued" || runState === "running" || runState === "waiting";

  const watch = useCallback((id: string, signal: AbortSignal) => {
    let sawSource = false;
    let reachedTerminal = false;
    const finish = (status: TerminalRunState) => {
      reachedTerminal = true;
      setApproval(null);
      setEditedArguments("");
      setRunState(status);
      setError(null);
      if (sawSource) sessionStorage.setItem(LAST_WORKFLOW_SOURCE_RUN, id);
      clearSavedRun(id);
    };
    const unavailable = (reason: string) => {
      if (reachedTerminal) return;
      setError(`Could not reopen the saved run: ${reason}`);
      setUnavailableRun(id);
      setApproval(null);
      setEditedArguments("");
    };
    return watchRunStream({
      runId: id,
      request: fetch,
      issueToken: client.issueToken,
      invalidateToken: client.invalidateToken,
      signal,
      onConnected: () => setError(null),
      onRetry: (message) => { if (!reachedTerminal) setError(message); },
      onUnavailable: unavailable,
      onEnd: (status) => {
        if (!reachedTerminal) {
          if (status) finish(status);
          else unavailable("The event stream ended without a final status.");
        }
      },
      onEvent: (event) => {
        setEvents((current) => [...current, event]);
        if (event.type === "workflow.source") {
          sawSource = true;
        } else if (event.type === "approval.required") {
          const payload = event.payload;
          const nextApproval = {
            id: String(payload.approval_id),
            tool: String(payload.tool),
            arguments: (payload.arguments ?? {}) as Record<string, unknown>,
            risk: String(payload.risk ?? "high"),
            reason: String(payload.reason ?? "A human decision is required."),
          };
          setApproval(nextApproval);
          setEditedArguments(JSON.stringify(nextApproval.arguments, null, 2));
          setRunState("waiting");
        } else if (event.type === "approval.resolved") {
          setApproval(null);
          setEditedArguments("");
          if (event.payload.decision === "approved" || event.payload.decision === "edited") setRunState("running");
        } else if (event.type === "run.started") {
          setRunState("running");
        } else if (event.type.startsWith("run.")) {
          const status = event.type.slice(4);
          if (isTerminalRunState(status)) finish(status);
        }
      },
    });
  }, [client]);

  useEffect(() => {
    const mounted = new AbortController();
    queueMicrotask(() => {
      if (mounted.signal.aborted || startingRef.current) return;
      const raw = sessionStorage.getItem(ACTIVE_RUN);
      if (raw === null) return;
      const id = savedRunId(raw);
      if (!id) {
        sessionStorage.removeItem(ACTIVE_RUN);
        setError("An invalid saved run was removed. You can start a new workflow.");
        return;
      }
      controllerRef.current = mounted;
      setRunId(id);
      setRunState("running");
      void watch(id, mounted.signal);
    });
    return () => {
      mounted.abort();
      controllerRef.current?.abort();
    };
  }, [watch]);

  const dismissSavedRun = useCallback(() => {
    if (!unavailableRun || unavailableRun !== runId) return;
    controllerRef.current?.abort();
    clearSavedRun(unavailableRun);
    setUnavailableRun(null);
    setRunId(null);
    setRunState(null);
    setApproval(null);
    setEditedArguments("");
    setEvents([]);
    setError(null);
    setBusy(false);
  }, [runId, unavailableRun]);

  const retryConnection = useCallback(async (signal?: AbortSignal) => {
    if (uncertainRef.current) return false;
    setConnection("checking");
    try {
      await client.checkConnection(process.env.NEXT_PUBLIC_RUNTIME_URL ?? "");
      if (signal?.aborted) return false;
      setConnection("reachable");
      setError(null);
      return true;
    } catch {
      if (signal?.aborted) return false;
      setConnection("unreachable");
      setError("Cannot reach runtime. Check the runtime service and try again.");
      return false;
    }
  }, [client]);

  const start = useCallback(async (input: string) => {
    if (startingRef.current || uncertainRef.current || sessionStorage.getItem(ACTIVE_RUN) !== null) return;
    startingRef.current = true;
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    setBusy(true);
    setCreationPending(true);
    setError(null);
    setEvents([]);
    setApproval(null);
    setEditedArguments("");
    setRunId(null);
    setRunState(null);
    setUnavailableRun(null);
    try {
      const body = structuredClone(bodyRef.current(input));
      if (!await retryConnection(controller.signal)) return;
      const auth = await client.issueToken();
      if (controller.signal.aborted) return;
      const id = await client.createRun(auth, body);
      if (controller.signal.aborted) return;
      sessionStorage.setItem(ACTIVE_RUN, JSON.stringify({ runId: id }));
      setRunId(id);
      setRunState("queued");
      void watch(id, controller.signal);
    } catch (reason) {
      if (controller.signal.aborted) return;
      if (reason instanceof RunCreationUncertain) {
        uncertainRef.current = true;
        setConnection("uncertain");
      }
      setError(reason instanceof Error ? reason.message : "Could not start the run.");
      setRunState("failed");
    } finally {
      if (controllerRef.current === controller) {
        startingRef.current = false;
        if (!controller.signal.aborted) {
          setBusy(false);
          setCreationPending(false);
        }
      }
    }
  }, [client, retryConnection, watch]);

  const decideApproval = useCallback(async (decision: "approved" | "edited" | "rejected") => {
    const signal = controllerRef.current?.signal;
    if (!approval || !signal || signal.aborted) return;
    setBusy(true);
    setError(null);
    try {
      let argumentsValue: Record<string, unknown> | undefined;
      if (decision === "edited") {
        const parsed: unknown = JSON.parse(editedArguments);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
          throw new Error("Edited arguments must be a JSON object.");
        }
        argumentsValue = parsed as Record<string, unknown>;
      }
      const { token, runtimeUrl } = await client.issueToken();
      if (signal.aborted) return;
      const response = await fetch(`${runtimeUrl.replace(/\/$/, "")}/approvals/${encodeURIComponent(approval.id)}`, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
        body: JSON.stringify({ decision, ...(argumentsValue ? { arguments: argumentsValue } : {}) }),
        signal,
      });
      if (!response.ok) throw new Error(await responseError(response));
    } catch (reason) {
      if (!signal.aborted) {
        setError(reason instanceof Error ? reason.message : "Could not submit the decision.");
      }
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }, [approval, client, editedArguments]);

  return {
    events, runId, runState, approval, editedArguments, setEditedArguments, busy, error, connection,
    retryConnection, runActive, creationPending, start, decideApproval, canDismissSavedRun: unavailableRun !== null, dismissSavedRun,
  };
}
