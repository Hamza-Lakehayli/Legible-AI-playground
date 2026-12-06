import { providerControl } from "@/lib/provider-control";

export function GET(request: Request) {
  return providerControl(request, "allowances");
}
