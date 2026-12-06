"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { saveWorkspaceGuardrails } from "@/actions/guardrails";
import { Button } from "@/components/ui/button";

export function GuardrailForm({ piiMode, requiresApproval, revision }: {
  piiMode: "redact" | "block"; requiresApproval: boolean; revision: number;
}) {
  const router = useRouter();
  const [status, setStatus] = useState("");
  const [pending, setPending] = useState(false);

  async function save(form: FormData) {
    setPending(true);
    try {
      const result = await saveWorkspaceGuardrails(form);
      setStatus(result.message);
      if (result.ok) router.refresh();
    } catch {
      setStatus("Workspace policy is temporarily unavailable.");
    } finally {
      setPending(false);
    }
  }

  return (
    <form action={save} className="space-y-4">
      <input type="hidden" name="revision" value={revision} />
      <label className="grid gap-1 text-sm font-medium">
        Email and international phone numbers
        <select name="pii_mode" defaultValue={piiMode} disabled={pending}
          className="w-fit rounded-control border border-line bg-surface px-3 py-2 text-sm">
          <option value="redact">Mask in text</option>
          <option value="block">Block affected input or model output</option>
        </select>
      </label>
      <label className="flex items-start gap-2 text-sm">
        <input name="require_refund_approval" type="checkbox" defaultChecked={requiresApproval} disabled={pending} />
        Require a human decision for every refund
      </label>
      <Button type="submit" disabled={pending}>{pending ? "Saving…" : "Save workspace policy"}</Button>
      <p role="status" className="text-sm text-muted">{status}</p>
    </form>
  );
}
