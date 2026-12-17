"use client";

import { useEffect, useState } from "react";
import { fetchJson, postJson } from "../../lib/api";
import { errText, inputCls, Notice, type CustomerRef } from "./shared";

type Tab = { title: string; kind: string; status: string; valid_rows: number; skipped_rows: number; message?: string; skipped_samples: Array<{ row: number; reason: string }>; price_overrides?: number; blocks?: { sales: number; purchases: number; funds: number }; columns: Record<string, string> };
type Suggestion = { action: "CRM" | "RETAIL"; customer_id?: number; customer_name?: string };
type BuyerRow = { name: string; rows: number; ambiguous_crm: boolean; suggestion: Suggestion };
type Preview = { spreadsheet_id: string; tabs: Tab[]; totals: { vias: number; assignments: number; sales: number; purchases: number; funds: number }; buyers: BuyerRow[] };
type Mapping = { action: "CRM" | "RETAIL" | "IGNORE"; customer_id?: number };
type Stats = Record<string, Record<string, number>>;

export default function ImportModal({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [url, setUrl] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [maps, setMaps] = useState<Record<string, Mapping>>({});
  const [customers, setCustomers] = useState<CustomerRef[]>([]);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Stats | null>(null);
  const [msg, setMsg] = useState({ text: "", error: false });
  useEffect(() => { fetchJson<CustomerRef[]>("/customers").then(setCustomers).catch(() => undefined); }, []);

  const run = async (confirm: boolean) => {
    setBusy(true);
    try {
      const base = { spreadsheet_url: url.trim() || null };
      if (!confirm) {
        const data = await postJson<Preview>("/materials/import/preview", base, { detailedErrors: true });
        setPreview(data);
        setMaps(Object.fromEntries(data.buyers.map((b) => [b.name, b.suggestion.action === "CRM" ? { action: "CRM", customer_id: b.suggestion.customer_id } : { action: "RETAIL" }])));
        setMsg({ text: "", error: false });
      } else {
        const mappings = Object.entries(maps).map(([name, m]) => ({ name, ...m }));
        const data = await postJson<{ stats: Stats }>("/materials/import/confirm", { ...base, mappings }, { detailedErrors: true });
        setResult(data.stats);
        setMsg({ text: "Đã import. Chạy lại không tạo dòng trùng.", error: false });
        onDone();
      }
    } catch (e) { setMsg({ text: errText(e), error: true }); } finally { setBusy(false); }
  };
  const incompleteCrm = Object.values(maps).some((m) => m.action === "CRM" && !m.customer_id);

  return <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 grid place-items-center bg-black/40 p-4">
    <div className="max-h-[90vh] w-full max-w-4xl space-y-3 overflow-auto rounded-xl bg-white p-5 text-xs text-slate-900">
      <div className="flex items-center justify-between"><h2 className="text-sm font-bold">Import từ Google Sheet “Nguyên Liệu”</h2><button type="button" className="btn" onClick={onClose}>Đóng</button></div>
      <p className="text-slate-500">Chỉ ĐỌC Sheet. Bước 1: xem trước; bước 2: map tên khách (khách lẻ vào danh bạ riêng, không vào /customers); bước 3: xác nhận.</p>
      <div className="flex gap-2"><input className={inputCls} placeholder="Link Google Sheet (bỏ trống = Sheet Nguyên Liệu mặc định)" value={url} onChange={(e) => setUrl(e.target.value)} />
        <button type="button" className="btn primary" disabled={busy} onClick={() => void run(false)}>Xem trước</button></div>
      <Notice {...msg} />
      {preview && <>
        <p>Sẽ import: <b>{preview.totals.vias}</b> VIA · <b>{preview.totals.assignments}</b> TKQC · <b>{preview.totals.sales}</b> dòng bán · <b>{preview.totals.purchases}</b> dòng nhập hàng · <b>{preview.totals.funds}</b> dòng ngân sách.</p>
        {preview.tabs.some((t) => t.status === "HIDDEN") && <p className="text-amber-700">Có tab đang ẩn trong Google Sheet — bỏ ẩn tab rồi xem trước lại để import.</p>}
        {preview.tabs.some((t) => (t.price_overrides ?? 0) > 0) && <p className="text-slate-600">Một số dòng có đơn giá khác tiêu đề cột; đã dùng đơn giá thực = THÀNH TIỀN ÷ số lượng ({preview.tabs.reduce((n, t) => n + (t.price_overrides ?? 0), 0)} dòng).</p>}
        <table className="w-full"><thead><tr className="text-left text-slate-500"><th>Tab</th><th>Kết quả</th><th>Hợp lệ</th><th>Bỏ qua</th></tr></thead>
          <tbody>{preview.tabs.map((t) => <tr key={t.title} className="border-t border-slate-100 align-top">
            <td>{t.title}</td>
            <td><span className={`pill ${t.status === "OK" ? "text-emerald-700" : (t.status === "UNRECOGNIZED" || t.status === "HIDDEN") ? "text-red-600" : ""}`}>{t.status}</span>{t.message ? <div className="text-slate-500">{t.message}</div> : null}
              {Object.keys(t.columns).length > 0 && <div className="text-slate-500">Cột nhận diện: {Object.entries(t.columns).map(([k, v]) => `${k}→${v}`).join(" · ")}</div>}</td>
            <td>{t.valid_rows}</td>
            <td>{t.skipped_rows}{t.skipped_samples.length > 0 && <div className="text-slate-500">{t.skipped_samples.map((s) => `dòng ${s.row}: ${s.reason}`).join("; ")}</div>}</td></tr>)}</tbody></table>
        <h3 className="font-bold">Map khách hàng</h3>
        <table className="w-full"><thead><tr className="text-left text-slate-500"><th>Tên trong Sheet</th><th>Số dòng</th><th>Xử lý</th></tr></thead>
          <tbody>{preview.buyers.map((b) => { const m = maps[b.name] ?? { action: "RETAIL" }; return <tr key={b.name} className="border-t border-slate-100">
            <td>{b.name}{b.ambiguous_crm && <span className="pill ml-1 text-amber-700">trùng tên CRM</span>}</td><td>{b.rows}</td>
            <td className="flex gap-2"><select className={inputCls} value={m.action} onChange={(e) => setMaps((x) => ({ ...x, [b.name]: { action: e.target.value as Mapping["action"], customer_id: undefined } }))}>
              <option value="CRM">Khách CRM</option><option value="RETAIL">Khách lẻ</option><option value="IGNORE">Bỏ qua</option></select>
              {m.action === "CRM" && <select className={inputCls} value={m.customer_id ?? ""} onChange={(e) => setMaps((x) => ({ ...x, [b.name]: { action: "CRM", customer_id: Number(e.target.value) || undefined } }))}>
                <option value="">Chọn khách CRM…</option>{customers.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select>}</td></tr>; })}</tbody></table>
        <button type="button" className="btn primary" disabled={busy || incompleteCrm || result !== null} onClick={() => void run(true)}>Xác nhận Import</button>
        {incompleteCrm && <span className="ml-2 text-amber-700">Chọn khách CRM cho các dòng đã chọn “Khách CRM”.</span>}
      </>}
      {result && <pre className="rounded bg-slate-50 p-2">{JSON.stringify(result, null, 2)}</pre>}
    </div>
  </div>;
}
