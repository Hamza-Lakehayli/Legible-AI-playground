"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { createRunClient, LAST_WORKFLOW_SOURCE_RUN } from "@/lib/run-client";

export function CodePanel({ source, runId, starting }: {
  source?: string;
  runId: string | null;
  starting: boolean;
}) {
  const [client] = useState(() => createRunClient());
  const [savedRunId] = useState(() =>
    typeof window === "undefined" ? null : sessionStorage.getItem(LAST_WORKFLOW_SOURCE_RUN),
  );
  const id = runId ?? (starting ? null : savedRunId);
  const [loaded, setLoaded] = useState<{ id: string; source?: string; error?: string }>();
  const [attempt, setAttempt] = useState(0);
  const [feedback, setFeedback] = useState<{ source: string; message: string }>();
  const snapshot = loaded?.id === id ? loaded : undefined;
  const python = source ?? snapshot?.source;

  useEffect(() => {
    // Active runs receive their source in the stream. Only restore a saved
    // run when there is no current run or new start in flight.
    if (!id || runId || starting || source) return;
    const controller = new AbortController();
    void client.readWorkflowSource(id, controller.signal).then(
      (source) => {
        if (!controller.signal.aborted) setLoaded({ id, source });
      },
      (error: unknown) => {
        if (controller.signal.aborted) return;
        const message = error instanceof TypeError
          ? "The runtime is unreachable. Try again."
          : error instanceof Error ? error.message : "Could not load the source.";
        setLoaded({ id, error: message });
      },
    );
    return () => controller.abort();
  }, [attempt, client, id, runId, source, starting]);

  if (!python) {
    return (
      <div className="space-y-2 text-sm text-muted">
        <p role="status">
          {snapshot?.error ?? (runId
            ? "Waiting for this run’s source. Older runs may not contain a snapshot."
            : starting || id ? "Loading workflow source…"
              : "Run a workflow to see the exact Python and configuration used by the runtime.")}
        </p>
        {snapshot?.error && (
          <Button variant="secondary" onClick={() => {
            setLoaded(undefined);
            setAttempt((value) => value + 1);
          }}>Retry</Button>
        )}
      </div>
    );
  }

  async function copyPython(python: string) {
    try {
      await navigator.clipboard.writeText(python);
      setFeedback({ source: python, message: "Python copied." });
    } catch {
      setFeedback({ source: python, message: "Clipboard access failed. Select and copy the code manually." });
    }
  }

  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-lg font-semibold">Python from this run</h2>
        <Button className="min-h-11" onClick={() => void copyPython(python)}>Copy Python</Button>
      </div>
      <p className="text-sm text-muted">
        This snapshot uses the run’s workflow and Python modules. Edits to the canvas
        appear here after a new run. Local input, provider configuration, and model responses can differ.
      </p>
      <p role="status" className="text-sm text-muted">{feedback?.source === python ? feedback.message : ""}</p>
      <details className="rounded-panel border border-line px-3">
        <summary className="cursor-pointer py-3 text-sm font-medium">Run locally</summary>
        <p className="text-sm text-muted">
          Save the copied code as <code>workflow.py</code> and use Python 3.13.
          Set your own <code>NVIDIA_API_KEY</code> for model calls. Set
          <code> NVIDIA_BASE_URL</code> only if you use a different compatible endpoint.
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
