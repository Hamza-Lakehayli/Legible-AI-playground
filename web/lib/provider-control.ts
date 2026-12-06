import "server-only";
import { getSession } from "@/lib/session";
import { getWorkspaceForUser } from "@/lib/data/workspace";
import { getEntitlements } from "@/lib/entitlements";
import { reserveAuthAttempt } from "@/lib/auth-rate-limit";
import { internalRuntimeUrl, issueRuntimeGrant } from "@/lib/runtime-token";
import { env } from "@/lib/env";
import { isProvider } from "@/lib/providers";

type Operation = "catalog" | "list" | "save" | "revoke" | "test" | "allowances";
const headers = { "Cache-Control": "private, no-store" };
const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
const response = (status: number, code: string) => Response.json({ code }, { status, headers });

async function readSecret(request: Request) {
  if (request.headers.get("content-type")?.split(";")[0] !== "application/json" || !request.body) return null;
  const reader = request.body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let size = 0;
  let text = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > 4096) return null;
      text += decoder.decode(value, { stream: true });
    }
    const value: unknown = JSON.parse(text + decoder.decode());
    if (!value || typeof value !== "object" || !("provider" in value) || !("api_key" in value) ||
        Object.keys(value).length !== 2 || !isProvider(value.provider) ||
        typeof value.api_key !== "string" || !/^[!-~]{8,1024}$/.test(value.api_key)) return null;
    return { provider: value.provider, api_key: value.api_key };
  } catch {
    return null;
  } finally {
    await reader.cancel().catch(() => undefined);
  }
}

const states = new Set(["connected", "invalid", "rate_limited", "unavailable", "disconnected"]);
function metadata(row: Record<string, unknown>) {
  return {
    id: row.id, provider_id: row.provider_id, generation: row.generation, check_status: row.check_status,
    created_at: row.created_at, rotated_at: row.rotated_at, checked_at: row.checked_at,
  };
}

export async function providerControl(request: Request, operation: Operation, connection?: string) {
  try {
    if (operation === "catalog") {
      const upstream = await fetch(internalRuntimeUrl("/provider-catalog"), {
        cache: "no-store", redirect: "error", signal: AbortSignal.timeout(5000),
      });
      if (!upstream.ok) return response(503, "provider_unavailable");
      const body = await upstream.json();
      return Response.json({ routes: body.routes }, { headers });
    }
    const write = operation === "save" || operation === "revoke" || operation === "test";
    if (write && (!env.NEXT_PUBLIC_SITE_URL ||
        request.headers.get("origin") !== new URL(env.NEXT_PUBLIC_SITE_URL).origin)) return response(403, "origin_denied");
    const session = await getSession();
    if (!session?.user?.id) return response(401, "sign_in_required");
    const workspace = await getWorkspaceForUser(session.user.id);
    if (!workspace || workspace.id !== session.user.workspaceId) return response(404, "workspace_unavailable");
    if ((operation === "test" || operation === "revoke") && (!connection || !uuid.test(connection))) {
      return response(404, "connection_missing");
    }
    if (write) {
      const limit = await reserveAuthAttempt("provider", session.user.id);
      if (limit.kind === "unavailable") return response(503, "provider_unavailable");
      if (limit.kind === "limited") return Response.json({ code: "provider_action_limited" }, {
        status: 429, headers: { ...headers, "Retry-After": String(limit.retryAfter) },
      });
    }
    const save = operation === "save" ? await readSecret(request) : null;
    if (operation === "save" && !save) return response(422, "invalid_connection");
    const entitlement = operation === "allowances" ? await getEntitlements(workspace.id) : null;
    const quota = entitlement?.runQuota;
    const { token } = issueRuntimeGrant({
      sub: session.user.id, ws: workspace.id, purpose: `providers:${operation}`, aud: "legible-runtime",
      ...(connection ? { connection } : {}), ...(save ? { provider: save.provider } : {}),
      ...(quota && entitlement ? { plan: entitlement.plan,
        limits: quota.period === "week" ? { runs_per_week: quota.limit } : { runs_per_day: quota.limit } } : {}),
    }, 30);
    const path = operation === "allowances" ? "/provider-allowances" :
      `/provider-connections${connection ? `/${connection}` : ""}${operation === "test" ? "/test" : ""}`;
    const upstream = await fetch(internalRuntimeUrl(path, true), {
      method: operation === "revoke" ? "DELETE" : write ? "POST" : "GET",
      headers: { Authorization: `Bearer ${token}`, ...(save ? { "Content-Type": "application/json" } : {}) },
      body: save ? JSON.stringify({ api_key: save.api_key }) : undefined,
      cache: "no-store", redirect: "error", signal: AbortSignal.timeout(8000),
    });
    if (!upstream.ok) {
      if (upstream.status === 409 && (operation === "save" || operation === "revoke")) {
        const body = await upstream.json().catch(() => null);
        if (body?.code === "connection_busy") return response(409, "connection_busy");
      }
      return response(upstream.status === 404 ? 404 : upstream.status === 422 ? 422 : 503,
        upstream.status === 404 ? "connection_missing" : upstream.status === 422 ? "invalid_connection" : "provider_unavailable");
    }
    const data = await upstream.json();
    const safe = operation === "save" ? metadata(data) :
      operation === "list" ? { connections: data.connections.map(metadata) } :
      operation === "allowances" ? { hosted_free: data.hosted_free, byok: data.byok,
        accepting: data.accepting, hosted_available: data.hosted_available } :
      { status: states.has(data.status) ? data.status : "unavailable" };
    return Response.json(safe, { headers });
  } catch {
    return response(503, "provider_unavailable");
  }
}
