import type { Metadata } from "next";
import { ShieldCheck } from "lucide-react";
import { ButtonLink } from "@/components/ui/button";
import { requireSession } from "@/lib/session";

export const metadata: Metadata = {
  title: "Approvals",
  robots: { index: false },
};

export const instant = false;

export default async function ApprovalsPage() {
  await requireSession();

  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Approvals</h1>
        <p className="mt-1 text-sm text-muted">
          Review decisions inside your active Playground run.
        </p>
      </div>

      <section aria-labelledby="where-to-review" className="space-y-3 rounded-panel border border-line bg-surface p-6">
        <ShieldCheck className="size-5 text-accent-ink" aria-hidden />
        <h2 id="where-to-review" className="font-semibold">Where to review a tool call</h2>
        <p className="max-w-prose text-sm/6 text-muted">
          Return to the browser tab that started the run. If you reload that tab, the
          Playground reconnects to the run so you can inspect the arguments and approve, edit, or reject.
        </p>
        <ButtonLink href="/playground" variant="secondary" size="sm">Open Playground</ButtonLink>
      </section>
    </div>
  );
}
