import type { Metadata } from "next";
import { Suspense } from "react";
import { LoginForm } from "@/components/auth/login-form";
import { Container, Section } from "@/components/ui/layout";

export const metadata: Metadata = {
  title: "Log in",
  description: "Log in to your workspace.",
  robots: { index: false },
};

export default function LoginPage({ searchParams }: PageProps<"/login">) {
  return (
    <Section className="py-20 md:py-28">
      <Container className="max-w-sm">
        <h1 className="text-2xl font-semibold tracking-tight">Log in</h1>
        <p className="mt-2 text-sm/6 text-muted">
          Sign in to run workflows and see your workspace activity.
        </p>
        <div className="mt-8 rounded-panel border border-line bg-surface p-6">
          <Suspense fallback={<p role="status">Loading the sign-in form…</p>}>
            <LoginForIntent searchParams={searchParams} />
          </Suspense>
        </div>
      </Container>
    </Section>
  );
}

async function LoginForIntent({ searchParams }: Pick<PageProps<"/login">, "searchParams">) {
  return <LoginForm fromPlayground={(await searchParams).intent === "playground"} />;
}
