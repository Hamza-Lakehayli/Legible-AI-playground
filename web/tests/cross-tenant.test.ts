import { randomUUID } from "node:crypto";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { eq } from "drizzle-orm";
import { getDb } from "@/lib/db";
import { env } from "@/lib/env";
import { runs as runtimeRuns } from "@/lib/db/runtime-read";
import { subscriptions, users, workspaces } from "@/lib/db/schema";
import { getEntitlements } from "@/lib/entitlements";
import { getRun, listRuns } from "@/lib/data/runs";

/**
 * Spec M2 acceptance: a request for another workspace's run returns 404
 * (here: null — the page layer turns it into notFound). Two workspaces,
 * one run; workspace B must never see A's run by guessing its id.
 */
describe("tenant isolation", () => {
  if (env.DATABASE_URL && new URL(env.DATABASE_URL).pathname !== "/legible_test") {
    throw new Error("Tenant isolation tests require a disposable database named legible_test");
  }
  const db = getDb();

  if (!db) {
    if (process.env.REQUIRE_TEST_DATABASE === "1") {
      throw new Error("DATABASE_URL is required for the tenant isolation tests");
    }
    it.skip("requires DATABASE_URL", () => {});
    return;
  }

  let runId: string;
  let workspaceAId: string;
  let workspaceBId: string;
  const userIds: string[] = [];

  beforeAll(async () => {
    const suffix = Date.now();

    const [userA] = await db
      .insert(users)
      .values({ email: `tenant-a-${suffix}@test.local`, passwordHash: "unused" })
      .returning();
    const [userB] = await db
      .insert(users)
      .values({ email: `tenant-b-${suffix}@test.local`, passwordHash: "unused" })
      .returning();
    userIds.push(userA.id, userB.id);

    const [wsA] = await db
      .insert(workspaces)
      .values({ name: "Workspace A", ownerId: userA.id })
      .returning();
    const [wsB] = await db
      .insert(workspaces)
      .values({ name: "Workspace B", ownerId: userB.id })
      .returning();
    workspaceAId = wsA.id;
    workspaceBId = wsB.id;

    const [run] = await db
      .insert(runtimeRuns)
      .values({
        id: `run_test_${randomUUID().slice(0, 8)}`,
        workspaceId: workspaceAId,
        userId: userA.id,
        demo: "governed-agent",
        status: "completed",
      })
      .returning();
    runId = run.id;
  });

  afterAll(async () => {
    // Cleanup (order matters: run cascade, then users via workspace FK).
    await db.delete(runtimeRuns).where(eq(runtimeRuns.id, runId));
    await db.delete(workspaces).where(eq(workspaces.id, workspaceAId));
    await db.delete(workspaces).where(eq(workspaces.id, workspaceBId));
    await db.delete(users).where(eq(users.id, userIds[0]));
    await db.delete(users).where(eq(users.id, userIds[1]));
  });

  it("returns a run to its own workspace", async () => {
    const run = await getRun(runId, workspaceAId);
    expect(run).not.toBeNull();
    expect(run?.id).toBe(runId);
  });

  it("hides the run from another workspace (guessed id)", async () => {
    const run = await getRun(runId, workspaceBId);
    expect(run).toBeNull();
  });

  it("lists only the workspace's own runs", async () => {
    const runsB = await listRuns(workspaceBId, 50);
    expect(runsB.find((r) => r.id === runId)).toBeUndefined();

    const runsA = await listRuns(workspaceAId, 50);
    expect(runsA.map((r) => r.id)).toContain(runId);
  });

  it("requires an unambiguous verified subscription with a current paid term", async () => {
    const term = new Date(Date.now() + 60_000);
    const [subscription] = await db.insert(subscriptions).values({
      workspaceId: workspaceAId, plan: "pro", status: "active", currentPeriodEnd: term,
    }).returning();
    const update = (values: Partial<typeof subscriptions.$inferInsert>) =>
      db.update(subscriptions).set(values).where(eq(subscriptions.id, subscription.id));
    async function expectCapabilities(enabled: boolean) {
      expect(await getEntitlements(workspaceAId)).toMatchObject({
        plan: enabled ? "pro" : "free",
        runQuota: enabled ? { period: "day", limit: 60 } : { period: "week", limit: 10 },
        canRevealWorkflowSource: enabled, canManageGuardrails: enabled,
      });
    }
    await expectCapabilities(false);
    await update({ verifiedLiveBilling: true });
    await expectCapabilities(true);
    expect((await getEntitlements(workspaceBId)).canRevealWorkflowSource).toBe(false);
    await update({ cancelAtPeriodEnd: true });
    await expectCapabilities(true);
    for (const status of ["past_due", "canceled", "unknown"]) {
      await update({ status });
      await expectCapabilities(false);
    }
    await update({ status: "active", currentPeriodEnd: new Date(0) });
    await expectCapabilities(false);
    await update({ currentPeriodEnd: term });
    await db.insert(subscriptions).values({ workspaceId: workspaceAId });
    await expectCapabilities(false);
    await db.delete(subscriptions).where(eq(subscriptions.workspaceId, workspaceAId));
    await db.insert(subscriptions).values([
      { workspaceId: workspaceAId },
      { workspaceId: workspaceAId, plan: "pro", status: "active", currentPeriodEnd: term, verifiedLiveBilling: true },
    ]);
    await expectCapabilities(false);
  });
});
