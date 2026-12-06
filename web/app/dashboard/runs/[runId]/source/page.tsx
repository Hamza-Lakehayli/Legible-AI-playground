import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { CodePanel } from "@/components/builder/flow/code-panel";
import { getRun } from "@/lib/data/runs";
import { getWorkspaceForUser } from "@/lib/data/workspace";
import { requireSession } from "@/lib/session";

export const metadata: Metadata = { title: "Recorded Python", robots: { index: false } };
export const instant = false;

export default async function RunSourcePage({ params }: PageProps<"/dashboard/runs/[runId]/source">) {
  const { user } = await requireSession();
  const { runId } = await params;
  const workspace = await getWorkspaceForUser(user.id);
  if (!workspace || workspace.id !== user.workspaceId || !/^run_[a-f0-9]{32}$/.test(runId) ||
      !(await getRun(runId, workspace.id, user.id))) notFound();

  return (
    <section className="mx-auto max-w-4xl space-y-4">
      <Link href="/dashboard/runs" className="text-sm text-accent-ink underline">Back to runs</Link>
      <h1 className="text-2xl font-semibold">Recorded Python</h1>
      <p className="break-all font-mono text-xs text-muted">{runId}</p>
      <CodePanel key={runId} runId={runId} starting={false} />
    </section>
  );
}
