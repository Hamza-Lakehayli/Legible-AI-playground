const categories: Record<string, string> = {
  email: "Email address",
  phone: "International phone number",
  card: "Payment card pattern",
  secret: "Recognized secret",
  scan_limit: "Inspection limit",
  approval: "Refund approval",
};

const actions: Record<string, string> = {
  redacted: "Masked",
  blocked: "Blocked",
  approval_required: "Approval required",
};

export function guardrailLabel(category: unknown, action: unknown) {
  if (typeof category !== "string" || typeof action !== "string" ||
      !Object.hasOwn(categories, category) || !Object.hasOwn(actions, action)) return null;
  return `${categories[category]} · ${actions[action]}`;
}

const blockedMessages: Record<string, string> = {
  email: "Guardrail blocked an email address. Remove it or use a placeholder such as [EMAIL].",
  phone: "Guardrail blocked an international phone number. Remove it or use [PHONE].",
  card: "Guardrail blocked a payment card pattern. Remove the card number and try again.",
  secret: "Guardrail blocked a recognized secret. Remove the credential and try again.",
  scan_limit: "Guardrail inspection limit reached. Shorten the input or simplify its structure.",
};

export function guardrailBlockedMessage(category: unknown): string {
  return typeof category === "string" && Object.hasOwn(blockedMessages, category)
    ? blockedMessages[category]
    : "A guardrail blocked the request. Remove sensitive values and try again.";
}
