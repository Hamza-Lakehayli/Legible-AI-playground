"use client";

import { useEffect, useRef, useState } from "react";
import { Button, ButtonLink } from "@/components/ui/button";
import { createRunClient, LAST_WORKFLOW_SOURCE_RUN, SourceAccessError } from "@/lib/run-client";

export function CodePanel({ runId, starting }: {
  runId: string | null;
  starting: boolean;
}) {
  const [client] = useState(() => createRunClient());
  const [savedRunId] = useState(() => {
    try {
      return typeof window === "undefined" ? null : sessionStorage.getItem(LAST_WORKFLOW_SOURCE_RUN);
    } catch {
      return null;
    }
  });
  const id = runId ?? (starting ? null : savedRunId);
  const [python, setPython] = useState<string>();
  const [feedback, setFeedback] = useState("");
  const [pending, setPending] = useState(false);
  const [locked, setLocked] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => {
    function clearOnLeave() {
      request.current?.abort();
      setPython(undefined);
      setFeedback("");
      setPending(false);
    }
    window.addEventListener("pagehide", clearOnLeave);
    return () => {
      window.removeEventListener("pagehide", clearOnLeave);
      request.current?.abort();
    };
  }, []);

  async function reveal(copy: boolean) {
    if (!id || pending) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setFeedback("");
    setPending(true);
    setLocked(false);
    try {
      const text = await client.readWorkflowSource(id, controller.signal);
      if (controller.signal.aborted) return;
      setPython(text);
      if (copy) {
        await navigator.clipboard.writeText(text);
        if (!controller.signal.aborted) setFeedback("Python copied.");
      }
    } catch (reason) {
      if (controller.signal.aborted) return;
      setPython(undefined);
      setLocked(reason instanceof SourceAccessError && reason.status === 403);
      setFeedback(reason instanceof SourceAccessError ? reason.message : "Could not reveal or copy the source. Try again.");
    } finally {
      if (!controller.signal.aborted) setPending(false);
    }
  }

  if (!python) {
    return (
      <div className="space-y-2 text-sm text-muted">
        <p role="status">
          {pending ? "Checking access…" : feedback || "Recorded Python is a Pro feature."}
        </p>
        {!id && <p>Run a workflow to create a source snapshot.</p>}
        {id && <Button disabled={pending} variant="secondary" onClick={() => void reveal(false)}>Reveal Python</Button>}
        {locked && <ButtonLink href="/pricing" variant="secondary">View plans</ButtonLink>}
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-lg font-semibold">Python from this run</h2>
        <Button disabled={pending} className="min-h-11" onClick={() => void reveal(true)}>Copy Python</Button>
      </div>
      <p className="text-sm text-muted">
        This snapshot uses the run’s workflow and Python modules. Edits to the canvas
        appear here after a new run. Local input, provider configuration, and model responses can differ.
      </p>
      <p role="status" className="text-sm text-muted">{pending ? "Checking access…" : feedback}</p>
      <details className="rounded-panel border border-line px-3">
        <summary className="cursor-pointer py-3 text-sm font-medium">Run locally</summary>
        <p className="text-sm text-muted">
          Save the copied code as <code>workflow.py</code> and use Python 3.13.
          Set the provider API key named at the top of the snapshot. Older snapshots use
          <code> NVIDIA_API_KEY</code>. Local execution uses your own provider account.
          The launcher prompts for input and approvals. The tools are mocks.
        </p>
        <p className="pt-3 text-xs font-medium">Windows PowerShell</p>
        <pre className="overflow-x-auto py-3 text-xs">{`py -3.13 -m venv .venv
.\\.venv\\Scripts\\python.exe workflow.py --requirements | Set-Content -Encoding ascii requirements.txt
.\\.venv\\Scripts\\python.exe -m pip install -r requirements.txt
.\\.venv\\Scripts\\python.exe workflow.py`}</pre>
        <p className="pt-3 text-xs font-medium">macOS / Linux</p>
        <pre className="overflow-x-auto py-3 text-xs">{`python3.13 -m venv .venv
.venv/bin/python workflow.py --requirements > requirements.txt
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python workflow.py`}</pre>
      </details>
      <pre tabIndex={0} aria-label="Generated Python" className="overflow-x-auto rounded-panel border border-line bg-surface p-4 text-xs/6"><code>{python}</code></pre>
    </div>
  );
}
