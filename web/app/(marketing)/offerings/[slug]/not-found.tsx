import { ButtonLink } from "@/components/ui/button";
import { Container, Section } from "@/components/ui/layout";

export default function ExampleNotFound() {
  return (
    <Section>
      <Container className="max-w-3xl">
        <h1 className="text-4xl font-semibold tracking-tight">Example not found</h1>
        <p className="mt-4 text-base/7 text-muted">Choose an available example to continue.</p>
        <ButtonLink href="/offerings" className="mt-6">Explore examples</ButtonLink>
      </Container>
    </Section>
  );
}
