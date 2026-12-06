import { guardrailBlockedMessage } from "./guardrail-labels";

export type ConnectionState = "idle" | "checking" | "reachable" | "unreachable" | "uncertain";
export type RuntimeToken = { token: string; runtimeUrl: string; expiresAt: number };

export const LAST_WORKFLOW_SOURCE_RUN = "legible.lastWorkflowSourceRun";

export async function responseError(response: Response): Promise<string> {
  try {
    const body = await response.json();
    if (response.status === 429 && body?.detail?.code === "run_quota") {
      return body.detail.period === "week"
        ? "Weekly workspace run limit reached. Resets Monday at 00:00 UTC."
        : "Daily workspace run limit reached. Resets at 00:00 UTC.";
    }
    if (response.status === 429 && body?.detail?.code === "byok_platform_quota_exhausted") {
      return "Daily BYOK fair-use limit reached. Resets at 00:00 UTC. Your provider account was not charged for this start.";
    }
    if (body?.detail?.code === "guardrail_blocked") return guardrailBlockedMessage(body.detail.category);
    const message = body?.error ?? body?.detail?.message ?? body?.detail;
    if (typeof message === "string") return message;
  } catch {
    // Some upstream errors do not have JSON bodies.
  }
  return `Request failed (${response.status}).`;
}

export class RuntimeTokenError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

export class SourceAccessError extends Error {
  constructor(readonly status: number) {
    super({
      401: "Sign in to view this run’s source.",
      403: "Recorded Python is a Pro feature.",
      404: "This run has no available source snapshot.",
      429: "Too many source requests. Try again shortly.",
    }[status] ?? "The runtime could not load the source. Try again.");
  }
}

export class RunCapacityError extends Error {
  constructor() {
    super("Runtime is at capacity. Try again shortly.");
  }
}

export class RunCreationUncertain extends Error {
  constructor() {
    super("The run request lost its response. It may have started. Check Dashboard → Runs before starting another run.");
  }
}

function withAbort<T>(pending: Promise<T>, signal: AbortSignal): Promise<T> {
  return new Promise((resolve, reject) => {
    const abort = () => reject(signal.reason);
    signal.addEventListener("abort", abort, { once: true });
    if (signal.aborted) abort();
    void pending.then(resolve, reject).finally(() => signal.removeEventListener("abort", abort));
  });
}

/** Connectivity retries never create runs. Tokens live in memory, not storage. */
export function createRunClient(request: typeof fetch = fetch) {
  let cached: RuntimeToken | null = null;
  let pending: Promise<RuntimeToken> | null = null;
  return {
    async checkConnection(runtimeUrl: string) {
      if (!runtimeUrl) throw new Error("Runtime URL is not configured.");
      const response = await request(`${runtimeUrl.replace(/\/$/, "")}/healthz`, {
        signal: AbortSignal.timeout(3000), cache: "no-store",
      });
      if (!response.ok) throw new Error("Cannot reach runtime. Check the runtime service and try again.");
      const body = await response.json();
      if (body?.ok !== true) throw new Error("Runtime health check failed.");
    },
    async issueToken(): Promise<RuntimeToken> {
      if (cached && cached.expiresAt * 1000 > Date.now() + 10_000) return cached;
      if (!pending) {
        pending = (async () => {
          const response = await request("/api/playground/token", {
            method: "POST", signal: AbortSignal.timeout(10_000),
          });
          if (!response.ok) throw new RuntimeTokenError(response.status, await responseError(response));
          const value = await response.json() as RuntimeToken;
          if (typeof value?.token !== "string" || !value.token ||
              typeof value.runtimeUrl !== "string" || !value.runtimeUrl || !Number.isFinite(value.expiresAt)) {
            throw new Error("Invalid runtime token response.");
          }
          cached = value;
          return value;
        })().finally(() => { pending = null; });
      }
      return pending;
    },
    invalidateToken(token?: RuntimeToken) {
      if (!token || cached === token) cached = null;
    },
    async findCreatedRun(requestId: string, signal: AbortSignal): Promise<string | null> {
      signal.throwIfAborted();
      const auth = await withAbort(this.issueToken(), signal);
      signal.throwIfAborted();
      const response = await request(`${auth.runtimeUrl.replace(/\/$/, "")}/run-requests/${encodeURIComponent(requestId)}`, {
        headers: { Authorization: `Bearer ${auth.token}` }, signal, cache: "no-store",
      });
      if (response.status === 404) return null;
      if (response.status === 401) this.invalidateToken(auth);
      if (!response.ok) throw new RuntimeTokenError(response.status, await responseError(response));
      const body = await response.json();
      if (typeof body?.run_id !== "string" || !body.run_id.trim()) throw new Error("Invalid run lookup response.");
      return body.run_id;
    },
    async readWorkflowSource(runId: string, signal: AbortSignal): Promise<string> {
      const response = await request(
        `/api/playground/runs/${encodeURIComponent(runId)}/source`,
        { signal, cache: "no-store" },
      );
      if (!response.ok) throw new SourceAccessError(response.status);
      return response.text();
    },
    async createRun(auth: RuntimeToken, body: Record<string, unknown>): Promise<string> {
      // Never retry POST /runs: without an idempotency key a network failure
      // cannot distinguish a rejected request from an accepted-but-lost response.
      let response: Response;
      try {
        response = await request(`${auth.runtimeUrl.replace(/\/$/, "")}/runs`, {
          method: "POST",
          headers: { Authorization: `Bearer ${auth.token}`, "Content-Type": "application/json" },
          body: JSON.stringify(body), signal: AbortSignal.timeout(15_000),
        });
      } catch {
        throw new RunCreationUncertain();
      }
      if (!response.ok) {
        if (response.status === 503) {
          const body = await response.clone().json().catch(() => null);
          if (body?.detail?.code === "run_capacity") throw new RunCapacityError();
          if (body?.detail?.code === "admissions_paused") throw new Error(await responseError(response));
        }
        if (response.status >= 500) throw new RunCreationUncertain();
        throw new Error(await responseError(response));
      }
      try {
        const result = await response.json() as { run_id?: string };
        if (typeof result?.run_id !== "string" || !result.run_id.trim()) throw new Error("Missing run id");
        return result.run_id;
      } catch {
        throw new RunCreationUncertain();
      }
    },
  };
}
