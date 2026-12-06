"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { RunStateKind } from "@/components/console/run-state";
import { createRunClient, LAST_WORKFLOW_SOURCE_RUN, responseError, RunCreationUncertain, RuntimeTokenError, type ConnectionState } from "@/lib/run-client";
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
const PENDING_CREATION = "legible.pendingRunCreation";

function pendingRequestId(raw: string | null): string | null {
  try {
    const value = JSON.parse(raw ?? "null");
    return typeof value?.requestId === "string" &&
      /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(value.requestId) &&
      Number.isFinite(value.startedAt) ? value.requestId : null;
  } catch {
    return null;
  }
}

function clearPendingCreation(id: string) {
  if (pendingRequestId(sessionStorage.getItem(PENDING_CREATION)) === id) sessionStorage.removeItem(PENDING_CREATION);
}

function retryLookup(signal: AbortSignal) {
  return new Promise<void>((resolve) => {
    if (signal.aborted) return resolve();
    const done = () => {
      clearTimeout(timer);
      signal.removeEventListener("abort", done);
      resolve();
    };
    const timer = setTimeout(done, 1000);
    signal.addEventListener("abort", done, { once: true });
  });
}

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
  const [signInRequired, setSignInRequired] = useState(false);
  const [unavailableRun, setUnavailableRun] = useState<string | null>(null);
  const [unavailableCreation, setUnavailableCreation] = useState<string | null>(null);
  const [client] = useState(() => createRunClient());
  const [connection, setConnection] = useState<ConnectionState>("idle");
  const startingRef = useRef(false);
  const controllerRef = useRef<AbortController | null>(null);

  const runActive = runState === "queued" || runState === "running" || runState === "waiting";
  const wait = runActive ? events.findLast(({ type }) =>
    type === "model.waiting" || type === "model.wait_decision" || type === "model.wait_closed"
  )?.payload : undefined;
  const modelWait = typeof wait?.request_id === "string" &&
    (wait.action === "pending" || wait.action === "keep" || wait.action === "cancel")
    ? { id: wait.request_id, action: wait.action }
    : null;

  async function decideModelWait(action: "keep" | "cancel") {
    const signal = controllerRef.current?.signal;
    if (!runId || !modelWait || !signal || signal.aborted) return;
    setBusy(true);
    setError(null);
    try {
      const { token, runtimeUrl } = await client.issueToken();
      signal.throwIfAborted();
      const route = `/runs/${encodeURIComponent(runId)}/model-waits/${encodeURIComponent(modelWait.id)}/${action}`;
      const response = await fetch(`${runtimeUrl.replace(/\/$/, "")}${route}`, {
        method: "POST", headers: { Authorization: `Bearer ${token}` }, signal: AbortSignal.any([signal, AbortSignal.timeout(10_000)]),
      });
      if (!response.ok && response.status !== 409) throw new Error(await responseError(response));
    } catch (reason) {
      if (!signal.aborted) setError(reason instanceof Error ? reason.message : "Could not submit the wait decision.");
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  const watch = useCallback((id: string, signal: AbortSignal, requestId?: string) => {
    let sawSource = false;
    let reachedTerminal = false;
    const finish = (status: TerminalRunState) => {
      reachedTerminal = true;
      setApproval(null);
      setEditedArguments("");
      setRunState(status);
      setError(null);
      try {
        if (sawSource) sessionStorage.setItem(LAST_WORKFLOW_SOURCE_RUN, id);
      } catch {
        // The source is still available in the current stream.
      }
      try {
        clearSavedRun(id);
        if (requestId) clearPendingCreation(requestId);
      } catch {
        // Retain recoverable pointers if browser storage became unavailable.
      }
    };
    const unavailable = (reason: string) => {
      if (reachedTerminal) return;
      setError(`Could not reopen the saved run: ${reason}`);
      setUnavailableRun(id);
      if (requestId) setUnavailableCreation(requestId);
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
        if (event.type === "workflow.source") return;
        setEvents((current) => [...current, event]);
        if (event.type === "workflow.source_available") {
          sawSource = true;
          try {
            sessionStorage.setItem(LAST_WORKFLOW_SOURCE_RUN, id);
          } catch {
            // The active run ID can still be used to request the source.
          }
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

  const promote = useCallback((id: string, requestId: string, signal: AbortSignal) => {
    if (signal.aborted) return;
    try {
      sessionStorage.setItem(ACTIVE_RUN, JSON.stringify({ runId: id, requestId }));
      clearPendingCreation(requestId);
    } catch {
      // Keep the creation pointer recoverable when the active pointer cannot be written.
    }
    setRunId(id);
    setRunState("queued");
    setConnection("reachable");
    void watch(id, signal, requestId);
  }, [watch]);

  const reconcile = useCallback(async (requestId: string, signal: AbortSignal) => {
    setCreationPending(true);
    setBusy(true);
    setError("Checking whether the runtime accepted the saved run…");
    const deadline = AbortSignal.any([signal, AbortSignal.timeout(30_000)]);
    const expiresAt = Date.now() + 30_000;
    let explanation = "The run could not be located.";
    while (!deadline.aborted && Date.now() < expiresAt) {
      try {
        const id = await client.findCreatedRun(requestId, deadline);
        if (id && !deadline.aborted) {
          promote(id, requestId, signal);
          setBusy(false);
          setCreationPending(false);
          return;
        }
      } catch (reason) {
        if (reason instanceof RuntimeTokenError && [401, 403, 422].includes(reason.status)) {
          explanation = "The saved run could not be accessed.";
          break;
        }
      }
      await retryLookup(deadline);
    }
    if (signal.aborted) return;
    setUnavailableCreation(requestId);
    setConnection("uncertain");
    setError(`${explanation} Check Dashboard → Runs before starting another run.`);
    setBusy(false);
    setCreationPending(false);
  }, [client, promote]);

  useEffect(() => {
    const mounted = new AbortController();
    queueMicrotask(() => {
      if (mounted.signal.aborted || startingRef.current) return;
      let raw: string | null;
      let pendingRaw: string | null;
      try {
        raw = sessionStorage.getItem(ACTIVE_RUN);
        pendingRaw = sessionStorage.getItem(PENDING_CREATION);
      } catch {
        return;
      }
      const requestId = pendingRequestId(pendingRaw);
      const id = savedRunId(raw);
      if (raw !== null && !id) {
        sessionStorage.removeItem(ACTIVE_RUN);
        setError("An invalid saved run was removed. You can start a new workflow.");
      }
      if (pendingRaw !== null && !requestId) sessionStorage.removeItem(PENDING_CREATION);
      controllerRef.current = mounted;
      if (id) {
        setRunId(id);
        setRunState("running");
        const attachedRequest = JSON.parse(raw!).requestId;
        void watch(id, mounted.signal, attachedRequest === requestId ? requestId ?? undefined : undefined);
      } else if (requestId) {
        void reconcile(requestId, mounted.signal);
      }
    });
    return () => {
      mounted.abort();
      controllerRef.current?.abort();
    };
  }, [reconcile, watch]);

  const dismissSavedRun = useCallback(() => {
    if (!unavailableCreation && (!unavailableRun || unavailableRun !== runId)) return;
    controllerRef.current?.abort();
    if (unavailableRun) clearSavedRun(unavailableRun);
    if (unavailableCreation) clearPendingCreation(unavailableCreation);
    setUnavailableRun(null);
    setUnavailableCreation(null);
    setConnection("idle");
    setRunId(null);
    setRunState(null);
    setApproval(null);
    setEditedArguments("");
    setEvents([]);
    setError(null);
    setSignInRequired(false);
    setBusy(false);
  }, [runId, unavailableCreation, unavailableRun]);

  const retryConnection = useCallback(async (signal?: AbortSignal) => {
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
    if (startingRef.current) return;
    try {
      if (sessionStorage.getItem(ACTIVE_RUN) !== null || sessionStorage.getItem(PENDING_CREATION) !== null) return;
    } catch {
      setError("Browser storage is required to safely start a workflow.");
      return;
    }
    startingRef.current = true;
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    setBusy(true);
    setCreationPending(true);
    setError(null);
    setSignInRequired(false);
    setEvents([]);
    setApproval(null);
    setEditedArguments("");
    setRunId(null);
    setRunState(null);
    setUnavailableRun(null);
    let requestId: string | undefined;
    try {
      const body = structuredClone(buildBody(input));
      if (!await retryConnection(controller.signal)) return;
      const auth = await client.issueToken();
      if (controller.signal.aborted) return;
      const nextId = crypto.randomUUID();
      try {
        sessionStorage.setItem(PENDING_CREATION, JSON.stringify({ requestId: nextId, startedAt: Date.now() }));
      } catch {
        throw new Error("Could not save the run request in browser storage. The workflow was not sent.");
      }
      requestId = nextId;
      const id = await client.createRun(auth, { ...body, request_id: requestId });
      promote(id, requestId, controller.signal);
    } catch (reason) {
      if (controller.signal.aborted) return;
      if (reason instanceof RunCreationUncertain && requestId) {
        await reconcile(requestId, controller.signal);
        return;
      }
      if (requestId) clearPendingCreation(requestId);
      setSignInRequired(reason instanceof RuntimeTokenError && reason.status === 401 && requestId === undefined);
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
  }, [buildBody, client, promote, reconcile, retryConnection]);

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
    events, runId, runState, approval, editedArguments, setEditedArguments, busy, error, signInRequired, connection,
    retryConnection, runActive, creationPending, start, decideApproval, modelWait, decideModelWait,
    canDismissSavedRun: unavailableRun !== null || unavailableCreation !== null, dismissSavedRun,
  };
}
