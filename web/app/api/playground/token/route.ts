import { NextResponse } from "next/server";
import { getSession } from "@/lib/session";
import { getWorkspaceForUser } from "@/lib/data/workspace";
import { getEntitlements } from "@/lib/entitlements";
import { env } from "@/lib/env";
import { reserveAuthAttempt } from "@/lib/auth-rate-limit";
import { issueRuntimeGrant } from "@/lib/runtime-token";

const TOKEN_TTL_SECONDS = 5 * 60;

export async function POST() {
  if (process.env.PLAYGROUND_LIVE_RUNS_ENABLED !== "true") {
    return NextResponse.json({ error: "Live runs are disabled for this deployment." }, { status: 503 });
  }
  const session = await getSession();
  if (!session?.user?.id || !session.user.workspaceId) {
    return NextResponse.json({ error: "Sign in to start a live run." }, { status: 401 });
  }
  const reservation = await reserveAuthAttempt("mint", session.user.id);
  if (reservation.kind === "limited") {
    return NextResponse.json({ error: "Too many token requests. Try again shortly." }, {
      status: 429, headers: { "Retry-After": String(reservation.retryAfter) },
    });
  }
  if (reservation.kind === "unavailable") {
    return NextResponse.json({ error: "Token issuance is temporarily unavailable." }, { status: 503 });
  }
  const workspace = await getWorkspaceForUser(session.user.id);
  if (!workspace || workspace.id !== session.user.workspaceId) {
    return NextResponse.json({ error: "Workspace not found." }, { status: 403 });
  }
  if (!env.NEXT_PUBLIC_RUNTIME_URL) {
    return NextResponse.json({ error: "Runtime URL is not configured." }, { status: 503 });
  }
  const entitlements = await getEntitlements(workspace.id);
  const { period, limit } = entitlements.runQuota;
  try {
    const grant = issueRuntimeGrant({
      sub: session.user.id, ws: workspace.id, plan: entitlements.plan,
      funding_modes: ["hosted_free", "byok"],
      limits: {
        ...(period === "week" ? { runs_per_week: limit } : { runs_per_day: limit }),
        history_days: entitlements.historyDays,
      },
    }, TOKEN_TTL_SECONDS);
    return NextResponse.json({ ...grant, runtimeUrl: env.NEXT_PUBLIC_RUNTIME_URL },
      { headers: { "Cache-Control": "private, no-store" } });
  } catch {
    return NextResponse.json({ error: "Runtime token signing is unavailable." }, { status: 503 });
  }
}
