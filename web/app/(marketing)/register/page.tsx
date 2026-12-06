import type { Metadata } from "next";
import { RegisterForm } from "@/components/auth/register-form";
import { Container, Section } from "@/components/ui/layout";
import { FREE_RUNS_PER_DAY } from "@/lib/entitlements";

export const metadata: Metadata = {
  title: "Create an account",
  description: "Create a free workspace to run your Playground workflows.",
  robots: { index: false },
};

export default function RegisterPage() {
  return (
    <Section className="py-20 md:py-28">
      <Container className="max-w-sm">
        <h1 className="text-2xl font-semibold tracking-tight">
          Create your workspace
        </h1>
        <p className="mt-2 text-sm/6 text-muted">
          Run up to {FREE_RUNS_PER_DAY} workflows per day in your personal workspace.
          No payment details needed.
        </p>
        <div className="mt-8 rounded-panel border border-line bg-surface p-6">
          <RegisterForm />
        </div>
      </Container>
    </Section>
  );
}
