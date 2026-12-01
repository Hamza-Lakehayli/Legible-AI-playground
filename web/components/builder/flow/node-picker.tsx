"use client";

import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import {
  NODE_DESCRIPTIONS,
  NODE_LABELS,
  type NodeKind,
} from "@/lib/builder/schema";
import { KIND_META } from "./nodes";

const INSERTABLE: NodeKind[] = ["agent", "llm", "tool", "decision", "end"];
const LAST_ITEM = INSERTABLE.length - 1;

/** The palette and the edge `+` menu are the same component. */
export function NodePicker({
  x,
  y,
  onPick,
  onClose,
}: {
  x: number;
  y: number;
  onPick: (kind: NodeKind) => void;
  onClose: (restoreFocus: boolean) => void;
}) {
  const menu = useRef<HTMLDivElement>(null);
  const items = useRef<(HTMLButtonElement | null)[]>([]);
  const [activeItem, setActiveItem] = useState(0);

  useEffect(() => {
    items.current[0]?.focus();
  }, []);

  useEffect(() => {
    const onPointerDown = (event: PointerEvent) => {
      if (!menu.current?.contains(event.target as Node)) onClose(false);
    };
    document.addEventListener("pointerdown", onPointerDown, true);
    return () => document.removeEventListener("pointerdown", onPointerDown, true);
  }, [onClose]);

  function handleKey(event: KeyboardEvent<HTMLDivElement>) {
    let next: number;
    switch (event.key) {
      case "ArrowDown": next = activeItem === LAST_ITEM ? 0 : activeItem + 1; break;
      case "ArrowUp": next = activeItem === 0 ? LAST_ITEM : activeItem - 1; break;
      case "Home": next = 0; break;
      case "End": next = LAST_ITEM; break;
      case "Escape":
        event.preventDefault();
        event.stopPropagation();
        onClose(true);
        return;
      case "Tab":
        // Let the browser tab from the restored trigger in either direction.
        event.stopPropagation();
        onClose(true);
        return;
      default:
        return;
    }
    event.preventDefault();
    event.stopPropagation();
    items.current[next]?.focus();
  }

  const width = 264;
  const height = 316;
  const left = Math.max(
    8,
    Math.min(x, (typeof window === "undefined" ? 1200 : window.innerWidth) - width - 8),
  );
  const top = Math.max(
    8,
    Math.min(y, (typeof window === "undefined" ? 800 : window.innerHeight) - height - 8),
  );

  return (
    <div className="pointer-events-none fixed inset-0 z-50">
      <div
        ref={menu}
        role="menu"
        aria-label="Choose a node"
        className="pointer-events-auto absolute w-64 rounded-panel border border-line bg-surface p-1"
        style={{ left, top }}
        onKeyDown={handleKey}
      >
        <p className="px-2 py-1.5 font-mono text-[10px] text-muted uppercase">
          Insert node
        </p>
        {INSERTABLE.map((kind, index) => {
          const Icon = KIND_META[kind].icon;
          return (
            <button
              key={kind}
              ref={(item) => { items.current[index] = item; }}
              type="button"
              role="menuitem"
              tabIndex={activeItem === index ? 0 : -1}
              onFocus={() => setActiveItem(index)}
              onClick={() => onPick(kind)}
              className="flex w-full items-start gap-2 rounded-[4px] px-2 py-1.5 text-left transition-colors hover:bg-surface-muted focus-visible:outline-2 focus-visible:outline-accent"
            >
              <Icon className="mt-0.5 size-3.5 shrink-0 text-accent-ink" aria-hidden />
              <span>
                <span className="block text-[13px] font-medium text-ink">
                  {NODE_LABELS[kind]}
                </span>
                <span className="block text-[11px]/4 text-muted">
                  {NODE_DESCRIPTIONS[kind]}
                </span>
              </span>
            </button>
          );
        })}
      </div>
    </div>
  );
}
