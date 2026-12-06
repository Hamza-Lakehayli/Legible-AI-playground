"use server";

import { getSession } from "@/lib/session";
import { getWorkspaceForUser } from "@/lib/data/workspace";
import { getEntitlements } from "@/lib/entitlements";
import { internalRuntimeUrl, issueRuntimeGrant } from "@/lib/runtime-token";
import { reserveAuthAttempt } from "@/lib/auth-rate-limit";

async function requestGuardrails(change?: { pii_mode: "redact" | "block"; require_refund_approval: boolean; revision: number }) {
  const session = await getSession();
  if (!session?.user?.id) return null;
  const workspace = await getWorkspaceForUser(session.user.id);
  if (!workspace || workspace.id !== session.user.workspaceId) return null;
  const canEdit = (await getEntitlements(workspace.id)).canManageGuardrails;
  if (change && !canEdit) return { canEdit, response: null };
  if (change && (await reserveAuthAttempt("mint", session.user.id)).kind !== "allowed") {
    return { canEdit, response: null };
  }
  const { token } = issueRuntimeGrant({
    sub: session.user.id, ws: workspace.id, aud: "legible-runtime", purpose: change ? "policy:write" : "policy:read",
    ...(canEdit && !change ? { include_summary: true } : {}),
  }, 30);
  const response = await fetch(internalRuntimeUrl("/workspace-guardrails"), {
    method: change ? "PUT" : "GET",
    headers: { Authorization: `Bearer ${token}`, ...(change ? { "Content-Type": "application/json" } : {}) },
    body: change ? JSON.stringify(change) : undefined,
    cache: "no-store", redirect: "error", signal: AbortSignal.timeout(5000),
  });
  return { canEdit, response };
}

export async function getWorkspaceGuardrails() {
  try {
    const result = await requestGuardrails();
    if (!result?.response?.ok) return null;
    const policy = await result.response.json() as {
      pii_mode: "redact" | "block"; require_refund_approval: boolean; revision: number; version: number;
      decision_counts?: { category: string; action: string; affected_runs: number; count: number }[];
    };
    return { policy, canEdit: result.canEdit };
  } catch {
    return null;
  }
}

export async function saveWorkspaceGuardrails(formData: FormData) {
  const piiMode = formData.get("pii_mode");
  const rawRevision = formData.get("revision");
  const approval = formData.get("require_refund_approval");
  if ((piiMode !== "redact" && piiMode !== "block") ||
      typeof rawRevision !== "string" || !/^\d{1,10}$/.test(rawRevision) || Number(rawRevision) >= 2147483647 ||
      (approval !== null && approval !== "on")) {
    return { ok: false, message: "The submitted policy settings are invalid." };
  }
  try {
    const result = await requestGuardrails({
      pii_mode: piiMode, require_refund_approval: approval === "on", revision: Number(rawRevision),
    });
    if (!result?.canEdit) return { ok: false, message: "An active Pro workspace is required to change policy." };
    if (result.response?.status === 409) {
      return { ok: false, message: "Policy changed since you opened this form. Reload and review it." };
    }
    if (result.response?.ok) return { ok: true, message: "Policy saved for new runs." };
  } catch {
    // Credentials and upstream response bodies are deliberately not returned.
  }
  return { ok: false, message: "Workspace policy is temporarily unavailable." };
}
