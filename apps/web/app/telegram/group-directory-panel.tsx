"use client";

import { useCallback, useEffect, useState } from "react";
import { fetchJson, patchJson, postJson } from "../../lib/api";

type Mode = "dedicated" | "shared" | "internal" | "team" | "unconfigured";
type Row = {
  group_chat_id: string;
  title: string;
  mode: Mode;
  customers: Array<{ id: number; name: string }>;
  auto_remind_enabled: boolean;
  is_active: boolean | null;
  known_members: number;
  unsynced_count: number;
  added_by: string | null;
  added_by_outsider: boolean | null;
};
type Directory = { groups: Row[]; bindable_customers: Array<{ id: number; name: string }> };
type ActionResult = { message?: string; note?: string | null; card_synced?: boolean | null };

const MODE_LABEL: Record<Mode, string> = {
  dedicated: "Khách riêng",
  shared: "Nhóm chung",
  internal: "Nội bộ / bỏ qua",
  team: "Team",
  unconfigured: "Chưa cấu hình",
};

const errorText = (error: unknown) => (error instanceof Error ? error.message : "Không thực hiện được.");

export default function GroupDirectoryPanel({ locked, onChanged }: { locked: boolean; onChanged: () => void }) {
  const [data, setData] = useState<Directory | null>(null);
  const [picked, setPicked] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  const load = useCallback(
    () => fetchJson<Directory>("/telegram/groups").then(setData)
      .catch((error: unknown) => setFeedback({ ok: false, text: errorText(error) })),
    [],
  );

  useEffect(() => { void load(); }, [load]);

  const run = async (action: () => Promise<ActionResult>, done: string) => {
    setBusy(true);
    setFeedback(null);
    try {
      const result = await action();
      const warning = result.card_synced === false ? " Chưa cập nhật được thẻ trên Telegram." : "";
      setFeedback({ ok: true, text: `${result.message || result.note || done}${warning}` });
      onChanged();
    } catch (error) {
      setFeedback({ ok: false, text: errorText(error) });
    } finally {
      await load();
      setBusy(false);
    }
  };

  const path = (row: Row, action: string) => `/telegram/groups/${row.group_chat_id}/${action}`;
  const configure = (row: Row, mode: "dedicated" | "shared" | "internal", customerId?: number) =>
    run(() => postJson<ActionResult>(path(row, "configure"), { mode, customer_id: customerId ?? null }), "Đã cấu hình nhóm.");
  const disabled = busy || locked;

  return (
    <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-4 text-slate-900">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-bold">Tất cả nhóm bot đã ghi nhận</h2>
          <p className="text-xs text-slate-500">
            Khách riêng nhận thông báo tài khoản của khách. Nhóm chung chỉ quét và nhắc đồng bộ (bật nhắc ngay khi chọn).
            Chỉ đếm được thành viên bot đã thấy.
          </p>
        </div>
        <button type="button" className="btn" disabled={busy} onClick={() => void load()}>Tải lại</button>
      </div>

      {locked && <p className="text-xs text-amber-700">Danh sách theo dõi bên dưới đang có thay đổi chưa lưu. Lưu trước khi thao tác ở đây.</p>}
      {feedback && <p role={feedback.ok ? "status" : "alert"} className={`text-xs ${feedback.ok ? "text-emerald-700" : "text-red-700"}`}>{feedback.text}</p>}
      {data && data.groups.length === 0 && <p className="text-xs text-slate-500">Bot chưa ghi nhận nhóm nào.</p>}
      {data && data.groups.length > 0 && (
        <div className="table-scroll">
          <table>
            <thead><tr><th>Nhóm</th><th>Chế độ</th><th>Chưa đồng bộ</th><th>Tự động nhắc</th><th>Thao tác</th></tr></thead>
            <tbody>
              {data.groups.map((row) => {
                const name = row.title || row.group_chat_id;
                const canRemind = row.mode !== "unconfigured" && row.mode !== "internal";
                return (
                  <tr key={row.group_chat_id}>
                    <td>
                      <div>{name}</div>
                      <div className="mono text-xs text-slate-500">{row.group_chat_id}</div>
                      {row.is_active === false && <div className="text-xs text-red-700">Bot đã rời nhóm</div>}
                      {row.added_by_outsider && (
                        <div className="text-xs text-amber-700">⚠️ Người thêm bot không phải Admin/nhân viên: {row.added_by}</div>
                      )}
                    </td>
                    <td>
                      <div>{MODE_LABEL[row.mode]}</div>
                      {row.customers.map((c) => <div key={c.id} className="text-xs text-slate-500">{c.name}</div>)}
                    </td>
                    <td className="tabular-nums">{row.unsynced_count} / {row.known_members}</td>
                    <td>
                      <input type="checkbox" aria-label={`Tự động nhắc ${name}`} checked={row.auto_remind_enabled}
                        disabled={disabled || (!row.auto_remind_enabled && !canRemind)}
                        onChange={(event) => {
                          const enabled = event.target.checked;
                          void run(() => patchJson<ActionResult>(path(row, "auto-remind"), { enabled }),
                            enabled ? "Đã bật tự động nhắc." : "Đã tắt tự động nhắc.");
                        }} />
                    </td>
                    <td>
                      <div className="flex flex-wrap items-center gap-2">
                        {row.mode === "unconfigured" && row.is_active && (
                          <>
                            <select aria-label={`Khách cho ${name}`} value={picked[row.group_chat_id] ?? ""} disabled={disabled}
                              onChange={(event) => setPicked((current) => ({ ...current, [row.group_chat_id]: event.target.value }))}>
                              <option value="">Chọn khách…</option>
                              {data.bindable_customers.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                            </select>
                            <button type="button" className="btn primary" disabled={disabled || !picked[row.group_chat_id]}
                              onClick={() => {
                                const id = Number(picked[row.group_chat_id]);
                                const customer = data.bindable_customers.find((c) => c.id === id);
                                if (customer && window.confirm(`Gắn nhóm "${name}" cho khách "${customer.name}"? Nhóm này sẽ nhận thông báo tài khoản của khách.`)) {
                                  void configure(row, "dedicated", id);
                                }
                              }}>
                              Gắn khách
                            </button>
                            <button type="button" className="btn" disabled={disabled}
                              onClick={() => { if (window.confirm(`Chuyển "${name}" thành Nhóm chung và bật tự động nhắc?`)) void configure(row, "shared"); }}>
                              Nhóm chung
                            </button>
                            <button type="button" className="btn" disabled={disabled} onClick={() => void configure(row, "internal")}>
                              Nội bộ
                            </button>
                          </>
                        )}
                        {row.mode !== "unconfigured" && (
                          <button type="button" className="btn danger" disabled={disabled}
                            onClick={() => {
                              if (window.confirm(`Đặt lại "${name}"? Gỡ liên kết khách, ngừng theo dõi và ngừng nhắc.`)) {
                                void run(() => postJson<ActionResult>(path(row, "reset")), "Đã đặt lại nhóm.");
                              }
                            }}>
                            Đặt lại
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
