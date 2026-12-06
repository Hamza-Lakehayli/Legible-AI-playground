import type { Metadata } from "next";
import { ButtonLink } from "@/components/ui/button";
import { PlaygroundEntryLink } from "@/components/transitions/playground-entry-link";
import { Container, Eyebrow, Section } from "@/components/ui/layout";

export const metadata: Metadata = {
  title: "About",
  description:
    "How Legible helps developers build and inspect AI workflows with human approvals.",
  alternates: { canonical: "/about" },
};

export default function AboutPage() {
  return (
    <Section>
      <Container className="max-w-3xl">
        <Eyebrow>About</Eyebrow>
        <h1 className="mt-3 text-4xl font-semibold tracking-tight text-balance md:text-5xl">
          Understand what your agents do.
        </h1>

        <div className="mt-10 space-y-6 text-[17px]/8 text-ink">
          <p>
            Legible is a Playground for developers building AI workflows. Start with
            a refund review: inspect the tool arguments, make the approval decision,
            and follow the execution step by step.
          </p>
          <p>
            The canvas is open to explore. Sign in to run a workflow, inspect its output
            and usage. Revealing the run’s recorded Python is reserved for Pro.
          </p>
        </div>

        <div className="mt-12 border-t border-line pt-10">
          <h2 className="text-2xl font-semibold tracking-tight">What this site is</h2>
          <ul className="mt-4 list-disc space-y-2 pl-5 text-[15px]/7 text-muted">
            <li>Hosted runs send your inputs to a model provider. Use sample data and keep sensitive information out of run inputs.</li>
            <li>The refund tools operate on seeded demo data. They do not issue real refunds.</li>
            <li>The Examples pages label runnable workflows and illustrations separately.</li>
          </ul>
        </div>

        <div className="mt-12 border-t border-line pt-10">
          <h2 className="text-2xl font-semibold tracking-tight">How it is built</h2>
          <dl className="mt-4 divide-y divide-line rounded-panel border border-line bg-surface">
            {[
              { label: "Web app", value: "Next.js 16 App Router · Server Components · Tailwind CSS" },
              { label: "Runtime", value: "Python FastAPI service — agents, policies, SSE" },
              { label: "Database", value: "PostgreSQL with two schemas: web (Next.js) and runtime (FastAPI)" },
              { label: "Model", value: "NVIDIA-hosted model for the Playground" },
              { label: "Auth", value: "Auth.js — credentials first, JWT sessions, personal workspaces" },
            ].map((row) => (
              <div key={row.label} className="grid gap-1 px-5 py-4 sm:grid-cols-[160px_1fr] sm:gap-6">
                <dt className="text-sm font-medium text-ink">{row.label}</dt>
                <dd className="font-mono text-[13px]/6 text-muted">{row.value}</dd>
              </div>
            ))}
          </dl>
        </div>

        <div className="mt-12 flex flex-wrap gap-3">
          <ButtonLink href="/offerings">Explore examples</ButtonLink>
          <PlaygroundEntryLink variant="secondary">
            Open Playground
          </PlaygroundEntryLink>
        </div>
      </Container>
    </Section>
  );
}
