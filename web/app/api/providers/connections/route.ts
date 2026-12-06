import { providerControl } from "@/lib/provider-control";

export function GET(request: Request) {
  return providerControl(request, "list");
}

export function POST(request: Request) {
  return providerControl(request, "save");
}
