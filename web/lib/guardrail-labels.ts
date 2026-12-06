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
