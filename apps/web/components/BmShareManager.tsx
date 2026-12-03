"use client";
import { useEffect, useState, useCallback } from "react";
import { fetchJson, postJson, getAdsCheckData } from "../lib/api";

type Ref = { id: number; name: string };
type BM = { bm_id: string; name: string };
type Request = { id: number; customer_id: number; ad_account_id: string; business_id: string; target_value: string;
  share_mode: "email" | "partner_bm"; status: string; invite_link: string | null; tasks: string[];
  attempts: number; error_message: string | null; backup_available: boolean; created_at: string };
export type BmShareBackup = { businessId: string; accountIds: string[]; email: string; customerId: number; tasks: string[]; error: string | null };
const labels: Record<string, string> = { PENDING_ACCEPT: "Chờ Accept", ASSIGNED: "Đã cấp quyền", FAILED: "Thất bại", REVOKED: "Đã thu hồi", EXPIRED: "Hết hạn" };

export function BmShareManager({ accountIds = [], sourceBm = "", customers: initialCustomers, bms: initialBms, onBridge }: {
  accountIds?: string[]; sourceBm?: string; customers?: Ref[]; bms?: BM[]; onBridge?: (backup?: BmShareBackup) => void;
}) {
  const [customers, setCustomers] = useState<Ref[]>(initialCustomers || []);
  const [bms, setBms] = useState<BM[]>(initialBms || []);
  const [customer, setCustomer] = useState("");
  const [bm, setBm] = useState(sourceBm);
  const [mode, setMode] = useState<"email" | "partner_bm">("email");
  const [target, setTarget] = useState("");
  const [ids, setIds] = useState(accountIds.map(id => id.replace(/^act_/, "")).join("\n"));
  const [tasks, setTasks] = useState(["ADVERTISE", "ANALYZE"]);
  const [rows, setRows] = useState<Request[]>([]);
  const [filter, setFilter] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const load = useCallback(async () => {
    const q = new URLSearchParams(); if (customer) q.set("customer_id", customer); if (filter) q.set("status", filter);
    setRows((await fetchJson<{ items: Request[] }>(`/ad-accounts/share-bm?${q}`)).items);
  }, [customer, filter]);
  useEffect(() => { void load().catch(e => setError(e instanceof Error ? e.message : "Không tải được lịch sử.")); }, [load]);
  useEffect(() => {
    const timer = setInterval(() => void load().catch(() => {}), 15000);
    return () => clearInterval(timer);
  }, [load]);
  useEffect(() => {
    if (!initialCustomers) fetchJson<Ref[]>("/customers").then(setCustomers).catch(e => setError(String(e)));
    if (!initialBms) getAdsCheckData({ tab: "group", page_size: 1000 }).then(r => setBms(r.items as BM[])).catch(e => setError(String(e)));
  }, [initialCustomers, initialBms]);
  async function action(run: () => Promise<void>) {
    if (busy) return; setBusy(true); setError(""); setNotice("");
    try { await run(); await load(); } catch (e) { setError(e instanceof Error ? e.message : "Thao tác thất bại."); }
    finally { setBusy(false); }
  }
  const fallback = onBridge || (() => { window.location.href = "/accounts?share=bridge"; });
  return <section className="space-y-4 text-sm">
    <p>Email BM sẽ mời khách vào BM nguồn, sau đó cấp quyền Meta khi khách Accept. Một TKQC có thể chia sẻ cho nhiều khách/email. Lời mời chờ tối đa 72 giờ.</p>
    <p className="text-xs opacity-75">Chủ công nợ, phí và phân công hiện có được giữ nguyên. Chỉ TKQC chưa có chủ và chưa có phân công mới được tự gán cho khách đã chọn; chuyển chủ qua thao tác CRM riêng.</p>
    <p className="text-xs opacity-75">TKQC thuộc BM nguồn qua owned/client đều có thể gửi lệnh, kể cả Cần thanh toán hoặc DIE. Trạng thái và user_tasks chỉ là cảnh báo; Meta quyết định quyền thực tế.</p>
    <form className="space-y-3" onSubmit={event => {
      event.preventDefault(); void action(async () => {
        const accounts = [...new Set(ids.split(/[\s,;]+/).map(id => id.replace(/^act_/, "")).filter(Boolean))];
        if (!accounts.length || accounts.some(id => !/^\d{1,32}$/.test(id))) throw new Error("Nhập ID TKQC dạng số, mỗi ID một dòng.");
        const results: Request[] = [];
        for (const account of accounts) {
          try { results.push(await postJson<Request>("/ad-accounts/share-bm", {
            customer_id: Number(customer), ad_account_id: account, business_id: bm, share_mode: mode,
            target_value: target, tasks, role: "EMPLOYEE" })); }
          catch (e) { setError(previous => `${previous}\n${account}: ${e instanceof Error ? e.message : "Không tạo được yêu cầu."}`.trim()); }
        }
        setNotice(`Đã xử lý ${results.length}/${accounts.length} yêu cầu. ${results.filter(r => r.status === "ASSIGNED").length} đã cấp quyền.`);
        const failed = results.filter(r => r.status === "FAILED");
        if (failed.length) setError(previous => [previous, ...failed.map(r => `${r.ad_account_id}: ${r.error_message}`)].filter(Boolean).join("\n"));
      });
    }}>
      <fieldset disabled={busy} className="space-y-3">
      <label className="block">Khách hàng<select className="block w-full rounded border p-2 text-slate-900" value={customer} onChange={e => setCustomer(e.target.value)} required>
        <option value="">Chọn khách</option>{customers.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
      </select></label>
      <label className="block">BM nguồn<select className="block w-full rounded border p-2 text-slate-900" value={bm} onChange={e => setBm(e.target.value)}>
        <option value="">Chọn BM nguồn</option>{bms.map(b => <option key={b.bm_id} value={b.bm_id}>{b.name} · {b.bm_id}</option>)}
      </select><input className="mt-1 w-full rounded border p-2 font-mono tabular-nums text-slate-900" aria-label="BM nguồn ID" required pattern="[0-9]+" value={bm} onChange={e => setBm(e.target.value)} placeholder="Hoặc nhập BM ID nguồn" /></label>
      <label className="block">Cách chia sẻ<select className="block w-full rounded border p-2 text-slate-900" value={mode} onChange={e => { setMode(e.target.value as "email" | "partner_bm"); setTarget(""); }}>
        <option value="email">Email BM</option><option value="partner_bm">BM ID đối tác</option>
      </select></label>
      <label className="block">{mode === "email" ? "Email nhận lời mời (EMPLOYEE)" : "BM ID đối tác"}<input className="block w-full rounded border p-2 text-slate-900" type={mode === "email" ? "email" : "text"} value={target} onChange={e => setTarget(e.target.value)} required /></label>
      <label className="block">ID TKQC<textarea className="block w-full rounded border p-2 font-mono tabular-nums text-slate-900" required value={ids} onChange={e => setIds(e.target.value)} placeholder="Mỗi ID một dòng" /></label>
      <div className="flex flex-wrap gap-3">{["ADVERTISE", "ANALYZE", "MANAGE"].map(task => <label key={task} className="inline-flex items-center gap-1"><input type="checkbox" checked={tasks.includes(task)} onChange={e => setTasks(old => e.target.checked ? [...old, task] : old.filter(t => t !== task))} />{task}</label>)}</div>
      <label className="block"><input type="checkbox" required /> Tôi xác nhận mời/cấp quyền Meta cho khách đã chọn; giữ nguyên chủ công nợ hiện có.</label>
      <button type="submit" className="btn primary" disabled={busy || !tasks.length}>{busy ? "Đang xử lý…" : "Chia sẻ qua Meta API"}</button>
      </fieldset>
    </form>
    {notice && <p role="status" className="rounded border border-emerald-300 bg-emerald-50 p-2 text-emerald-800">{notice}</p>}
    {error && <p role="alert" className="whitespace-pre-line rounded border border-rose-300 bg-rose-50 p-2 text-rose-800">{error}</p>}
    <button type="button" className="btn" disabled={busy} onClick={() => {
      const selected = ids.split(/[\s,;]+/).map(id => id.replace(/^act_/, ""));
      if (rows.some(row => row.status === "PENDING_ACCEPT" && selected.includes(row.ad_account_id) && row.share_mode === mode && row.target_value === target.trim().toLowerCase())) {
        setError("Có yêu cầu đang chờ Accept. Thu hồi/dừng theo dõi yêu cầu đó trước khi chuyển sang Bridge để tránh mời trùng."); return;
      }
      fallback();
    }}>Fallback sang Extension Bridge ↗</button>
    <p className="text-xs opacity-75">Bridge là luồng dự phòng hiện có; mở luồng dự phòng không đánh dấu yêu cầu API là đã cấp quyền.</p>
    <div className="flex flex-wrap gap-2"><select aria-label="Lọc trạng thái Share" disabled={busy} className="rounded border p-2 text-slate-900" value={filter} onChange={e => setFilter(e.target.value)}>
      <option value="">Mọi trạng thái</option>{Object.entries(labels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
    </select><button type="button" className="btn" onClick={() => void action(load)} disabled={busy}>Tải lại</button></div>
    <div className="max-h-96 overflow-auto"><table className="w-full text-left text-xs"><thead><tr><th>TKQC / BM</th><th>Người nhận</th><th>Trạng thái</th><th>Thao tác</th></tr></thead>
      <tbody>{rows.map(row => <tr key={row.id} className="border-t"><td className="p-2 font-mono tabular-nums">{row.ad_account_id}<br />BM {row.business_id}</td>
        <td className="p-2">{customers.find(c => c.id === row.customer_id)?.name || `Khách #${row.customer_id}`}<br />{row.target_value}<br />{row.tasks.join(", ")}</td><td className="p-2"><strong>{labels[row.status] || row.status}</strong><br />Lượt xử lý: {row.attempts}{row.error_message && <p className="text-rose-600">{row.error_message}</p>}</td>
        <td className="space-y-1 p-2">{["PENDING_ACCEPT", "FAILED"].includes(row.status) && <button type="button" className="btn" disabled={busy} onClick={() => void action(async () => { const r = await postJson<Request>(`/ad-accounts/share-bm/${row.id}/verify`, {}); setNotice(labels[r.status]); if(r.error_message) setError(r.error_message); })}>Kiểm tra lại</button>}
          {row.backup_available && row.share_mode === "email" && onBridge && <button type="button" className="btn" disabled={busy} onClick={() => {
            if (rows.some(other => other.status === "PENDING_ACCEPT" && other.business_id === row.business_id && other.target_value === row.target_value)) {
              setError("Có lời mời đang chờ Accept cho email/BM này. Kiểm tra trên Meta trước khi chuyển kênh."); return;
            }
            onBridge({ businessId: row.business_id, accountIds: [row.ad_account_id], email: row.target_value, customerId: row.customer_id, tasks: row.tasks, error: row.error_message });
          }}>Dùng Extension dự phòng</button>}
          {row.invite_link && <button type="button" className="btn" onClick={() => void navigator.clipboard.writeText(row.invite_link!).then(() => setNotice("Đã copy link mời.")).catch(() => setError("Không sao chép được link."))}>Copy link mời</button>}
          {row.status !== "REVOKED" && <button type="button" className="btn text-rose-600" disabled={busy} onClick={() => { if(window.confirm(`Thu hồi quyền TKQC ${row.ad_account_id} của ${row.target_value}?`)) void action(async () => { const r = await postJson<Request>(`/ad-accounts/share-bm/${row.id}/revoke`, {}); setNotice(labels[r.status]); if(r.error_message) setError(r.error_message); }); }}>Thu hồi</button>}
        </td></tr>)}</tbody></table>{!rows.length && <p>Chưa có yêu cầu phù hợp.</p>}</div>
  </section>;
}
