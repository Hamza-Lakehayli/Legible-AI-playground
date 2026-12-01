import { randomUUID } from "node:crypto";
import { sql } from "drizzle-orm";
import { expect, it, vi } from "vitest";
import { reserveAuthAttempt } from "@/lib/auth-rate-limit";
import { getDb } from "@/lib/db";
import { authRateLimits } from "@/lib/db/schema";
import { env } from "@/lib/env";

vi.mock("@/lib/env", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/env")>();
  return { ...actual, env: { ...actual.env, AUTH_SECRET: "disposable-limiter-fixture" } };
});

const url = env.DATABASE_URL;
if (url && new URL(url).pathname !== "/legible_test") {
  throw new Error("Auth limiter tests require the disposable legible_test database.");
}
if (!url && process.env.REQUIRE_TEST_DATABASE === "1") {
  throw new Error("DATABASE_URL is required for the auth limiter tests.");
}

it.skipIf(!url)("applies shared identity and global budgets atomically and recovers in the next window", async () => {
  const db = getDb()!;
  const email = `${randomUUID()}@example.test`;
  const other = `${randomUUID()}@example.test`;
  const user = randomUUID();
  const clean = () => db.delete(authRateLimits);
  await clean();
  try {
    const attempts = await Promise.all(Array.from({ length: 12 }, (_, i) =>
      reserveAuthAttempt("login", i % 2 ? email : ` ${email.toUpperCase()} `),
    ));
    expect(attempts.filter((result) => result.kind === "allowed")).toHaveLength(10);
    expect(attempts.filter((result) => result.kind === "limited")).toHaveLength(2);
    let rows = await db.select().from(authRateLimits);
    expect(rows.map((row) => row.count)).toEqual([10, 10]);
    expect(rows.find((row) => row.subject !== "global")?.subject).toMatch(/^email:[a-f0-9]{64}$/);
    expect(JSON.stringify(rows)).not.toContain(email);
    expect(await reserveAuthAttempt("registration", email)).toEqual({ kind: "allowed" });
    expect(await reserveAuthAttempt("mint", user)).toEqual({ kind: "allowed" });
    expect((await db.select().from(authRateLimits)).some((row) => row.subject === `user:${user}`)).toBe(true);

    await db.execute(sql`UPDATE ${authRateLimits} SET count = 299 WHERE operation = 'login' AND subject = 'global'`);
    const competition = await Promise.all([
      reserveAuthAttempt("login", other),
      reserveAuthAttempt("login", `${randomUUID()}@example.test`),
    ]);
    expect(competition.filter((result) => result.kind === "allowed")).toHaveLength(1);
    expect(competition).toContainEqual({ kind: "limited", retryAfter: expect.any(Number) });
    rows = await db.select().from(authRateLimits);
    expect(rows.filter((row) => row.operation === "login").map((row) => row.count).sort((a, b) => a - b))
      .toEqual([1, 10, 300]);

    await db.execute(sql`UPDATE ${authRateLimits} SET window_start = window_start - interval '10 minutes'`);
    expect(await reserveAuthAttempt("login", email)).toEqual({ kind: "allowed" });
    expect((await db.select().from(authRateLimits)).map((row) => row.count)).toEqual([1, 1]);
  } finally {
    await clean();
  }
});
