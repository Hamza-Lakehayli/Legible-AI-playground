import { getSession } from "@/lib/session";
import { getWorkspaceForUser } from "@/lib/data/workspace";
import { getEntitlements } from "@/lib/entitlements";
import { reserveAuthAttempt } from "@/lib/auth-rate-limit";
import { internalRuntimeUrl, issueRuntimeGrant } from "@/lib/runtime-token";

const headers = { "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff" };

function error(status: number, code: string, extra?: Record<string, string>) {
  return Response.json({ code }, { status, headers: { ...headers, ...extra } });
}

export async function GET(request: Request, { params }: { params: Promise<{ runId: string }> }) {
  try {
    const session = await getSession();
    if (!session?.user?.id) return error(401, "sign_in_required");
    const workspace = await getWorkspaceForUser(session.user.id);
    if (!workspace || workspace.id !== session.user.workspaceId) return error(404, "source_not_found");
    const limit = await reserveAuthAttempt("source", session.user.id);
    if (limit.kind === "limited") return error(429, "source_rate_limited", { "Retry-After": String(limit.retryAfter) });
    if (limit.kind === "unavailable") return error(503, "source_unavailable");
    if (!(await getEntitlements(workspace.id)).canRevealWorkflowSource) return error(403, "paid_feature_required");

    const { runId } = await params;
    if (!/^run_[a-f0-9]{32}$/.test(runId)) return error(404, "source_not_found");
    const { token } = issueRuntimeGrant({
      sub: session.user.id, ws: workspace.id, aud: "legible-runtime", purpose: "source:read", run_id: runId,
    }, 30);
    const source = await fetch(internalRuntimeUrl(`/runs/${runId}/source`), {
      headers: { Authorization: `Bearer ${token}` }, cache: "no-store", redirect: "error",
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(10_000)]),
    });
    if (source.status === 404) return error(404, "source_not_found");
    if (!source.ok || !source.body) return error(503, "source_unavailable");
    return new Response(source.body, { headers: { ...headers, "Content-Type": "text/plain; charset=utf-8" } });
  } catch {
    return error(503, "source_unavailable");
  }
}
