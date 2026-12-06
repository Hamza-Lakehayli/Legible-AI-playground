import { afterEach, expect, it, vi } from "vitest";
import { providerControl } from "@/lib/provider-control";

const mocks = vi.hoisted(() => ({
  session: vi.fn(), workspace: vi.fn(), reserve: vi.fn(), grant: vi.fn(),
}));
vi.mock("@/lib/session", () => ({ getSession: mocks.session }));
vi.mock("@/lib/data/workspace", () => ({ getWorkspaceForUser: mocks.workspace }));
vi.mock("@/lib/entitlements", () => ({ getEntitlements: vi.fn() }));
vi.mock("@/lib/auth-rate-limit", () => ({ reserveAuthAttempt: mocks.reserve }));
vi.mock("@/lib/env", () => ({ env: { NEXT_PUBLIC_SITE_URL: "https://app.example.test" } }));
vi.mock("@/lib/runtime-token", () => ({
  issueRuntimeGrant: mocks.grant,
  internalRuntimeUrl: (path: string, privateIngress: boolean) => {
    if (!privateIngress) throw new Error("Public ingress must not receive the secret");
    return new URL(path, "https://runtime.example.test");
  },
}));

afterEach(() => vi.unstubAllGlobals());

it("projects a busy mutation without exposing other upstream conflict details", async () => {
  mocks.session.mockResolvedValue({ user: { id: "actor", workspaceId: "workspace" } });
  mocks.workspace.mockResolvedValue({ id: "workspace" });
  mocks.reserve.mockResolvedValue({ kind: "allowed" });
  mocks.grant.mockReturnValue({ token: "internal-only-grant" });
  const internal = vi.fn()
    .mockResolvedValueOnce(Response.json({ code: "connection_busy", secret: "discard" }, { status: 409 }))
    .mockResolvedValueOnce(Response.json({ detail: "internal-conflict" }, { status: 409 }));
  vi.stubGlobal("fetch", internal);
  const revoke = () => providerControl(new Request("https://app.example.test/api/providers/connections/id", {
    method: "DELETE", headers: { Origin: "https://app.example.test" },
  }), "revoke", "d13a6d0a-4e84-4230-8773-22adf0385178");
  const busy = await revoke();
  expect(busy.status).toBe(409);
  expect(await busy.json()).toEqual({ code: "connection_busy" });
  const other = await revoke();
  expect(other.status).toBe(503);
  expect(await other.json()).toEqual({ code: "provider_unavailable" });
});

it("rejects foreign origins and forwards a key only in the authenticated internal body", async () => {
  const key = "synthetic-provider-canary";
  const internal = vi.fn().mockResolvedValue(Response.json({
    id: "synthetic-id", provider_id: "openai", generation: 1, api_key: key, ciphertext: "not-public",
  }));
  vi.stubGlobal("fetch", internal);
  const call = (origin: string) => providerControl(new Request("https://app.example.test/api/providers/connections", {
    method: "POST", headers: { Origin: origin, "Content-Type": "application/json" },
    body: JSON.stringify({ provider: "openai", api_key: key }),
  }), "save");
  expect((await call("https://other.example.test")).status).toBe(403);
  mocks.session.mockResolvedValueOnce(null).mockResolvedValue({ user: { id: "actor", workspaceId: "workspace" } });
  expect((await call("https://app.example.test")).status).toBe(401);
  expect(internal).not.toHaveBeenCalled();
  mocks.workspace.mockResolvedValue({ id: "workspace" });
  mocks.reserve.mockResolvedValue({ kind: "allowed" });
  mocks.grant.mockReturnValue({ token: "internal-only-grant" });
  const saved = await call("https://app.example.test");
  expect(saved.status).toBe(200);
  expect(saved.headers.get("cache-control")).toBe("private, no-store");
  expect(await saved.json()).toEqual({ id: "synthetic-id", provider_id: "openai", generation: 1 });
  expect(mocks.grant).toHaveBeenCalledExactlyOnceWith({
    sub: "actor", ws: "workspace", purpose: "providers:save", aud: "legible-runtime", provider: "openai",
  }, 30);
  expect(internal).toHaveBeenCalledExactlyOnceWith(new URL("https://runtime.example.test/provider-connections"),
    expect.objectContaining({
      body: JSON.stringify({ api_key: key }), redirect: "error",
      headers: { "Content-Type": "application/json", Authorization: "Bearer internal-only-grant" },
    }));
});
