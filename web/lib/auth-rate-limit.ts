import "server-only";
import { createHmac } from "node:crypto";
import { sql } from "drizzle-orm";
import { getDb } from "@/lib/db";
import { authRateLimits } from "@/lib/db/schema";
import { env } from "@/lib/env";

const budgets = {
  login: { identity: 10, global: 300 },
  registration: { identity: 5, global: 100 },
  mint: { identity: 30, global: 600 },
  source: { identity: 60, global: 1200 },
  provider: { identity: 12, global: 240 },
} as const;

type Operation = keyof typeof budgets;
type Reservation = { kind: "allowed" } | { kind: "limited"; retryAfter: number } | { kind: "unavailable" };

class BudgetExhausted extends Error {
  constructor(readonly retryAfter: number) {
    super("Authentication budget exhausted");
  }
}

export async function reserveAuthAttempt(operation: Operation, identity: string): Promise<Reservation> {
  if (!identity || identity.length > 200 || !env.AUTH_SECRET) return { kind: "unavailable" };
  const normalized = identity.trim().toLowerCase();
  if (!normalized) return { kind: "unavailable" };
  const byUser = operation === "mint" || operation === "source" || operation === "provider";
  if (byUser && !/^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/.test(normalized)) {
    return { kind: "unavailable" };
  }
  const subject = byUser ? `user:${normalized}` : `email:${
    createHmac("sha256", env.AUTH_SECRET).update(normalized).digest("hex")
  }`;
  const db = getDb();
  if (!db) return { kind: "unavailable" };
  try {
    await db.transaction(async (tx) => {
      const { rows: [clock] } = await tx.execute<{ window_start: string; retry_after: number }>(sql`
        SELECT slot::text AS window_start,
               greatest(1, ceil(extract(epoch FROM slot + interval '10 minutes' - ts)))::int AS retry_after
        FROM (
          SELECT ts, date_bin(interval '10 minutes', ts, timestamptz '2000-01-01 00:00:00+00') AS slot
          FROM (SELECT clock_timestamp() AS ts) AS current_clock
        ) AS current_window
      `);
      const budget = budgets[operation];
      // Same lock order for every attempt. Throwing rolls back both counters.
      for (const [key, limit] of [["global", budget.global], [subject, budget.identity]] as const) {
        const updated = await tx.insert(authRateLimits).values({
          operation, subject: key, windowStart: new Date(clock.window_start), count: 1,
        }).onConflictDoUpdate({
          target: [authRateLimits.operation, authRateLimits.subject, authRateLimits.windowStart],
          set: { count: sql`${authRateLimits.count} + 1` },
          setWhere: sql`${authRateLimits.count} < ${limit}`,
        }).returning({ count: authRateLimits.count });
        if (updated.length === 0) throw new BudgetExhausted(clock.retry_after);
      }
      await tx.execute(sql`
        WITH expired AS (
          SELECT operation, subject, window_start FROM ${authRateLimits}
          WHERE window_start < ${clock.window_start}::timestamptz
          ORDER BY window_start LIMIT 32 FOR UPDATE SKIP LOCKED
        )
        DELETE FROM ${authRateLimits} AS limits USING expired
        WHERE (limits.operation, limits.subject, limits.window_start) =
              (expired.operation, expired.subject, expired.window_start)
      `);
    });
    return { kind: "allowed" };
  } catch (error) {
    if (error instanceof BudgetExhausted) return { kind: "limited", retryAfter: error.retryAfter };
    console.error("[auth rate limit] Database reservation failed");
    return { kind: "unavailable" };
  }
}
