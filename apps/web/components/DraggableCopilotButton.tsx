"use client";

import { useEffect, useRef, useState } from "react";

const POS_STORAGE_KEY = "adsos.copilot_fab_pos";
const BUTTON_SIZE = 48;
const EDGE_MARGIN = 16;

function clampPos(x: number, y: number): { x: number; y: number } {
  if (typeof window === "undefined") return { x, y };
  const maxX = Math.max(EDGE_MARGIN, window.innerWidth - BUTTON_SIZE - EDGE_MARGIN);
  const maxY = Math.max(EDGE_MARGIN, window.innerHeight - BUTTON_SIZE - EDGE_MARGIN);
  return {
    x: Math.min(Math.max(EDGE_MARGIN, x), maxX),
    y: Math.min(Math.max(EDGE_MARGIN, y), maxY),
  };
}

export function DraggableCopilotButton({ onOpen }: { onOpen: () => void }) {
  const [pos, setPos] = useState<{ x: number; y: number } | null>(null);
  const dragRef = useRef<{
    pointerId: number;
    startX: number;
    startY: number;
    origX: number;
    origY: number;
    moved: boolean;
  } | null>(null);

  useEffect(() => {
    if (typeof window === "undefined") return;
    let initial = {
      x: window.innerWidth - BUTTON_SIZE - 24,
      y: window.innerHeight - BUTTON_SIZE - 24,
    };
    try {
      const raw = window.localStorage.getItem(POS_STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw) as { x?: number; y?: number };
        if (typeof parsed.x === "number" && typeof parsed.y === "number") {
          initial = clampPos(parsed.x, parsed.y);
        }
      }
    } catch {
      // ignore storage errors
    }
    setPos(clampPos(initial.x, initial.y));

    const handleResize = () => {
      setPos((prev) => (prev ? clampPos(prev.x, prev.y) : prev));
    };
    window.addEventListener("resize", handleResize);
    return () => window.removeEventListener("resize", handleResize);
  }, []);

  if (!pos) return null;

  return (
    <button
      type="button"
      aria-label="Mở trợ lý AI Copilot (kéo để di chuyển)"
      title="AI Copilot (kéo để di chuyển)"
      onPointerDown={(e) => {
        e.currentTarget.setPointerCapture(e.pointerId);
        dragRef.current = {
          pointerId: e.pointerId,
          startX: e.clientX,
          startY: e.clientY,
          origX: pos.x,
          origY: pos.y,
          moved: false,
        };
      }}
      onPointerMove={(e) => {
        const st = dragRef.current;
        if (!st || st.pointerId !== e.pointerId) return;
        const dx = e.clientX - st.startX;
        const dy = e.clientY - st.startY;
        if (!st.moved && Math.hypot(dx, dy) > 5) {
          st.moved = true;
        }
        if (st.moved) {
          setPos(clampPos(st.origX + dx, st.origY + dy));
        }
      }}
      onPointerUp={(e) => {
        const st = dragRef.current;
        if (!st || st.pointerId !== e.pointerId) return;
        dragRef.current = null;
        if (st.moved) {
          try {
            window.localStorage.setItem(POS_STORAGE_KEY, JSON.stringify(pos));
          } catch {
            // ignore storage errors
          }
        } else {
          onOpen();
        }
      }}
      onPointerCancel={() => {
        dragRef.current = null;
      }}
      style={{
        position: "fixed",
        left: `${pos.x}px`,
        top: `${pos.y}px`,
        zIndex: 9000,
        touchAction: "none",
      }}
      className="flex h-12 w-12 cursor-grab items-center justify-center rounded-full bg-gradient-to-br from-indigo-600 to-violet-600 text-white shadow-lg ring-2 ring-white/20 transition-shadow hover:shadow-xl active:cursor-grabbing"
    >
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
        <path d="m12 3-1.912 5.813a2 2 0 0 1-1.275 1.275L3 12l5.813 1.912a2 2 0 0 1 1.275 1.275L12 21l1.912-5.813a2 2 0 0 1 1.275-1.275L21 12l-5.813-1.912a2 2 0 0 1-1.275-1.275L12 3Z" />
      </svg>
    </button>
  );
}
