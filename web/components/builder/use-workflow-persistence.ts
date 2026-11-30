"use client";

import { useCallback, useLayoutEffect, useRef, useState } from "react";
import type { WorkflowSpec } from "@/lib/builder/schema";
import { loadSavedGraphs, saveGraphDraft, saveGraphs } from "@/lib/builder/store";
import { persistWorkflowTransition } from "@/lib/builder/workflow-actions";

export function useWorkflowPersistence(graph: WorkflowSpec, hydrated: boolean) {
  const latest = useRef<WorkflowSpec | null>(null);
  const persisted = useRef<WorkflowSpec | null>(null);
  const pending = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);
  const [savedGraph, setSavedGraph] = useState<WorkflowSpec | null>(null);

  const writeDraft = useCallback((next: WorkflowSpec, report: boolean) => {
    clearTimeout(pending.current);
    const written = saveGraphDraft(next);
    if (written) persisted.current = next;
    if (report) setError(written ? null : "This workflow draft could not be saved in this browser. Check browser storage and try again.");
    return written;
  }, []);

  const flushDraft = useCallback((report = true) => {
    const next = latest.current;
    if (next && next !== persisted.current) writeDraft(next, report);
  }, [writeDraft]);

  // Refresh the pending draft at commit time, before another browser event can
  // cause a reload or navigation.
  useLayoutEffect(() => {
    if (!hydrated) return;
    latest.current = graph;
    clearTimeout(pending.current);
    if (graph !== persisted.current) pending.current = setTimeout(flushDraft, 500);
  }, [flushDraft, graph, hydrated]);

  useLayoutEffect(() => {
    const onPageHide = () => flushDraft(false);
    window.addEventListener("pagehide", onPageHide);
    return () => {
      window.removeEventListener("pagehide", onPageHide);
      clearTimeout(pending.current);
      flushDraft(false);
    };
  }, [flushDraft]);

  function transition(next: WorkflowSpec, entries = loadSavedGraphs()) {
    const result = persistWorkflowTransition(graph, next, entries, saveGraphs, saveGraphDraft);
    if (result.ok) {
      clearTimeout(pending.current);
      latest.current = persisted.current = next;
      if (next !== graph) setSavedGraph(null);
      setError(null);
    }
    return result;
  }

  function save() {
    setSavedGraph(null);
    if (!writeDraft(graph, true)) return false;
    const entries = loadSavedGraphs().filter((item) => item.id !== graph.id);
    if (!saveGraphs([...entries, { ...graph, updatedAt: new Date().toISOString() }])) {
      setError("This workflow could not be saved in this browser. Check browser storage and try again.");
      return false;
    }
    setSavedGraph(graph);
    return true;
  }

  return { saved: savedGraph === graph, error, flushDraft, transition, save };
}
