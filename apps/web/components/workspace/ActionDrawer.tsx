"use client";

import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { MonoIcon, type MonoIconName } from "../mono-icon";
import type { WorkspaceAudience } from "./types";

export type WorkspaceAction = {
  id: string;
  label: string;
  description: string;
  icon: MonoIconName;
  tone?: string;
  content?: ReactNode;
  staffOnly?: boolean;
};

const adsCatalogue = [
  ["scan", "Quét tài sản", "sync", "blue"],
  ["reload", "Làm mới", "refresh", "sky"],
  ["fee", "Phí dịch vụ", "settings", "violet"],
  ["share", "Chia sẻ BM/TKQC", "business", "emerald"],
  ["export", "Xuất CSV", "export", "cyan"],
  ["prepaid", "Kích hoạt trả trước", "account", "amber"],
  ["add-card", "Add thẻ", "account", "blue"],
  ["add-user", "Thêm người", "customer", "emerald"],
  ["check-die", "Check die tự động hoá", "analytics", "amber"],
  ["check-selfie", "Check TK Die Selfie", "shield", "orange"],
  ["delete-campaign", "Xóa Camp/Nháp", "trash", "rose"],
  ["invoice", "Tải hóa đơn", "export", "purple"],
  ["grant", "Cấp quyền vào TKQC", "key", "indigo"],
  ["toggle-account", "Đóng mở tài khoản", "shield", "emerald"],
  ["delete-admin", "Xóa admin", "customer", "rose"],
  ["delete-partner", "Xóa đối tác", "business", "pink"],
  ["delete-card", "Xóa thẻ", "account", "rose"],
  ["spend-cap", "Đặt Spend Cap", "filter", "indigo"],
  ["rename", "Đổi tên TKQC", "edit", "cyan"],
  ["leave", "Thoát tài khoản", "close", "rose"],
  ["create-campaign", "Lên Camp", "campaign", "violet"],
  ["verify-location", "Check xác minh vị trí", "via", "amber"],
  ["share-pixel", "Share Pixel vào TKQC", "analytics", "sky"],
  ["check-tax", "Kiểm tra thuế & Quốc gia", "via", "teal"],
] as const;

export function adsDrawerActions(actions: WorkspaceAction[]): WorkspaceAction[] {
  const connected = new Map(actions.map((action) => [action.id, action]));
  return adsCatalogue.map(([id, label, icon, tone]) => {
    const action = connected.get(id);
    return { id, label, icon, tone, description: action?.description ?? "Chưa kết nối trong Workspace.",
      content: action?.content, staffOnly: action?.staffOnly ?? true };
  });
}

export function ActionDrawer({ audience, actions }: { audience: WorkspaceAudience; actions: WorkspaceAction[] }) {
  const [search, setSearch] = useState("");
  const [enabled, setEnabled] = useState<Set<string>>(() => new Set());
  const list = useRef<HTMLDivElement>(null);
  const scroll = useRef<number | null>(null);
  const query = search.trim().toLocaleLowerCase("vi");
  const available = actions.filter((action) => audience === "staff" || !action.staffOnly);
  const visible = available.filter((action) => `${action.label} ${action.description}`.toLocaleLowerCase("vi").includes(query));
  const count = available.filter((action) => enabled.has(action.id)).length;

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
        <h2 id="workspace-action-title">Tiện ích đã bật <span>{count}/{available.length}</span></h2>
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
                <span className="ws-module-icon" data-tone={action.tone || "blue"}><MonoIcon name={action.icon} /></span>
                <strong title={action.description}>{action.label}</strong>
                <button className="ws-switch" type="button" role="switch" aria-label={action.label} aria-checked={active}
                  aria-controls={`workspace-action-${action.id}`} onClick={() => toggle(action.id)}><span /></button>
              </div>
              <div className="ws-module-form" id={`workspace-action-${action.id}`} hidden={!active}>
                {active && (action.content ?? <fieldset disabled className="ws-module-unavailable"><legend>Cấu hình tiện ích</legend>
                  <p>{action.description}</p><button type="button" className="ws-button">Thực hiện</button>
                </fieldset>)}
              </div>
            </section>
          );
        })}
      </div>
    </aside>
  );
}
