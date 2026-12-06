import type { Metadata } from "next";
import { connection } from "next/server";
import { Suspense } from "react";
import { ButtonLink } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Container, Eyebrow, Section } from "@/components/ui/layout";
import { getSession } from "@/lib/session";
import { FREE_QUOTA_RESET, FREE_RUNS_PER_WEEK } from "@/lib/entitlements";
import { PlaygroundEntryLink } from "@/components/transitions/playground-entry-link";

export const metadata: Metadata = {
  title: "Pricing",
  description: "Explore the Playground without an account. Sign in to run workflows in a free workspace.",
  alternates: { canonical: "/pricing" },
};

export default function PricingPage() {
  return (
    <Section>
      <Container className="max-w-3xl">
        <Eyebrow>Pricing</Eyebrow>
        <h1 className="mt-3 text-4xl font-semibold tracking-tight text-balance md:text-5xl">
          Build and run workflows for free.
        </h1>
        <p className="mt-4 max-w-xl text-lg/8 text-muted">
          Open the canvas to explore the refund example. Create an account when
          you’re ready to run it, make an approval decision, and inspect the result.
        </p>

        <section aria-labelledby="free-plan" className="mt-9 rounded-panel border border-line bg-surface p-6 md:p-8">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 id="free-plan" className="text-xl font-semibold">Free</h2>
            <Badge variant="accent">No payment details</Badge>
          </div>
          <p className="mt-3 font-mono text-3xl text-ink">$0</p>
          <ul className="mt-5 list-disc space-y-2 border-t border-line pt-5 pl-5 text-sm/6 text-muted">
            <li>Explore the visual editor without signing in.</li>
            <li>{FREE_RUNS_PER_WEEK} hosted runs per workspace per week. {FREE_QUOTA_RESET}</li>
            <li>Review approvals, inspect results, and run the built-in evaluation.</li>
          </ul>
          <div className="mt-6 flex flex-wrap items-center gap-3">
            <Suspense fallback={<PlaygroundEntryLink variant="primary">Open Playground</PlaygroundEntryLink>}>
              <FreeActions />
            </Suspense>
          </div>
        </section>

        <p className="mt-6 text-sm/6 text-muted">Recorded Python is reserved for Pro. Paid plans are not available yet.</p>
        <div className="mt-10 border-t border-line pt-6">
          <h2 className="text-lg font-semibold">Consulting scopes</h2>
          <p className="mt-1 text-sm/6 text-muted">See examples of what an audit, architecture review, or build sprint might include.</p>
          <ButtonLink href="/offerings/consulting" variant="secondary" className="mt-4">
            See example scopes
          </ButtonLink>
        </div>
      </Container>
    </Section>
  );
}

async function FreeActions() {
  await connection();
  const session = await getSession();
  if (session?.user?.workspaceId) {
    return <PlaygroundEntryLink variant="primary">Open Playground</PlaygroundEntryLink>;
  }
  return (
    <>
      <ButtonLink href="/register?intent=playground">Create a free account</ButtonLink>
      <PlaygroundEntryLink variant="secondary">Explore the canvas</PlaygroundEntryLink>
    </>
  );
}
