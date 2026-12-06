import "server-only";
import { eq } from "drizzle-orm";
import { getDb } from "@/lib/db";
import { subscriptions } from "@/lib/db/schema";

/**
 * Entitlements (spec: one server function maps plan + status to limits).
 * The runtime never reads billing tables — it only ever sees these
 * numbers inside the signed run token.
 */
export type RunQuota = { period: "week" | "day"; limit: number };

export type Entitlements = {
  plan: "free" | "pro";
  status: string;
  runQuota: RunQuota;
  historyDays: number;
  priorityQueue: boolean;
  canRevealWorkflowSource: boolean;
  canManageGuardrails: boolean;
};

export const FREE_RUNS_PER_WEEK = 10;
export const FREE_QUOTA_RESET = "Resets Monday at 00:00 UTC.";

export function formatRunQuota({ limit, period }: RunQuota) {
  return `${limit} runs per ${period}`;
}

const FREE: Entitlements = {
  plan: "free",
  status: "free",
  runQuota: { period: "week", limit: FREE_RUNS_PER_WEEK },
  historyDays: 7,
  priorityQueue: false,
  canRevealWorkflowSource: false,
  canManageGuardrails: false,
};

const PRO: Entitlements = {
  plan: "pro",
  status: "active",
  runQuota: { period: "day", limit: 60 },
  historyDays: 90,
  priorityQueue: true,
  canRevealWorkflowSource: true,
  canManageGuardrails: true,
};

export async function getEntitlements(
  workspaceId: string,
): Promise<Entitlements> {
  const db = getDb();
  if (!db) return FREE;

  const [sub, conflict] = await db
    .select()
    .from(subscriptions)
    .where(eq(subscriptions.workspaceId, workspaceId))
    .limit(2);

  return !conflict && sub?.plan === "pro" && sub.status === "active" &&
    sub.verifiedLiveBilling && sub.currentPeriodEnd && sub.currentPeriodEnd.getTime() > Date.now()
    ? PRO : FREE;
}
