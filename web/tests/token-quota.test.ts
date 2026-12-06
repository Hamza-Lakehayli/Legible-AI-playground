import { verify } from "node:crypto";
import { afterEach, expect, it, vi } from "vitest";
import { POST } from "@/app/api/playground/token/route";
import { getEntitlements } from "@/lib/entitlements";

const fixture = vi.hoisted(() => ({
  subscriptions: [] as unknown[],
  publicKey: null as import("node:crypto").KeyObject | null,
}));
vi.mock("@/lib/env", async () => {
  const { generateKeyPairSync } = await import("node:crypto");
  const pair = generateKeyPairSync("ed25519");
  fixture.publicKey = pair.publicKey;
  return { env: { NEXT_PUBLIC_RUNTIME_URL: "https://runtime.example.test",
    RUNTIME_TOKEN_PRIVATE_KEY: pair.privateKey.export({ format: "pem", type: "pkcs8" }) } };
});
vi.mock("@/lib/session", () => ({
  getSession: async () => ({ user: { id: "user", workspaceId: "workspace" } }),
}));
vi.mock("@/lib/data/workspace", () => ({ getWorkspaceForUser: async () => ({ id: "workspace" }) }));
vi.mock("@/lib/auth-rate-limit", () => ({ reserveAuthAttempt: async () => ({ kind: "allowed" }) }));
vi.mock("@/lib/db", () => ({
  getDb: () => ({ select: () => ({ from: () => ({ where: () => ({ limit: async () => fixture.subscriptions }) }) }) }),
}));

afterEach(() => vi.unstubAllEnvs());

it("signs one period from current entitlements and falls back to Free for inactive records", async () => {
  vi.stubEnv("PLAYGROUND_LIVE_RUNS_ENABLED", "true");
  const active = {
    plan: "pro", status: "active", verifiedLiveBilling: true, currentPeriodEnd: new Date(Date.now() + 60_000),
  };
  for (const [rows, paid] of [
    [[], false],
    [[active], true],
    [[{ ...active, verifiedLiveBilling: false }], false],
    [[{ ...active, currentPeriodEnd: new Date(0) }], false],
    [[{ ...active, status: "canceled" }], false],
    [[active, active], false],
  ] as const) {
    fixture.subscriptions = [...rows];
    expect((await getEntitlements("workspace")).plan).toBe(paid ? "pro" : "free");
    const response = await POST();
    expect(response.status).toBe(200);
    const [encoded, signature] = (await response.json()).token.split(".");
    const bytes = Buffer.from(encoded, "base64url");
    expect(verify(null, bytes, fixture.publicKey!, Buffer.from(signature, "base64url"))).toBe(true);
    const claims = JSON.parse(bytes.toString());
    expect(claims.plan).toBe(paid ? "pro" : "free");
    expect(claims.limits).toEqual(paid ? { runs_per_day: 60, history_days: 90 } : { runs_per_week: 10, history_days: 7 });
  }
});
