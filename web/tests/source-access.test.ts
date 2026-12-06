import { afterEach, expect, it, vi } from "vitest";
import { GET } from "@/app/api/playground/runs/[runId]/source/route";

const mocks = vi.hoisted(() => ({
  session: vi.fn(), workspace: vi.fn(), entitlements: vi.fn(), rate: vi.fn(), grant: vi.fn(),
}));
vi.mock("@/lib/session", () => ({ getSession: mocks.session }));
vi.mock("@/lib/data/workspace", () => ({ getWorkspaceForUser: mocks.workspace }));
vi.mock("@/lib/entitlements", () => ({ getEntitlements: mocks.entitlements }));
vi.mock("@/lib/auth-rate-limit", () => ({ reserveAuthAttempt: mocks.rate }));
vi.mock("@/lib/runtime-token", () => ({
  issueRuntimeGrant: mocks.grant,
  internalRuntimeUrl: (path: string) => new URL(path, "https://runtime.example.test"),
}));

afterEach(() => vi.unstubAllGlobals());

it("checks verified payment again on every read and keeps the grant server-side", async () => {
  const id = `run_${"a".repeat(32)}`;
  const fetch = vi.fn().mockResolvedValueOnce(new Response("# exact\n")).mockResolvedValueOnce(new Response(null, { status: 404 }));
  vi.stubGlobal("fetch", fetch);
  mocks.session.mockResolvedValueOnce(null).mockResolvedValue({ user: { id: "actor", workspaceId: "owned" } });
  mocks.workspace.mockResolvedValue({ id: "owned" });
  mocks.rate.mockResolvedValue({ kind: "allowed" });
  mocks.grant.mockReturnValue({ token: "internal-grant" });
  const request = () => GET(new Request(`https://app.example.test/api/playground/runs/${id}/source?workspace=foreign`), {
    params: Promise.resolve({ runId: id }),
  });

  expect((await request()).status).toBe(401);
  mocks.entitlements.mockResolvedValue({ canRevealWorkflowSource: false });
  expect(await (await request()).json()).toEqual({ code: "paid_feature_required" });
  expect(fetch).not.toHaveBeenCalled();
  mocks.entitlements.mockResolvedValue({ canRevealWorkflowSource: true });
  const response = await request();
  expect(response.headers.get("cache-control")).toBe("private, no-store");
  expect(await response.text()).toBe("# exact\n");
  expect(mocks.grant).toHaveBeenCalledWith({
    sub: "actor", ws: "owned", run_id: id, aud: "legible-runtime", purpose: "source:read",
  }, 30);
  expect(fetch).toHaveBeenCalledWith(new URL(`https://runtime.example.test/runs/${id}/source`),
    expect.objectContaining({ redirect: "error", cache: "no-store" }));
  expect((await request()).status).toBe(404);
  mocks.entitlements.mockResolvedValue({ canRevealWorkflowSource: false });
  expect((await request()).status).toBe(403);
  expect(fetch).toHaveBeenCalledTimes(2);
});
