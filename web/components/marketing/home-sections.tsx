import Image from "next/image";
import { ButtonLink } from "@/components/ui/button";
import { ArrowUpRight } from "lucide-react";
import { ApprovalPreview } from "@/components/marketing/previews";
import { ConsolePreview } from "@/components/marketing/console-preview";
import { PlaygroundEntryLink } from "@/components/transitions/playground-entry-link";
import { Container, Section } from "@/components/ui/layout";

export function CanvasSection() {
  return (
    <Section id="product" className="home-chapter home-canvas">
      <Container className="max-w-7xl">
        <div className="home-sheet home-sheet--canvas" data-home-reveal="left">
          <div className="home-canvas-layout grid items-center gap-8 lg:grid-cols-[0.75fr_1.6fr] lg:gap-16">
            <div className="order-2 w-full min-w-0 max-w-md lg:order-1">
              <p className="text-sm font-medium text-accent-ink">The canvas</p>
              <h2 className="mt-3 text-3xl font-semibold tracking-tight text-balance md:text-4xl">
                A clear view of the whole workflow.
              </h2>
              <p className="mt-4 text-base/7 text-muted">
                Start with a refund review. Follow the support agent from order
                lookup to the approval decision and inspect the result in the same canvas.
              </p>
              <ButtonLink href="/offerings" variant="secondary" className="mt-6">
                Explore examples <ArrowUpRight className="size-4" aria-hidden />
              </ButtonLink>
            </div>
            <figure className="order-1 w-full min-w-0 lg:order-2">
              <div className="home-product-visual">
                <Image
                  src="/images/product/workflow-canvas.png"
                  alt="Workflow canvas with a support agent, refund decision branch, model steps, and the agent's tool approval settings."
                  width={1440}
                  height={1000}
                  sizes="(max-width: 1023px) calc(100vw - 48px), 760px"
                  className="home-canvas-image [--canvas-preview-height:none] lg:[--canvas-preview-height:calc(100dvh-14rem)]"
                  style={{ maxHeight: "var(--canvas-preview-height)" }}
                />
              </div>
              <figcaption className="mt-4 hidden flex-wrap justify-between gap-2 text-xs/5 text-muted sm:flex">
                <span>The working Playground canvas</span>
                <span>Support workflow · demo data</span>
              </figcaption>
            </figure>
          </div>
        </div>
      </Container>
    </Section>
  );
}

export function GovernanceSection() {
  return (
    <Section id="governance" className="home-chapter">
      <Container className="max-w-7xl">
        <div className="home-sheet home-sheet--governance grid items-center gap-10 lg:grid-cols-[1.12fr_0.88fr] lg:gap-20" data-home-reveal="right">
          <div className="max-w-lg lg:col-start-2 lg:row-start-1">
            <p className="text-sm font-medium text-accent-ink">Governance</p>
            <h2 className="mt-3 text-3xl font-semibold tracking-tight text-balance md:text-4xl">
              Let agents act. Keep the decision yours.
            </h2>
            <p className="mt-4 text-base/7 text-muted">
              Allow a tool to run, ask for human approval, or deny access.
              Sensitive requests pause with their arguments ready for review.
            </p>
            <dl className="mt-8 hidden divide-y divide-line border-y border-line text-sm/6 sm:block">
              <div className="grid grid-cols-[4rem_1fr] gap-4 py-4">
                <dt className="font-medium text-ink">Allow</dt>
                <dd className="text-muted">Run the permitted tool automatically.</dd>
              </div>
              <div className="grid grid-cols-[4rem_1fr] gap-4 py-4">
                <dt className="font-medium text-accent-ink">Ask</dt>
                <dd className="text-muted">Pause for approval, edits, or rejection.</dd>
              </div>
              <div className="grid grid-cols-[4rem_1fr] gap-4 py-4">
                <dt className="font-medium text-ink">Deny</dt>
                <dd className="text-muted">Keep the tool unavailable to the agent.</dd>
              </div>
            </dl>
          </div>
          <div className="relative min-w-0 lg:col-start-1 lg:row-start-1">
            <p className="mb-4 hidden text-sm font-medium text-muted sm:block">A decision before an action</p>
            <ApprovalPreview className="w-full" />
          </div>
        </div>
      </Container>
    </Section>
  );
}

export function TraceSection() {
  return (
    <Section className="home-chapter home-detail">
      <Container className="max-w-7xl">
        <div className="home-sheet home-sheet--trace grid items-center gap-10 lg:grid-cols-[0.8fr_1.2fr] lg:gap-20" data-home-reveal="left">
          <div className="max-w-lg">
            <p className="text-sm font-medium text-accent-ink">Execution</p>
            <h2 className="mt-3 text-3xl font-semibold tracking-tight text-balance md:text-4xl">
              Follow the run. Inspect each action.
            </h2>
            <p className="mt-4 text-base/7 text-muted">
              See which tool was requested, what policy decided, and where human
              approval entered the run. One sequence, without guessing what happened.
            </p>
            <p className="mt-6 hidden border-l-2 border-accent pl-4 text-sm/6 text-muted sm:block">
              Tool requests and human decisions belong in the same record—not in separate conversations.
            </p>
          </div>
          <div className="home-trace-visual relative min-w-0">
            <div className="home-event-path" aria-hidden="true">
              <span /><span /><span /><span />
            </div>
            <ConsolePreview variant="proof" />
            <p className="mt-3 text-right text-xs text-muted">
              Illustrative sample · mock tools · seeded demo data
            </p>
          </div>
        </div>
      </Container>
    </Section>
  );
}

export function ClosingCta() {
  return (
    <Section className="py-6 md:py-10" data-home-backdrop-end>
      <Container className="max-w-7xl">
        <div
          className="home-sheet grid gap-6 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-center"
          data-home-reveal="left"
        >
          <div className="max-w-2xl">
            <p className="text-sm font-medium text-accent-ink">Next step</p>
            <h2 className="mt-3 text-2xl font-semibold tracking-tight text-balance md:text-3xl">
              Build a workflow you can understand.
            </h2>
            <p className="mt-3 max-w-xl text-base/7 text-muted">
              Open the canvas to explore its nodes, policies, and sample workflow.
            </p>
          </div>
          <PlaygroundEntryLink
            variant="primary"
            className="min-h-12 w-full shrink-0 justify-between px-4 sm:w-auto sm:min-w-44"
          >
            Open Playground
            <ArrowUpRight className="size-4" aria-hidden="true" />
          </PlaygroundEntryLink>
        </div>
      </Container>
    </Section>
  );
}
