"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { exportPythonWorkflow, PYTHON_EXPORT_INSTALL } from "@/lib/builder/python-export";
import type { WorkflowSpec } from "@/lib/builder/schema";

export function CodePanel({ graph }: { graph: WorkflowSpec }) {
  const result = exportPythonWorkflow(graph);
  const [feedback, setFeedback] = useState<{ source: string; message: string }>();

  if ("error" in result) {
    return <p className="text-sm text-muted">{result.error}</p>;
  }
  const { source } = result;

  async function copyPython() {
    try {
      await navigator.clipboard.writeText(source);
      setFeedback({ source, message: "Python copied." });
    } catch {
      setFeedback({ source, message: "Clipboard access failed. Select and copy the code manually." });
    }
  }

  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-lg font-semibold">Python export preview</h2>
        <Button className="min-h-11" onClick={() => void copyPython()}>Copy Python</Button>
      </div>
      <p role="status" className="text-sm text-muted">{feedback?.source === source ? feedback.message : ""}</p>
      <details className="rounded-panel border border-line px-3">
        <summary className="cursor-pointer py-3 text-sm font-medium">Run locally</summary>
        <p className="text-sm text-muted">
          Use Python 3.13 and activate a virtual environment. For LLM calls, set
          your own NVIDIA_API_KEY and NVIDIA_MODEL environment variables.
        </p>
        <pre className="overflow-x-auto py-3 text-xs">{`python -m venv .venv\n${PYTHON_EXPORT_INSTALL}\npython workflow.py`}</pre>
        <p className="pb-3 text-sm text-muted">Save the copied code as workflow.py before running the final command.</p>
      </details>
      <pre tabIndex={0} aria-label="Generated Python" className="overflow-x-auto rounded-panel border border-line bg-surface p-4 text-xs/6"><code>{source}</code></pre>
    </div>
  );
}
