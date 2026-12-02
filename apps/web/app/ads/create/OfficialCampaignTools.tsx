"use client";
import { useEffect, useState } from "react";
import { fetchJson, postJson } from "../../../lib/api";
import { buildRequests, type Draft } from "./model";

type Audience = { id: string; name: string; targeting: Record<string, unknown> };
type Template = { id: number; name: string; kind: string; payload: { draft?: Draft; targeting?: Record<string, unknown>; status?: string; meta_campaign_id?: string } };
export function OfficialCampaignTools({ draft, viaId, currency, live, setDraft }: {
  draft: Draft; viaId?: number; currency: string; live: boolean; setDraft: (draft: Draft) => void;
}) {
  const [templates, setTemplates] = useState<Template[]>([]);
  const [audiences, setAudiences] = useState<Audience[]>([]);
  const [after, setAfter] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [confirm, setConfirm] = useState(false);
  const id = draft.accountId.replace(/^act_/, "");
  const base = `/adscheck/accounts/${id}`;
  const query = `?via_id=${viaId}`;
  useEffect(() => {
    let active = true;
    setTemplates([]); setAudiences([]); setAfter(null); setConfirm(false); setMessage("");
    if (live) fetchJson<{ items: Template[] }>(`${base}/templates`).then(r => { if (active) setTemplates(r.items); })
      .catch(e => { if (active) setMessage(e instanceof Error ? e.message : "Không tải được mẫu."); });
    return () => { active = false; };
  }, [base, live]);
  async function run(action: () => Promise<void>) {
    if (busy) return; setBusy(true); setMessage("");
    try { await action(); } catch (e) { setMessage(e instanceof Error ? e.message : "Thao tác thất bại."); }
    finally { setBusy(false); }
  }
  async function reload() { setTemplates((await fetchJson<{ items: Template[] }>(`${base}/templates`)).items); }
  const requests = buildRequests(draft, currency);
  const targeting = requests.find(r => r.node.startsWith("adset:"))?.body.targeting as Record<string, unknown> | undefined;
  return <section className="amc-card" style={{ padding: 16, margin: 12 }}>
    <strong>Chiến dịch Official Meta API · Bản nháp CRM</strong>
    <p>Lưu cấu hình đầy đủ vào CRM; đẩy chiến dịch và nhóm quảng cáo lên Meta ở PAUSED. Nội dung quảng cáo được giữ trong bản nháp để hoàn thiện.</p>
    <p>Đối tượng Meta có sẵn được đọc qua API. Đối tượng mới được lưu thành mẫu CRM.</p>
    <div className="amc-top-right">
      <button className="amc-btn" disabled={busy || !live} onClick={() => void run(async () => {
        if (!targeting) throw new Error("Cần ít nhất một nhóm quảng cáo.");
        await postJson(`${base}/audience-templates`, { name: draft.adsets[0].name, targeting }); await reload(); setMessage("Đã lưu mẫu đối tượng CRM.");
      })}>Lưu đối tượng CRM</button>
      <button className="amc-btn" disabled={busy || !live || !viaId} onClick={() => void run(async () => {
        const page = await fetchJson<{ items: Audience[]; next: string | null }>(`${base}/saved-audiences${query}`);
        setAudiences(page.items); setAfter(page.next); setMessage(`Đã tải ${page.items.length} đối tượng Meta.`);
      })}>Đọc Saved Audience từ Meta</button>
      {after && <button disabled={busy} onClick={() => void run(async () => {
        const page = await fetchJson<{ items: Audience[]; next: string | null }>(`${base}/saved-audiences${query}&after=${encodeURIComponent(after)}`);
        setAudiences(old => [...old, ...page.items]); setAfter(page.next);
      })}>Tải thêm đối tượng</button>}
      <select className="amc-select" defaultValue="" aria-label="Chọn đối tượng" onChange={e => {
        const [source, value] = e.target.value.split(":");
        const selected = source === "meta" ? audiences.find(a => a.id === value)?.targeting : templates.find(t => t.id === Number(value))?.payload.targeting;
        if (selected) { setDraft({ ...draft, adsets: draft.adsets.map(a => ({ ...a, savedTargeting: selected })) }); setMessage("Đã áp dụng đối tượng đã lưu cho các nhóm quảng cáo."); }
      }}><option value="">Chọn đối tượng cho các nhóm</option>
        {audiences.map(a => <option key={`meta:${a.id}`} value={`meta:${a.id}`}>Meta · {a.name}</option>)}
        {templates.filter(t => t.kind === "OFFICIAL_AUDIENCE").map(t => <option key={t.id} value={`crm:${t.id}`}>CRM · {t.name}</option>)}
      </select>
      <button className="amc-btn" onClick={() => setDraft({ ...draft, adsets: draft.adsets.map(a => ({ ...a, savedTargeting: undefined })) })}>Dùng đối tượng chỉnh tay</button>
      <button className="amc-btn" disabled={busy || !live} onClick={() => void run(async () => {
        const c = draft.campaign;
        if (!c.cbo || c.budgetType !== "daily" || c.bidStrategy !== "LOWEST_COST_WITHOUT_CAP" || c.buyingType !== "AUCTION" || c.spendCap) throw new Error("Luồng gửi hiện hỗ trợ AUCTION, ngân sách chiến dịch theo ngày, chi phí thấp nhất và không đặt Spend Cap chiến dịch.");
        const adsets = requests.filter(r => r.node.startsWith("adset:")).map(r => { const { campaign_id, status, ...body } = r.body; return body; });
        await postJson(`${base}/drafts`, { campaign: { name: c.name, objective: c.objective, daily_budget: c.budget,
          special_ad_categories: c.specialCats, special_ad_category_country: c.specialCats.length ? c.specialCountries : [], confirm: true }, draft: JSON.parse(JSON.stringify(draft)), adsets });
        await reload(); setMessage("Đã lưu bản nháp CRM.");
      })}>Lưu bản nháp CRM</button>
    </div>
    <label><input type="checkbox" checked={confirm} onChange={e => setConfirm(e.target.checked)} /> Xác nhận tạo chiến dịch PAUSED trên Meta</label>
    {templates.filter(t => t.kind === "OFFICIAL_CAMPAIGN_DRAFT").map(t => <div key={t.id} className="amc-top-right">
      <span>{t.name} · {t.payload.status} {t.payload.meta_campaign_id}</span>
      <button className="amc-btn" disabled={busy} onClick={() => { if (t.payload.draft) setDraft(t.payload.draft); }}>Nạp bản nháp</button>
      <button className="amc-btn" disabled={busy || !confirm || !viaId || t.payload.status !== "DRAFT"} onClick={() => void run(async () => {
        try {
          const result = await postJson<{ id: string }>(`${base}/drafts/${t.id}/publish${query}`, { confirm: true });
          setConfirm(false); setMessage(`Đã tạo chiến dịch ${result.id} PAUSED.`);
        } finally { await reload(); }
      })}>Tạo PAUSED trên Meta</button>
    </div>)}
    {message && <p role="status">{message}</p>}
  </section>;
}
