import type { Metadata } from "next";
import { redirect } from "next/navigation";
import Link from "next/link";
import { ScrollText } from "lucide-react";
import { requireSession } from "@/lib/session";
import { getWorkspaceForUser } from "@/lib/data/workspace";
import { listRuns, type RuntimeRun } from "@/lib/data/runs";
import { describeProviderUsage, parseProviderUsage } from "@/lib/provider-usage";
import { EmptyState } from "@/components/dashboard/empty-state";

export const metadata: Metadata = {
  title: "Runs",
  robots: { index: false },
};

export const instant = false;

function runUsage(run: RuntimeRun) {
  if (run.providerUsageSummary !== null) {
    const summary = parseProviderUsage(run.providerUsageSummary);
    return <>
      <div>Input: {describeProviderUsage(summary.input)}</div>
      <div>Output: {describeProviderUsage(summary.output)}</div>
    </>;
  }
  return run.endedAt ? `${run.tokensIn} in / ${run.tokensOut} out` : "—";
}

export default async function RunsPage() {
  const session = await requireSession();
  const workspace = session.user.workspaceId
    ? await getWorkspaceForUser(session.user.id)
    : null;
  if (!workspace) redirect("/login");

  const runs = await listRuns(workspace.id, 20);

  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Runs</h1>
        <p className="mt-1 text-sm text-muted">
          Latest 20 runs for this workspace, newest first.
        </p>
      </div>

      <div className="overflow-hidden rounded-panel border border-line bg-surface">
        {runs.length === 0 ? (
          <EmptyState
            icon={ScrollText}
            title="No runs recorded"
            detail="Start a workflow in the Playground to see its status and recorded token usage here."
            action={{ label: "Open Playground", href: "/playground" }}
          />
        ) : (
          <div role="region" aria-label="Latest runs table" tabIndex={0} className="overflow-x-auto focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-line text-left">
                  <th scope="col" className="px-6 py-3 font-medium text-muted">Run</th>
                  <th scope="col" className="px-6 py-3 font-medium text-muted">Workflow</th>
                  <th scope="col" className="px-6 py-3 font-medium text-muted">Status</th>
                  <th scope="col" className="px-6 py-3 font-medium text-muted">Tokens</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {runs.map((run) => (
                  <tr key={run.id}>
                    <td className="px-6 py-3">
                      <p className="font-mono text-xs">{run.id}</p>
                      {run.userId === session.user.id && /^run_[a-f0-9]{32}$/.test(run.id) && (
                        <Link className="mt-1 inline-block text-xs text-accent-ink underline"
                          href={`/dashboard/runs/${run.id}/source`}>View recorded Python</Link>
                      )}
                    </td>
                    <td className="px-6 py-3">{run.demo}</td>
                    <td className="px-6 py-3 font-mono text-xs">{run.status}</td>
                    <td className="px-6 py-3 font-mono text-xs text-muted">
                      {runUsage(run)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
