"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { fetchJson, patchJson, postJson } from "../../lib/api";
import { isAdminUser, readStoredAuthUser } from "../../lib/rbac";

type Mode = "dedicated" | "shared" | "internal" | "team" | "unconfigured";
type Group = {
  group_chat_id: string; title: string; mode: Mode; customers: Array<{ id: number; name: string }>;
  auto_remind_enabled: boolean; is_active: boolean | null; known_members: number; unsynced_count: number;
  added_by: string | null; added_by_outsider: boolean | null;
};
type Customer = { id: number; name: string; telegram_chat_id: string | null; is_active?: boolean };
type Member = {
  tg_user_id: string; tg_username: string | null; full_name: string;
  source_group_title: string | null; status: "pending_approval" | "queued";
  remind_count: number; last_reminded_at: string | null;
  suggested_customer_id: number | null; suggested_customer_name: string | null;
};
type Directory = { groups: Group[]; bindable_customers: Array<{ id: number; name: string }> };
type Result = { message?: string; note?: string | null; card_synced?: boolean | null };
type NewCustomerForm = { name: string; team_id: string; fee_percent: string; currency: "VND" | "USD"; public_sheet_url: string; internal_sheet_url: string };
const errorText = (error: unknown) => error instanceof Error ? error.message : "Không thực hiện được.";

export default function GroupDirectoryPanel() {
  const [data, setData] = useState<Directory | null>(null);
  const [members, setMembers] = useState<Member[]>([]);
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [modes, setModes] = useState<Record<string, Mode>>({});
  const [picked, setPicked] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<Set<string>>(new Set());
  const inFlight = useRef(new Set<string>());
  const sequence = useRef(0);
  const [loading, setLoading] = useState(true);
  const [teams, setTeams] = useState<Array<{ id: number; name: string }>>([]);
  const [creating, setCreating] = useState<Member | null>(null);
  const [form, setForm] = useState<NewCustomerForm>({ name: "", team_id: "", fee_percent: "5", currency: "VND", public_sheet_url: "", internal_sheet_url: "" });
  const [isAdmin, setIsAdmin] = useState(false);
  useEffect(() => setIsAdmin(isAdminUser(readStoredAuthUser())), []);
  useEffect(() => { void fetchJson<{ items: Array<{ id: number; name: string }> }>("/teams").then(r => setTeams(r.items)).catch(() => setTeams([])); }, []);
  const [feedback, setFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  const load = useCallback(async () => {
    const current = ++sequence.current;
    setLoading(true);
    try {
      const [directory, queue, clients] = await Promise.all([
        fetchJson<Directory>("/telegram/groups"), fetchJson<{ items: Member[] }>("/telegram/unsynced"),
        fetchJson<Customer[]>("/customers"),
      ]);
      if (current !== sequence.current) return;
      setData(directory);
      setMembers(queue.items);
      setCustomers(clients.filter(c => c.is_active !== false));
      setModes({});
      setPicked(previous => Object.fromEntries(queue.items.map(m => [m.tg_user_id,
        previous[m.tg_user_id] ?? String(m.suggested_customer_id ?? "")])));
    } catch (error) {
      if (current === sequence.current) setFeedback({ ok: false, text: errorText(error) });
    } finally { if (current === sequence.current) setLoading(false); }
  }, []);
  useEffect(() => { void load(); return () => { sequence.current++; }; }, [load]);

  const run = async (key: string, action: () => Promise<Result>, done: string) => {
    if (inFlight.current.has(key)) return;
    inFlight.current.add(key);
    setBusy(new Set(inFlight.current));
    setFeedback(null);
    try {
      const result = await action();
      const warning = result.card_synced === false ? " Chưa cập nhật được thẻ Telegram; dữ liệu CRM đã lưu." : "";
      setFeedback({ ok: true, text: `${result.message || result.note || done}${warning}` });
    } catch (error) { setFeedback({ ok: false, text: errorText(error) }); }
    finally { await load(); inFlight.current.delete(key); setBusy(new Set(inFlight.current)); }
  };
  const remind = () => run("remind", () => postJson<Result>("/telegram/remind-next"), "Đã kiểm tra lượt nhắc.");
  const configure = (row: Group, mode: Mode, customerId?: number) => {
    const customer = data?.bindable_customers.find(c => c.id === customerId);
    if (mode === "dedicated" && !window.confirm(`Gắn nhóm “${row.title}” cho khách “${customer?.name}”? Nhóm sẽ nhận thông báo tài khoản của khách.`)) return;
    void run(`group:${row.group_chat_id}`, () => postJson<Result>(`/telegram/groups/${row.group_chat_id}/configure`,
      { mode, customer_id: customerId ?? null }), "Đã cấu hình nhóm.");
  };
  const resolve = (member: Member, action: "bind_primary" | "bind_secondary" | "ignore") => {
    const customerId = Number(picked[member.tg_user_id]);
    const customer = customers.find(c => c.id === customerId);
    if (action !== "ignore" && !customer) return;
    if (action !== "ignore" && !window.confirm(`Gắn Telegram của “${member.full_name}” vào khách “${customer?.name}”? Người này sẽ có quyền xem thông tin khách qua Bot.`)) return;
    void run(`member:${member.tg_user_id}`, () => postJson<Result>("/telegram/bindings/resolve", {
      tg_user_id: member.tg_user_id, action, customer_id: action === "ignore" ? null : customerId,
    }), "Đã xử lý yêu cầu.");
  };

  const openCreate = (member: Member) => {
    setForm({ name: member.full_name, team_id: "", fee_percent: "5", currency: "VND", public_sheet_url: "", internal_sheet_url: "" });
    setCreating(member);
  };
  const submitCreate = () => {
    const member = creating;
    if (!member || !form.name.trim()) return;
    setCreating(null);
    void run(`member:${member.tg_user_id}`, () => postJson<Result>("/telegram/bindings/create-customer", {
      tg_user_id: member.tg_user_id, name: form.name.trim(), team_id: form.team_id ? Number(form.team_id) : null,
      fee_percent: form.fee_percent, currency: form.currency,
      public_sheet_url: form.public_sheet_url.trim() || null, internal_sheet_url: form.internal_sheet_url.trim() || null,
    }), "Đã tạo khách mới và gắn Telegram.");
  };

  return <div className="space-y-5 text-slate-900 tabular-nums">
    {creating && <div role="dialog" aria-modal="true" aria-label="Tạo khách mới" className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onClick={() => setCreating(null)}>
      <div className="w-full max-w-lg space-y-3 rounded-xl bg-white p-5 shadow-xl" onClick={event => event.stopPropagation()}>
        <h3 className="text-base font-bold">+ Tạo khách mới từ Telegram</h3>
        <div className="rounded-lg bg-slate-50 p-2 text-xs text-slate-600">Telegram ID: <span className="mono font-semibold">{creating.tg_user_id}</span> · {creating.tg_username ? `@${creating.tg_username}` : "Chưa có username"} <span className="text-slate-400">(lấy từ hàng đợi, không sửa được)</span></div>
        <label className="block text-xs font-medium">Tên khách<input className="mt-1 w-full" aria-label="Tên khách" value={form.name} maxLength={255} onChange={e => setForm({ ...form, name: e.target.value })} /></label>
        <div className="grid grid-cols-3 gap-2">
          <label className="block text-xs font-medium">Team<select className="mt-1 w-full" aria-label="Team" value={form.team_id} onChange={e => setForm({ ...form, team_id: e.target.value })}><option value="">Không có team</option>{teams.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}</select></label>
          <label className="block text-xs font-medium">Phí dịch vụ (%)<input className="mt-1 w-full" aria-label="Phí dịch vụ (%)" inputMode="decimal" value={form.fee_percent} onChange={e => setForm({ ...form, fee_percent: e.target.value })} /></label>
          <label className="block text-xs font-medium">Loại tiền tệ<select className="mt-1 w-full" aria-label="Loại tiền tệ" value={form.currency} onChange={e => setForm({ ...form, currency: e.target.value as "VND" | "USD" })}><option>VND</option><option>USD</option></select></label>
        </div>
        <label className="block text-xs font-medium">Link Sheet khách xem (tuỳ chọn)<input className="mt-1 w-full" aria-label="Link Sheet khách xem" value={form.public_sheet_url} onChange={e => setForm({ ...form, public_sheet_url: e.target.value })} /></label>
        <label className="block text-xs font-medium">Link Sheet nội bộ (tuỳ chọn)<input className="mt-1 w-full" aria-label="Link Sheet nội bộ" value={form.internal_sheet_url} onChange={e => setForm({ ...form, internal_sheet_url: e.target.value })} /></label>
        <div className="flex justify-end gap-2"><button type="button" className="btn" onClick={() => setCreating(null)}>Huỷ</button>
          <button type="button" className="btn primary" disabled={!form.name.trim()} onClick={submitCreate}>Tạo khách &amp; gắn Telegram</button></div>
      </div>
    </div>}
    {feedback && <p role={feedback.ok ? "status" : "alert"} className={`rounded-xl border p-3 text-sm whitespace-pre-line ${feedback.ok ? "border-emerald-200 bg-emerald-50 text-emerald-800" : "border-red-200 bg-red-50 text-red-700"}`}>{feedback.text}</p>}
    <section className="rounded-xl border border-slate-200 bg-white p-5">
      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div><h2 className="text-sm font-bold">Tất cả nhóm bot đã ghi nhận</h2>
          <p className="mt-1 max-w-3xl text-xs text-slate-500">Khách riêng nhận thông báo tài khoản của khách. Nhóm chung chỉ quét và nhắc đồng bộ. Chỉ đếm được thành viên bot đã thấy.</p></div>
        <div className="flex flex-wrap gap-2">
          <button type="button" className="btn" disabled={busy.has("remind")} onClick={() => void remind()}>{busy.has("remind") ? "Đang nhắc…" : "Nhắc 1 người tiếp theo"}</button>
          <button type="button" className="btn" disabled={loading} onClick={() => void load()}>{loading ? "Đang tải…" : "Tải lại"}</button>
        </div>
      </div>
      <div className="table-scroll max-h-[560px] overflow-y-auto"><table className="w-full">
        <thead><tr><th>Nhóm</th><th>Chế độ / Khách hàng</th><th>Chưa đồng bộ / Đã biết</th><th>Tự động nhắc</th><th>Thao tác</th></tr></thead>
        <tbody>{data?.groups.map(row => {
          const key = row.group_chat_id, mode = modes[key] ?? row.mode;
          const disabled = busy.has(`group:${key}`), canRemind = row.mode !== "unconfigured" && row.mode !== "internal";
          const canConfigure = row.is_active === true && row.mode !== "team";
          return <tr key={key}>
            <td><div className="font-medium">{row.title || key}</div><div className="mono text-xs text-slate-500">{key}</div>
              {row.is_active === false && <div className="text-xs text-red-700">Bot đã rời nhóm</div>}
              {row.is_active === null && <div className="text-xs text-amber-700">Gõ /sync_group trong nhóm để cấu hình</div>}
              {row.added_by_outsider && <div className="text-xs text-amber-700">Người thêm bot ngoài nội bộ: {row.added_by}</div>}</td>
            <td><select className="w-full min-w-44" aria-label={`Chế độ ${row.title || key}`} value={mode} disabled={disabled || !canConfigure}
              onChange={event => { const next = event.target.value as Mode; setModes(previous => ({ ...previous, [key]: next })); if (next !== "dedicated") configure(row, next); }}>
              <option value="unconfigured" disabled>Chưa cấu hình</option><option value="shared">Nhóm chung (Quét &amp; nhắc)</option>
              <option value="dedicated">Nhóm riêng (1 khách)</option><option value="internal">Nhóm nội bộ (Bỏ qua)</option>
              {row.mode === "team" && <option value="team">Nhóm Team</option>}
            </select>
              {mode === "dedicated" && row.mode !== "dedicated" && <select className="mt-2 w-full" aria-label={`Khách cho ${row.title || key}`} value="" disabled={disabled || !canConfigure}
                onChange={event => { if (event.target.value) configure(row, "dedicated", Number(event.target.value)); }}>
                <option value="">Chọn khách hàng…</option>{data.bindable_customers.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>}
              {row.customers.map(c => <div key={c.id} className="mt-1 text-xs text-slate-500">{c.name}</div>)}</td>
            <td>{row.unsynced_count} / {row.known_members}</td>
            <td><input type="checkbox" aria-label={`Tự động nhắc ${row.title || key}`} checked={row.auto_remind_enabled}
              disabled={disabled || (!row.auto_remind_enabled && (!canRemind || row.is_active === false))}
              onChange={event => { const enabled = event.target.checked; void run(`group:${key}`, () => patchJson<Result>(`/telegram/groups/${key}/auto-remind`, { enabled }), enabled ? "Đã bật tự động nhắc." : "Đã tắt tự động nhắc."); }} /></td>
            <td><button type="button" className="btn danger" disabled={disabled || row.mode === "unconfigured" || row.mode === "team"}
              onClick={() => { if (window.confirm(`Đặt lại “${row.title || key}”? Gỡ liên kết khách và ngừng nhắc.`)) void run(`group:${key}`, () => postJson<Result>(`/telegram/groups/${key}/reset`), "Đã đặt lại nhóm."); }}>{disabled ? "Đang xử lý…" : "Đặt lại"}</button></td>
          </tr>;
        })}{!data?.groups.length && <tr><td colSpan={5} className="py-6 text-center text-slate-500">{loading ? "Đang tải nhóm…" : data ? "Bot chưa ghi nhận nhóm nào." : "Chưa tải được danh sách nhóm."}</td></tr>}</tbody>
      </table></div>
    </section>
    <section className="rounded-xl border border-slate-200 bg-white p-5">
      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div><h2 className="text-sm font-bold">Thành viên chưa đồng bộ &amp; Yêu cầu chờ duyệt ({members.length})</h2>
          <p className="mt-1 text-xs text-slate-500">Danh sách /unsynced và yêu cầu /myid. Duyệt trên CRM sẽ cập nhật và khóa nút trên thẻ Telegram của Admin nếu có.</p></div>
        <button type="button" className="btn" disabled={busy.has("remind")} onClick={() => void remind()}>Kiểm tra &amp; Nhắc ngay 1 người</button>
      </div>
      <div className="table-scroll max-h-[560px] overflow-y-auto"><table className="w-full">
        <thead><tr><th>Thành viên</th><th>Nhóm nguồn</th><th>Trạng thái</th><th>Gắn vào khách hàng CRM</th><th>Thao tác duyệt</th></tr></thead>
        <tbody>{members.map(member => {
          const key = member.tg_user_id, selected = picked[key] ?? "";
          const customer = customers.find(c => c.id === Number(selected));
          const secondary = Boolean(customer?.telegram_chat_id?.trim()), disabled = busy.has(`member:${key}`);
          return <tr key={key}>
            <td><div className="font-medium">{member.full_name}</div><div className="mono text-xs text-slate-500">{key}</div><div className="text-xs text-slate-500">{member.tg_username ? `@${member.tg_username}` : "Chưa có username"}</div></td>
            <td>{member.source_group_title || "Chat riêng / Nhóm ẩn"}</td>
            <td><div className={`text-xs ${member.status === "pending_approval" ? "text-amber-700" : "text-slate-600"}`}>{member.status === "pending_approval" ? "Đã gửi yêu cầu (/myid)" : `Đã nhắc ${member.remind_count} lần`}</div>
              {member.last_reminded_at && <div className="mt-1 text-xs text-slate-400">{new Date(member.last_reminded_at).toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" })}</div>}</td>
            <td><select className="w-full min-w-48" aria-label={`Khách cho ${member.full_name}`} value={selected} disabled={disabled}
              onChange={event => setPicked(previous => ({ ...previous, [key]: event.target.value }))}>
              <option value="">Chọn khách hàng…</option>{customers.map(c => <option key={c.id} value={c.id}>{c.name}{c.telegram_chat_id?.trim() ? " [Đã có ID chính]" : ""}</option>)}
            </select>{member.suggested_customer_name && <div className="mt-1 text-xs text-slate-500">Gợi ý: {member.suggested_customer_name}</div>}</td>
            <td><div className="flex flex-wrap gap-2">
              <button type="button" className="btn primary" disabled={disabled || !customer} onClick={() => resolve(member, secondary ? "bind_secondary" : "bind_primary")}>{disabled ? "Đang xử lý…" : secondary ? "+ Gắn liên hệ phụ" : "Gắn khách"}</button>
              {isAdmin && <button type="button" className="btn" disabled={disabled} onClick={() => openCreate(member)}>+ Tạo khách mới</button>}
              <button type="button" className="btn" disabled={disabled} onClick={() => resolve(member, "ignore")}>Bỏ qua</button>
            </div></td>
          </tr>;
        })}{!members.length && <tr><td colSpan={5} className="py-6 text-center text-slate-500">{loading ? "Đang tải thành viên…" : data ? "Không còn thành viên chưa đồng bộ hoặc yêu cầu chờ duyệt." : "Chưa tải được danh sách thành viên."}</td></tr>}</tbody>
      </table></div>
    </section>
  </div>;
}
