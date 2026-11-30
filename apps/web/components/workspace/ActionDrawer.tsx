"use client";

import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { MonoIcon, type MonoIconName } from "../mono-icon";
import type { WorkspaceAudience } from "./types";

export type WorkspaceAction = {
  id: string;
  label: string;
  description: string;
  icon: MonoIconName;
  content: ReactNode;
  staffOnly?: boolean;
};

export function ActionDrawer({ audience, actions }: { audience: WorkspaceAudience; actions: WorkspaceAction[] }) {
  const [search, setSearch] = useState("");
  const [enabled, setEnabled] = useState<Set<string>>(() => new Set());
  const list = useRef<HTMLDivElement>(null);
  const scroll = useRef<number | null>(null);
  const query = search.trim().toLocaleLowerCase("vi");
  const visible = actions.filter((action) =>
    (audience === "staff" || !action.staffOnly) && `${action.label} ${action.description}`.toLocaleLowerCase("vi").includes(query),
  );

  useLayoutEffect(() => {
    if (list.current && scroll.current !== null) list.current.scrollTop = scroll.current;
    scroll.current = null;
  }, [enabled]);

  function toggle(id: string) {
    scroll.current = list.current?.scrollTop ?? null;
    setEnabled((previous) => {
      const next = new Set(previous);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  return (
    <aside className="ws-drawer" aria-labelledby="workspace-action-title">
      <div className="ws-drawer-heading">
        <h2 id="workspace-action-title"><MonoIcon name="filter" /> Tiện ích</h2>
        <label className="ws-search"><MonoIcon name="search" />
          <input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Tìm tiện ích…" aria-label="Tìm tiện ích" />
        </label>
      </div>
      <div className="ws-drawer-list" ref={list}>
        {visible.length === 0 && <p className="ws-drawer-empty">Không có tiện ích phù hợp.</p>}
        {visible.map((action) => {
          const active = enabled.has(action.id);
          return (
            <section key={action.id} className="ws-module" data-enabled={active}>
              <div className="ws-module-head">
                <span className="ws-module-icon"><MonoIcon name={action.icon} /></span>
                <div><strong>{action.label}</strong><p>{action.description}</p></div>
                <button className="ws-switch" type="button" role="switch" aria-label={action.label} aria-checked={active}
                  aria-controls={`workspace-action-${action.id}`} onClick={() => toggle(action.id)}><span /></button>
              </div>
              <div className="ws-module-form" id={`workspace-action-${action.id}`} hidden={!active}>{active && action.content}</div>
            </section>
          );
        })}
      </div>
    </aside>
  );
}
