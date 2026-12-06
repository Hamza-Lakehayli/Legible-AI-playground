import type { Metadata } from "next";
import { ProviderConnections } from "@/components/dashboard/provider-connections";

export const metadata: Metadata = { title: "AI providers", robots: { index: false } };
export const instant = false;

export default function ProvidersPage() {
  return (
    <div className="mx-auto max-w-3xl space-y-4">
      <h1 className="text-2xl font-semibold">AI providers</h1>
      <ProviderConnections />
    </div>
  );
}
