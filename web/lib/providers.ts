export const providerNames = {
  openai: "OpenAI", groq: "Groq", openrouter: "OpenRouter",
} as const;
export type ProviderId = keyof typeof providerNames;
export type FundingMode = "hosted_free" | "byok";

export function isProvider(value: unknown): value is ProviderId {
  return typeof value === "string" && Object.hasOwn(providerNames, value);
}

export type ProviderRoute = {
  provider_id: ProviderId; model_id: string; funding_mode: FundingMode;
  tools: boolean; disclosure: string; upstream: string | null; protocol: "openai_chat";
  consent_revision?: string;
};
export type ProviderConnection = {
  id: string; provider_id: ProviderId; generation: number;
  check_status: "connected" | "invalid" | "rate_limited" | "unavailable" | null;
  created_at: string; rotated_at: string; checked_at: string | null;
};
export type Allowance = { limit: number; remaining: number; period: "week" | "day"; resets_at: string };
export type ProviderAllowances = {
  hosted_free: Allowance; byok: Allowance; accepting: boolean; hosted_available: boolean;
};
export type InferenceSelection = {
  funding_mode: FundingMode;
  model_selection?: {
    provider_id: ProviderId; model_id: string; connection_id?: string; connection_generation?: number;
    consent_revisions?: Record<string, string>;
  };
};
