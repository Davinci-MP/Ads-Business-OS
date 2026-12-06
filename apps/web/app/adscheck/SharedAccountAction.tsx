"use client";

import { useEffect, useState } from "react";
import { CompactMultiSelectList } from "../../components/CompactMultiSelectList";
import { fetchJson, patchJson, postJson, updateAdsCheckAccount } from "../../lib/api";
import type { Customer } from "../../types/admin";
import type { Account } from "./assets";

type CampaignOwner = { id: number; meta_campaign_id: string; name: string; customer_id: number | null; assignment_source: string | null };

export function SharedAccountAction({ account, report }: { account?: Account; report: (message: string, success: boolean) => void }) {
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [primary, setPrimary] = useState<number | null>(account?.customer_id ?? null);
  const [additional, setAdditional] = useState<number[]>(account?.additional_customer_ids ?? []);
  const [campaigns, setCampaigns] = useState<CampaignOwner[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [month, setMonth] = useState(() => new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Ho_Chi_Minh", year: "numeric", month: "2-digit" }).format(new Date()));
  const path = account ? `/ads-check/accounts/${encodeURIComponent(account.act_id)}/campaigns` : "";

  useEffect(() => {
    let active = true;
    setPrimary(account?.customer_id ?? null);
    setAdditional(account?.additional_customer_ids ?? []);
    setCampaigns([]);
    setError("");
    if (account) Promise.all([fetchJson<Customer[]>("/customers"), fetchJson<CampaignOwner[]>(path)])
      .then(([people, rows]) => { if (active) { setCustomers(people); setCampaigns(rows); } })
      .catch(reason => { if (active) setError(reason instanceof Error ? reason.message : "Không tải được phân công Campaign."); });
    return () => { active = false; };
  }, [account?.id, path]);

  if (!account) return <p>Chọn một TKQC để gắn khách hàng và quản lý Campaign.</p>;
  const members = customers.filter(c => c.id === primary || additional.includes(c.id));

  async function run(action: () => Promise<void>) {
    if (busy) return;
    setBusy(true); setError("");
    try { await action(); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Không lưu được phân công."); }
    finally { setBusy(false); }
  }

  return <div className="ws-action-form space-y-4 tabular-nums">
    <p className="break-words"><strong>{account.name}</strong> · {account.act_id}</p>
    {error && <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">{error}</p>}
    <label className="block text-sm font-medium">Khách hàng chính<select className="mt-1 block w-full" value={primary ?? ""} disabled={busy} onChange={event => {
      const id = event.target.value ? Number(event.target.value) : null;
      setPrimary(id); setAdditional(previous => previous.filter(cid => cid !== id));
    }}><option value="">Chưa gán</option>{customers.map(customer => <option key={customer.id} value={customer.id}>{customer.name} · #{customer.id}</option>)}</select></label>
    <CompactMultiSelectList label="Khách hàng chạy chung" options={customers.filter(c => c.id !== primary)} selectedIds={additional} onChange={setAdditional} disabled={busy} />
    <p className="text-xs text-slate-500">Campaign tự khớp tên khách trên TKQC. Không khớp sẽ thuộc khách chính; tên khớp nhiều khách cần chọn tay. Mỗi khách dùng mức phí riêng, mặc định 4%.</p>
    <button type="button" className="ws-button ws-primary" disabled={busy} onClick={() => void run(async () => {
      const result = await updateAdsCheckAccount(account.act_id, { customer_id: primary, additional_customer_ids: additional });
      setCampaigns(await fetchJson<CampaignOwner[]>(path));
      report(result.message, result.success);
    })}>{busy ? "Đang xử lý…" : "Lưu khách hàng"}</button>
    <div className="border-t pt-4">
      <div className="mb-3 flex flex-wrap items-end gap-2"><label className="block text-sm">Tháng đồng bộ<input className="mt-1 block" type="month" value={month} onChange={event => setMonth(event.target.value)} disabled={busy} /></label>
        <button type="button" className="ws-button" disabled={busy || !month || !members.length} onClick={() => void run(async () => {
          const result = await postJson<{ message: string }>(`${path}/sync?month=${encodeURIComponent(month)}`, {});
          setCampaigns(await fetchJson<CampaignOwner[]>(path)); report(result.message, true);
        })}>Đồng bộ Campaign</button></div>
      <h3 className="mb-2 font-semibold">Campaign & khách hàng nhận chi tiêu</h3>
      <div className="max-h-64 space-y-3 overflow-y-auto pr-1">
        {!campaigns.length && <p className="text-sm text-slate-500">Chưa có Campaign. Lưu khách chạy chung rồi đồng bộ tháng cần xem.</p>}
        {campaigns.map(campaign => <div key={campaign.id} className="rounded-lg border border-slate-200 bg-white p-3">
          <p className="truncate text-sm font-medium" title={campaign.name}>{campaign.name}</p><small className="block text-slate-500">{campaign.meta_campaign_id}</small>
          <label className="mt-2 block text-sm">Khách hàng<select className="mt-1 block w-full" aria-label={`Khách hàng Campaign ${campaign.meta_campaign_id}`} disabled={busy} value={campaign.assignment_source === "MANUAL" ? String(campaign.customer_id) : "auto"} onChange={event => {
            const value = event.target.value;
            void run(async () => {
              await patchJson(`${path}/${campaign.id}`, value === "auto" ? { automatic: true } : { customer_id: Number(value) });
              setCampaigns(await fetchJson<CampaignOwner[]>(path)); report("Đã cập nhật khách nhận chi tiêu Campaign.", true);
            });
          }}><option value="auto">Tự động · {members.find(c => c.id === campaign.customer_id)?.name ?? "Chưa xác định"}</option>
            {members.map(c => <option key={c.id} value={c.id}>Chọn tay · {c.name}</option>)}</select></label>
          {campaign.assignment_source === "AMBIGUOUS" && <small className="text-amber-700">Khớp nhiều khách. Chọn một khách để phân bổ.</small>}
        </div>)}
      </div>
    </div>
  </div>;
}
