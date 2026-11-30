"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
export function CodePanel({ source, runId }: { source?: string; runId: string | null }) {
  const [feedback, setFeedback] = useState<{ source: string; message: string }>();

  if (!source) {
    return (
      <p className="text-sm text-muted">
        {runId
          ? "Python is not available for this run yet. Runs from older runtimes do not contain a source snapshot."
          : "Run a workflow to see the exact Python and configuration used by the runtime."}
      </p>
    );
  }
  const python = source;

  async function copyPython() {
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
        <Button className="min-h-11" onClick={() => void copyPython()}>Copy Python</Button>
      </div>
      <p className="text-sm text-muted">
        This snapshot uses the run’s workflow and Python modules. Edits to the canvas
        appear here after a new run. The local launcher asks for input and approvals in the terminal.
      </p>
      <p role="status" className="text-sm text-muted">{feedback?.source === source ? feedback.message : ""}</p>
      <details className="rounded-panel border border-line px-3">
        <summary className="cursor-pointer py-3 text-sm font-medium">Run locally</summary>
        <p className="text-sm text-muted">
          Use Python 3.13, activate a virtual environment, and follow the install
          command at the top of the copied script. Set your own NVIDIA_API_KEY for model calls.
        </p>
        <pre className="overflow-x-auto py-3 text-xs">{`python -m venv .venv\npython workflow.py`}</pre>
        <p className="pb-3 text-sm text-muted">Save the copied code as workflow.py before running the final command.</p>
      </details>
      <pre tabIndex={0} aria-label="Generated Python" className="overflow-x-auto rounded-panel border border-line bg-surface p-4 text-xs/6"><code>{source}</code></pre>
    </div>
  );
}
