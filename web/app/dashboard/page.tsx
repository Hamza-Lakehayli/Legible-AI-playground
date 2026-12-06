import type { Metadata } from "next";
import { redirect } from "next/navigation";
import { ScrollText } from "lucide-react";
import { requireSession } from "@/lib/session";
import { getWorkspaceForUser } from "@/lib/data/workspace";
import { FREE_QUOTA_RESET, getEntitlements } from "@/lib/entitlements";
import { listRuns } from "@/lib/data/runs";
import { EmptyState } from "@/components/dashboard/empty-state";
import { ButtonLink } from "@/components/ui/button";

export const metadata: Metadata = {
  title: "Overview",
  robots: { index: false },
};

/** Auth-gated segment: blocking by declaration, consistent with the layout. */
export const instant = false;

export default async function DashboardPage() {
  const session = await requireSession();
  const workspace = session.user.workspaceId
    ? await getWorkspaceForUser(session.user.id)
    : null;
  if (!workspace) redirect("/login");

  const entitlements = await getEntitlements(workspace.id);
  const runs = await listRuns(workspace.id, 5);

  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Overview</h1>
        <p className="mt-1 text-sm text-muted">
          {workspace.name} — plan, run allowance, and recent activity.
        </p>
      </div>

      {/* Plan + limits */}
      <section aria-labelledby="plan-heading" className="rounded-panel border border-line bg-surface">
        <h2 id="plan-heading" className="border-b border-line px-6 py-3 text-sm font-medium text-ink">
          Plan & limits
        </h2>
        <dl className="grid grid-cols-2 gap-px bg-line">
          {[
            { label: "Plan", value: entitlements.plan },
            { label: `Runs per ${entitlements.runQuota.period}`, value: String(entitlements.runQuota.limit) },
          ].map((item) => (
            <div key={item.label} className="bg-surface px-6 py-5">
              <dt className="font-mono text-[11px] tracking-wide text-muted uppercase">
                {item.label}
              </dt>
              <dd className="mt-1 font-mono text-xl text-ink">{item.value}</dd>
            </div>
          ))}
        </dl>
        {entitlements.runQuota.period === "week" && (
          <p className="px-6 py-3 text-sm text-muted">{FREE_QUOTA_RESET}</p>
        )}
      </section>

      {/* Recent runs */}
      <section aria-labelledby="runs-heading" className="rounded-panel border border-line bg-surface">
        <div className="flex items-center justify-between border-b border-line px-6 py-3">
          <h2 id="runs-heading" className="text-sm font-medium text-ink">
            Recent runs
          </h2>
          <span className="font-mono text-xs text-muted">{runs.length} / 5 shown</span>
        </div>
        {runs.length === 0 ? (
          <EmptyState
            icon={ScrollText}
            title="No runs yet"
            detail="Start a workflow in the Playground. Its status will appear here."
            action={{ label: "Open Playground", href: "/playground" }}
          />
        ) : (
          <ul className="divide-y divide-line">
            {runs.map((run) => (
              <li key={run.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-6 py-3 text-sm">
                <span className="min-w-0 break-all font-mono text-xs text-muted">{run.id}</span>
                <span className="text-ink">{run.demo}</span>
                <span className="ml-auto font-mono text-xs text-muted">{run.status}</span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="approvals-heading" className="rounded-panel border border-line bg-surface">
        <h2 id="approvals-heading" className="border-b border-line px-6 py-3 text-sm font-medium text-ink">
          Run approvals
        </h2>
        <div className="space-y-3 px-6 py-4">
          <p className="text-sm/6 text-muted">Review decisions in your active Playground run.</p>
          <ButtonLink href="/playground" variant="secondary" size="sm">Open Playground</ButtonLink>
        </div>
      </section>
    </div>
  );
}
