import type { Metadata } from "next";
import { Suspense } from "react";
import { RegisterForm } from "@/components/auth/register-form";
import { Container, Section } from "@/components/ui/layout";
import { FREE_QUOTA_RESET, FREE_RUNS_PER_WEEK } from "@/lib/entitlements";

export const metadata: Metadata = {
  title: "Create an account",
  description: "Create a free workspace to run your Playground workflows.",
  robots: { index: false },
};

export default function RegisterPage({ searchParams }: PageProps<"/register">) {
  return (
    <Section className="py-20 md:py-28">
      <Container className="max-w-sm">
        <h1 className="text-2xl font-semibold tracking-tight">
          Create your workspace
        </h1>
        <p className="mt-2 text-sm/6 text-muted">
          {FREE_RUNS_PER_WEEK} hosted runs per week in your personal workspace. {FREE_QUOTA_RESET}
          No payment details needed.
        </p>
        <div className="mt-8 rounded-panel border border-line bg-surface p-6">
          <Suspense fallback={<p role="status">Loading the registration form…</p>}>
            <RegisterForIntent searchParams={searchParams} />
          </Suspense>
        </div>
      </Container>
    </Section>
  );
}

async function RegisterForIntent({ searchParams }: Pick<PageProps<"/register">, "searchParams">) {
  return <RegisterForm fromPlayground={(await searchParams).intent === "playground"} />;
}
