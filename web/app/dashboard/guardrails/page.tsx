import type { Metadata } from "next";
import { getWorkspaceGuardrails } from "@/actions/guardrails";
import { GuardrailForm } from "@/components/dashboard/guardrail-form";
import { guardrailLabel } from "@/lib/guardrail-labels";

export const metadata: Metadata = { title: "Guardrails", robots: { index: false } };
export const instant = false;

export default async function GuardrailsPage() {
  const result = await getWorkspaceGuardrails();
  const policy = result?.policy;
  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Guardrails</h1>
        <p className="mt-1 text-sm/6 text-muted">
          Legible checks supported email, international phone, payment card and secret formats.
          Use synthetic data; these checks do not detect all personal information.
        </p>
      </div>
      <section className="space-y-4 rounded-panel border border-line bg-surface p-6" aria-labelledby="workspace-policy">
        <h2 id="workspace-policy" className="font-semibold">Workspace policy</h2>
        {policy ? (
          <>
            <p className="text-sm/6 text-muted">
              Rules v{policy.version} · revision {policy.revision}. Changes apply to new runs.
              Cards and recognized secrets are always blocked.
            </p>
            {result.canEdit ? (
              <GuardrailForm piiMode={policy.pii_mode} requiresApproval={policy.require_refund_approval} revision={policy.revision} />
            ) : (
              <p className="text-sm/6">
                Email and international phone: {policy.pii_mode === "block" ? "Block" : "Mask in text"}.
                Refund approval floor: {policy.require_refund_approval ? "Required for every refund" : "Workflow policy"}.
                Pro owners can change workspace policy.
              </p>
            )}
          </>
        ) : <p role="status">Workspace policy is temporarily unavailable.</p>}
      </section>
      {result?.canEdit && policy && (
        <section className="space-y-3 rounded-panel border border-line bg-surface p-6" aria-labelledby="policy-evidence">
          <h2 id="policy-evidence" className="font-semibold">Recent policy decisions</h2>
          <p className="text-sm/6 text-muted">Latest 1,000 protected runs from the last seven UTC days.
            Runs rejected before admission are excluded. A run can appear in more than one row.</p>
          {!policy.decision_counts ? <p role="status">Decision counts are unavailable.</p> :
            policy.decision_counts.length === 0 ? <p>No decisions were recorded in this sample.</p> : (
              <ul className="divide-y divide-line text-sm">
                {policy.decision_counts.map(({ category, action, count, affected_runs }) => {
                  const label = guardrailLabel(category, action);
                  return label && <li className="py-2" key={`${category}:${action}`}>
                    {label}: {count} across {affected_runs} runs
                  </li>;
                })}
              </ul>
            )}
        </section>
      )}
    </div>
  );
}
