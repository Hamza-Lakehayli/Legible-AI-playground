import { describe, expect, it, vi } from "vitest";
import { createRunClient, responseError, RunCapacityError, RunCreationUncertain } from "../lib/run-client";
import { watchRunStream } from "../lib/run-stream";

const token = () => ({ token: "test-only", expiresAt: Date.now() / 1000 + 300, runtimeUrl: "http://runtime.test" });

it("distinguishes weekly workspace exhaustion from daily quota and auth throttles", async () => {
  const response = (detail: object) => Response.json({ detail }, { status: 429 });
  expect(await responseError(response({ code: "run_quota", period: "week" }))).toContain("Monday at 00:00 UTC");
  expect(await responseError(response({ code: "run_quota", period: "day" }))).toContain("Daily workspace");
  expect(await responseError(Response.json({ error: "Too many token requests." }, { status: 429 })))
    .toBe("Too many token requests.");
});

it("explains recognized guardrail categories without echoing upstream diagnostics", async () => {
  const blocked = (category: unknown) => Response.json({
    detail: { code: "guardrail_blocked", category, message: "synthetic-canary@example.test" },
  }, { status: 422 });
  expect(await responseError(blocked("email"))).toContain("[EMAIL]");
  expect(await responseError(blocked("scan_limit"))).toContain("Shorten");
  expect(await responseError(blocked("synthetic-canary@example.test")))
    .toBe("A guardrail blocked the request. Remove sensitive values and try again.");
  expect(await responseError(new Response("not JSON", { status: 503 }))).toBe("Request failed (503).");
});

describe("runtime client", () => {
  it("treats the operator drain as a confirmed rejected start", async () => {
    const request = vi.fn().mockResolvedValue(Response.json({
      detail: { code: "admissions_paused", message: "New runs are temporarily paused." },
    }, { status: 503 }));
    await expect(createRunClient(request).createRun(token(), { input: "fixture" }))
      .rejects.toThrow("New runs are temporarily paused.");
    expect(request).toHaveBeenCalledTimes(1);
  });

  it("checks connectivity without minting a token or creating runs", async () => {
    const request = vi.fn().mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue(new Response(JSON.stringify({ ok: true })));
    const client = createRunClient(request);
    await expect(client.checkConnection("http://runtime.test")).rejects.toThrow();
    await client.checkConnection("http://runtime.test");
    expect(request.mock.calls.map(([url]) => url)).toEqual(["http://runtime.test/healthz", "http://runtime.test/healthz"]);
  });

  it("reuses valid tokens and refreshes expired ones", async () => {
    vi.useFakeTimers();
    try {
      const request = vi.fn().mockImplementation(async () => new Response(JSON.stringify(token())));
      const client = createRunClient(request);
      const first = await client.issueToken();
      expect(await client.issueToken()).toBe(first);
      expect(request).toHaveBeenCalledTimes(1);
      vi.advanceTimersByTime(301_000);
      expect(await client.issueToken()).not.toBe(first);
      expect(request).toHaveBeenCalledTimes(2);
    } finally { vi.useRealTimers(); }
  });

  it("does not retry ambiguous creation failures", async () => {
    const request = vi.fn().mockRejectedValue(new Error("lost response"));
    await expect(createRunClient(request).createRun(token(), {})).rejects.toBeInstanceOf(RunCreationUncertain);
    expect(request).toHaveBeenCalledTimes(1);
  });

  it("treats a lost or invalid success body as uncertain", async () => {
    const request = vi.fn().mockResolvedValue(new Response("invalid"));
    await expect(createRunClient(request).createRun(token(), {})).rejects.toBeInstanceOf(RunCreationUncertain);
    expect(request).toHaveBeenCalledTimes(1);
  });

  it("does not retry server errors and reports explicit client rejections", async () => {
    const request = vi.fn().mockResolvedValueOnce(new Response("upstream failure", { status: 503 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "invalid graph" }), { status: 422 }));
    const client = createRunClient(request);
    await expect(client.createRun(token(), {})).rejects.toBeInstanceOf(RunCreationUncertain);
    expect(request).toHaveBeenCalledTimes(1);
    await expect(client.createRun(token(), {})).rejects.toThrow("invalid graph");
    expect(request).toHaveBeenCalledTimes(2);
  });

  it("treats only a recognized capacity rejection as safe to retry manually", async () => {
    const request = vi.fn().mockResolvedValue(Response.json({ detail: { code: "run_capacity" } }, { status: 503 }));
    await expect(createRunClient(request).createRun(token(), {})).rejects.toBeInstanceOf(RunCapacityError);
    expect(request).toHaveBeenCalledTimes(1);
  });
});

function watcher(request: typeof fetch, controller = new AbortController()) {
  const client = createRunClient(request);
  return {
    runId: "run_test", signal: controller.signal, request,
    issueToken: client.issueToken, invalidateToken: client.invalidateToken,
    onEvent: vi.fn(), onConnected: vi.fn(), onRetry: vi.fn(), onUnavailable: vi.fn(), onEnd: vi.fn(),
  };
}

const event = (seq: number) => `event: message.delta\r\ndata: ${JSON.stringify({
  run_id: "run_test", seq, type: "message.delta", payload: { text: "résultat" }, ts: 1,
})}\r\n\r\n`;
const end = 'event: stream.end\ndata: {"status":"completed"}\n\n';

describe("event stream", () => {
  it("retries token service errors and EOF, applying split events only once", async () => {
    vi.useFakeTimers();
    try {
      const firstEvent = new TextEncoder().encode(event(1));
      const stream = new ReadableStream({
        start(controller) {
          for (const byte of firstEvent) controller.enqueue(Uint8Array.of(byte));
          controller.close();
        },
      });
      const request = vi.fn()
        .mockResolvedValueOnce(Response.json({ error: "temporarily unavailable" }, { status: 503 }))
        .mockResolvedValueOnce(Response.json(token()))
        .mockResolvedValueOnce(new Response(stream))
        .mockResolvedValueOnce(new Response(event(1) + event(2) + end));
      const options = watcher(request);
      const watch = watchRunStream(options);
      await vi.advanceTimersByTimeAsync(3000);
      await watch;
      expect(options.onRetry).toHaveBeenCalledTimes(2);
      expect(options.onEvent.mock.calls.map(([applied]) => [applied.seq, applied.payload.text]))
        .toEqual([[1, "résultat"], [2, "résultat"]]);
      expect(options.onEnd).toHaveBeenCalledWith("completed");
      expect(request.mock.calls.at(-1)?.[1].headers["Last-Event-ID"]).toBe("1");
      expect(request.mock.calls.filter(([url]) => url.endsWith("/runs"))).toHaveLength(0);
    } finally { vi.useRealTimers(); }
  });

  it.each([200, 401, 403, 404])("refreshes just once on 401 and handles subsequent %i", async (status) => {
    const request = vi.fn()
      .mockResolvedValueOnce(Response.json({ ...token(), token: "old" }))
      .mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValueOnce(Response.json({ ...token(), token: "new" }))
      .mockResolvedValueOnce(new Response(status === 200 ? end : null, { status }));
    const options = watcher(request);
    await watchRunStream(options);
    expect(request).toHaveBeenCalledTimes(4);
    expect(request.mock.calls[1][1].headers.Authorization).toBe("Bearer old");
    expect(request.mock.calls[3][1].headers.Authorization).toBe("Bearer new");
    expect(options.onUnavailable).toHaveBeenCalledTimes(status === 200 ? 0 : 1);
    expect(options.onEnd).toHaveBeenCalledTimes(status === 200 ? 1 : 0);
  });

  it("aborts retry waits without issuing another request", async () => {
    vi.useFakeTimers();
    try {
      const controller = new AbortController();
      const request = vi.fn().mockRejectedValue(new TypeError("offline"));
      const options = watcher(request, controller);
      const watch = watchRunStream(options);
      await vi.advanceTimersByTimeAsync(0);
      expect(options.onRetry).toHaveBeenCalledOnce();
      controller.abort();
      await watch;
      await vi.runAllTimersAsync();
      expect(request).toHaveBeenCalledOnce();
    } finally { vi.useRealTimers(); }
  });

  it("cancels a stream reader on abort", async () => {
    const controller = new AbortController();
    const cancel = vi.fn();
    const request = vi.fn().mockResolvedValueOnce(Response.json(token()))
      .mockResolvedValueOnce(new Response(new ReadableStream({ cancel })));
    const options = watcher(request, controller);
    const watch = watchRunStream(options);
    await vi.waitFor(() => expect(options.onConnected).toHaveBeenCalledOnce());
    controller.abort();
    await watch;
    expect(cancel).toHaveBeenCalledOnce();
    expect(options.onRetry).not.toHaveBeenCalled();
  });
});
