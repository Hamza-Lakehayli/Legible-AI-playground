import { RuntimeTokenError, responseError, type RuntimeToken } from "./run-client";

export type RunEvent = {
  run_id: string;
  seq: number;
  type: string;
  payload: Record<string, unknown>;
  ts: number;
};

export type TerminalRunState = "completed" | "failed" | "expired" | "cancelled";
export function isTerminalRunState(value: unknown): value is TerminalRunState {
  return value === "completed" || value === "failed" || value === "expired" || value === "cancelled";
}

type StreamOptions = {
  runId: string;
  request: typeof fetch;
  issueToken: () => Promise<RuntimeToken>;
  invalidateToken: (token?: RuntimeToken) => void;
  signal: AbortSignal;
  onEvent: (event: RunEvent) => void;
  onConnected: () => void;
  onRetry: (message: string) => void;
  onUnavailable: (message: string) => void;
  onEnd: (status?: TerminalRunState) => void;
};

async function readStream(
  body: ReadableStream<Uint8Array>,
  signal: AbortSignal,
  onFrame: (name: string, value: unknown) => boolean,
) {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  const cancel = () => { void reader.cancel().catch(() => {}); };
  signal.addEventListener("abort", cancel, { once: true });
  let buffer = "";
  try {
    while (!signal.aborted) {
      const { value, done } = await reader.read();
      if (done || signal.aborted) return false;
      buffer += decoder.decode(value, { stream: true });
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop() ?? "";
      for (const frame of frames) {
        if (signal.aborted) return false;
        let event = "message";
        const data: string[] = [];
        for (const line of frame.split(/\r?\n/)) {
          if (line.startsWith("event:")) event = line.slice(6).trim();
          if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
        }
        if (data.length && onFrame(event, JSON.parse(data.join("\n")))) return true;
      }
    }
    return false;
  } finally {
    signal.removeEventListener("abort", cancel);
    cancel();
    reader.releaseLock();
  }
}

function backoff(delay: number, signal: AbortSignal) {
  return new Promise<void>((resolve) => {
    if (signal.aborted) return resolve();
    const done = () => {
      clearTimeout(timer);
      signal.removeEventListener("abort", done);
      resolve();
    };
    const timer = setTimeout(done, delay);
    signal.addEventListener("abort", done, { once: true });
  });
}

export async function watchRunStream(options: StreamOptions): Promise<void> {
  const { request, signal } = options;
  let cursor = 0;
  let delay = 1000;
  let refreshed = false;
  while (!signal.aborted) {
    let auth: RuntimeToken | undefined;
    let message = "Connection interrupted. Reconnecting to the saved event stream.";
    try {
      auth = await options.issueToken();
      if (signal.aborted) return;
      const response = await request(
        `${auth.runtimeUrl.replace(/\/$/, "")}/runs/${encodeURIComponent(options.runId)}/events`,
        { headers: { Authorization: `Bearer ${auth.token}`, "Last-Event-ID": String(cursor) }, signal, cache: "no-store" },
      );
      if (signal.aborted) return;
      if (!response.ok) throw new RuntimeTokenError(response.status, await responseError(response));
      refreshed = false;
      options.onConnected();
      if (response.body && await readStream(response.body, signal, (name, value) => {
        if (name === "stream.end") {
          const status = (value as { status?: unknown } | null)?.status;
          options.onEnd(isTerminalRunState(status) ? status : undefined);
          return true;
        }
        const event = value as RunEvent | null;
        if (event?.run_id === options.runId && Number.isSafeInteger(event.seq) && event.seq > cursor) {
          options.onEvent(event);
          cursor = event.seq;
          delay = 1000;
        }
        return false;
      })) return;
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof RuntimeTokenError) {
        if (error.status === 401 && !refreshed) {
          options.invalidateToken(auth);
          refreshed = true;
          continue;
        }
        if ([401, 403, 404].includes(error.status)) {
          options.onUnavailable(error.message);
          return;
        }
      }
      if (error instanceof Error) message = `Stream disconnected: ${error.message}. Reconnecting…`;
    }
    if (signal.aborted) return;
    options.onRetry(message);
    await backoff(delay, signal);
    delay = Math.min(delay * 2, 5000);
  }
}
