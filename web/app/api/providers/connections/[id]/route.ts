import { providerControl } from "@/lib/provider-control";

export async function DELETE(request: Request, { params }: { params: Promise<{ id: string }> }) {
  return providerControl(request, "revoke", (await params).id);
}
