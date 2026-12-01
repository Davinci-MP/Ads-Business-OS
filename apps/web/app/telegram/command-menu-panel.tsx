"use client";

import { useCallback, useEffect, useState } from "react";
import { fetchJson, postJson } from "../../lib/api";

type ScopeKey = "private_customer" | "group" | "staff" | "admin";

type CommandItem = {
  command: string;
  description: string;
  enabled: boolean;
};

type MenusMap = Record<ScopeKey, CommandItem[]>;

const SCOPE_TABS: Array<{ key: ScopeKey; label: string; hint: string }> = [
  { key: "private_customer", label: "Chat riêng Khách hàng", hint: "Mặc định: /start, /myid, /balance, /accounts, /stopads" },
  { key: "group", label: "Nhóm chat", hint: "Mặc định trống (bỏ /myid trong nhóm theo quy tắc)" },
  { key: "staff", label: "Nhân viên", hint: "Mặc định: /menu, /myid" },
  { key: "admin", label: "Admin", hint: "Mặc định: /menu, /start, /myid, /balance, /accounts, /stopads" },
];

export default function CommandMenuPanel() {
  const [menus, setMenus] = useState<MenusMap | null>(null);
  const [activeScope, setActiveScope] = useState<ScopeKey>("private_customer");
  const [newCmd, setNewCmd] = useState("");
  const [newDesc, setNewDesc] = useState("");
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [verifiedScopes, setVerifiedScopes] = useState<Record<string, Array<{ command: string; description: string }>> | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchJson<{ menus: MenusMap }>("/telegram/command-menus-config");
      setMenus(res.menus);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không tải được cấu hình Menu Lệnh.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const currentItems = menus?.[activeScope] || [];

  const updateItem = (idx: number, patch: Partial<CommandItem>) => {
    setMenus((prev) => {
      if (!prev) return prev;
      const list = [...(prev[activeScope] || [])];
      list[idx] = { ...list[idx], ...patch };
      return { ...prev, [activeScope]: list };
    });
  };

  const removeItem = (idx: number) => {
    setMenus((prev) => {
      if (!prev) return prev;
      const list = (prev[activeScope] || []).filter((_, i) => i !== idx);
      return { ...prev, [activeScope]: list };
    });
  };

  const addCustomCommand = () => {
    const cleanCmd = newCmd.trim().replace(/^\/+/, "").toLowerCase().replace(/[^a-z0-9_]/g, "");
    if (!cleanCmd) return;
    const cleanDesc = newDesc.trim() || `Lệnh /${cleanCmd}`;
    setMenus((prev) => {
      if (!prev) return prev;
      const list = prev[activeScope] || [];
      if (list.some((x) => x.command === cleanCmd)) return prev;
      return {
        ...prev,
        [activeScope]: [...list, { command: cleanCmd, description: cleanDesc, enabled: true }],
      };
    });
    setNewCmd("");
    setNewDesc("");
  };

  const handleSaveAndSync = async () => {
    if (!menus) return;
    setSyncing(true);
    setError(null);
    setNotice(null);
    try {
      const res = await postJson<{
        message: string;
        synced_commands?: Record<string, Array<{ command: string; description: string }>>;
      }>("/telegram/commands/sync", { menus });
      setNotice(res.message);
      if (res.synced_commands) {
        setVerifiedScopes(res.synced_commands);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không đồng bộ được Menu Lệnh lên Telegram.");
    } finally {
      setSyncing(false);
    }
  };

  return (
    <section className="min-w-0 rounded-xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-700 dark:bg-slate-900">
      <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 className="m-0 text-base font-bold">Cài đặt Menu Lệnh Telegram (4 scope)</h2>
          <p className="mt-0.5 text-xs text-slate-500">
            Bật/tắt, sửa mô tả tiếng Việt hoặc thêm lệnh theo từng đối tượng, sau đó xóa cache cũ và đồng bộ thẳng lên Telegram Bot.
          </p>
        </div>
        <button type="button" className="btn primary" disabled={syncing || !menus} onClick={() => void handleSaveAndSync()}>
          {syncing ? "Đang đồng bộ…" : "Lưu & Đồng bộ Menu lên Telegram"}
        </button>
      </div>

      {error && (
        <div className="mb-3 rounded-lg border border-rose-300 bg-rose-50 px-3 py-2 text-xs text-rose-700">
          {error}
        </div>
      )}
      {notice && (
        <div className="mb-3 rounded-lg border border-emerald-300 bg-emerald-50 px-3 py-2 text-xs font-semibold text-emerald-800">
          {notice}
        </div>
      )}

      <div className="mb-3 flex flex-wrap gap-2">
        {SCOPE_TABS.map((tab) => (
          <button
            key={tab.key}
            type="button"
            className={`btn ${activeScope === tab.key ? "primary" : ""}`}
            onClick={() => setActiveScope(tab.key)}
          >
            {tab.label} ({menus?.[tab.key]?.filter((x) => x.enabled).length ?? 0})
          </button>
        ))}
      </div>

      <p className="mb-3 text-xs text-slate-500">
        {SCOPE_TABS.find((t) => t.key === activeScope)?.hint}
      </p>

      {loading && !menus ? (
        <p className="text-xs text-slate-500">Đang tải menu lệnh…</p>
      ) : (
        <div className="space-y-2">
          {currentItems.length === 0 ? (
            <div className="rounded-lg border border-dashed border-slate-300 p-3 text-center text-xs text-slate-500">
              Scope này đang để trống (không hiển thị lệnh nào).
            </div>
          ) : (
            currentItems.map((item, idx) => (
              <div
                key={item.command}
                className="flex flex-wrap items-center gap-2 rounded-lg border border-slate-200 p-2 text-xs dark:border-slate-700"
              >
                <label className="flex items-center gap-1.5 font-mono font-bold">
                  <input
                    type="checkbox"
                    checked={item.enabled}
                    onChange={(e) => updateItem(idx, { enabled: e.target.checked })}
                  />
                  <span>/{item.command}</span>
                </label>
                <input
                  type="text"
                  value={item.description}
                  onChange={(e) => updateItem(idx, { description: e.target.value })}
                  className="min-w-0 flex-1 rounded border border-slate-200 px-2 py-1 text-xs dark:border-slate-700 dark:bg-slate-800"
                  placeholder="Mô tả hiển thị trên Telegram"
                />
                <button
                  type="button"
                  className="btn danger"
                  style={{ padding: "3px 8px", fontSize: 11 }}
                  onClick={() => removeItem(idx)}
                >
                  Xóa
                </button>
              </div>
            ))
          )}

          <div className="flex flex-wrap items-center gap-2 pt-2">
            <input
              type="text"
              value={newCmd}
              onChange={(e) => setNewCmd(e.target.value)}
              placeholder="Lệnh mới (vd: support)"
              className="w-40 rounded border border-slate-200 px-2 py-1.5 text-xs font-mono dark:border-slate-700 dark:bg-slate-800"
            />
            <input
              type="text"
              value={newDesc}
              onChange={(e) => setNewDesc(e.target.value)}
              placeholder="Mô tả tiếng Việt hiển thị trên Telegram"
              className="min-w-0 flex-1 rounded border border-slate-200 px-2 py-1.5 text-xs dark:border-slate-700 dark:bg-slate-800"
            />
            <button type="button" className="btn" onClick={addCustomCommand}>
              + Thêm lệnh
            </button>
          </div>
        </div>
      )}

      {verifiedScopes && (
        <div className="mt-3 rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs dark:border-slate-700 dark:bg-slate-800/60">
          <div className="mb-1 font-semibold">Xác nhận getMyCommands thực tế từ Telegram:</div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            {Object.entries(verifiedScopes).map(([sc, cmds]) => (
              <div key={sc} className="rounded border border-slate-200 bg-white p-2 dark:border-slate-700 dark:bg-slate-900">
                <strong className="uppercase text-[11px]">{sc}:</strong>{" "}
                {cmds.length === 0
                  ? "(Trống)"
                  : cmds.map((c) => `/${c.command}`).join(", ")}
              </div>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
