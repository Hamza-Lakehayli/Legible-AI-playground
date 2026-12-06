import { providerControl } from "@/lib/provider-control";

export async function POST(request: Request, { params }: { params: Promise<{ id: string }> }) {
  return providerControl(request, "test", (await params).id);
}
