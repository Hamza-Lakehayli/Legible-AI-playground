type UsageDimension = { status: "reported" | "partial"; knownTokens: number } | { status: "unknown" };

export type ProviderUsage = { input: UsageDimension; output: UsageDimension };

function dimension(value: unknown): UsageDimension {
  if (value && typeof value === "object" && "status" in value && "known_tokens" in value
    && (value.status === "reported" || value.status === "partial")
    && typeof value.known_tokens === "number" && Number.isSafeInteger(value.known_tokens) && value.known_tokens >= 0) {
    return { status: value.status, knownTokens: value.known_tokens };
  }
  return { status: "unknown" };
}

export function parseProviderUsage(value: unknown): ProviderUsage {
  return {
    input: dimension(value && typeof value === "object" && "input" in value ? value.input : null),
    output: dimension(value && typeof value === "object" && "output" in value ? value.output : null),
  };
}

export function describeProviderUsage(dimension: UsageDimension): string {
  if (dimension.status === "unknown") return "Unknown";
  const count = new Intl.NumberFormat().format(dimension.knownTokens);
  return dimension.status === "partial" ? `Partially reported: ${count} known` : count;
}
