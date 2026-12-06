import type { Metadata } from "next";
import { redirect } from "next/navigation";
import { requireSession } from "@/lib/session";
import { getWorkspaceForUser } from "@/lib/data/workspace";
import { FREE_QUOTA_RESET, getEntitlements } from "@/lib/entitlements";

export const metadata: Metadata = {
  title: "Billing",
  robots: { index: false },
};

export const instant = false;

export default async function BillingPage() {
  const session = await requireSession();
  const workspace = session.user.workspaceId
    ? await getWorkspaceForUser(session.user.id)
    : null;
  if (!workspace) redirect("/login");

  const entitlements = await getEntitlements(workspace.id);

  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Billing</h1>
        <p className="mt-1 text-sm text-muted">
          View the plan and run allowance for your workspace.
        </p>
      </div>

      <section className="rounded-panel border border-line bg-surface">
        <h2 className="border-b border-line px-6 py-3 text-sm font-medium text-ink">
          Current plan
        </h2>
        <div className="grid grid-cols-2 gap-px bg-line md:grid-cols-3">
          {[
            { label: "Plan", value: entitlements.plan },
            { label: "Status", value: entitlements.status },
            { label: `Runs per ${entitlements.runQuota.period}`, value: String(entitlements.runQuota.limit) },
          ].map((item) => (
            <div key={item.label} className="bg-surface px-6 py-5">
              <p className="font-mono text-[11px] tracking-wide text-muted uppercase">
                {item.label}
              </p>
              <p className="mt-1 font-mono text-xl text-ink">{item.value}</p>
            </div>
          ))}
        </div>
        {entitlements.runQuota.period === "week" && (
          <p className="px-6 py-3 text-sm text-muted">{FREE_QUOTA_RESET}</p>
        )}
        <p className="border-t border-line px-6 py-3 text-sm/6 text-muted">
          Paid plans are not available yet.
        </p>
      </section>

    </div>
  );
}
