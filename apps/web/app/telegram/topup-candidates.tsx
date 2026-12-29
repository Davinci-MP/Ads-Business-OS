"use client";

import { useCallback, useEffect, useState } from "react";
import { fetchJson } from "../../lib/api";
import { filterTopup } from "../../lib/topup.mjs";
import { formatBalanceVnd } from "../../lib/vnd.mjs";

export type TopupRow = {
  customer_id: number;
  customer_name: string;
  connected: boolean;
  sheet_balance: string | null;
  today_meta_spend: string | null;
  today_meta_fee: string | null;
  today_meta_total: string | null;
  sheet_recorded_today: string | null;
  remaining_budget: string | null;
  is_negative: boolean | null;
  complete: boolean;
  sheet_error: string | null;
  meta_error: string | null;
  warnings: string[];
  meta_synced_at: string | null;
};
type Filter = "negative" | "all" | "problem";

const FILTERS: Array<{ key: Filter; label: string }> = [
  { key: "negative", label: "Đang âm ngân sách" },
  { key: "all", label: "Tất cả khách được giao" },
  { key: "problem", label: "Thiếu dữ liệu" },
];

const time = (value: string) => new Date(value).toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" });

export default function TopupCandidates({ admin = false, selectedId, disabled, onSelect }: {
  admin?: boolean;
  selectedId: number | null;
  disabled: boolean;
  onSelect: (customerId: number) => void;
}) {
  const [rows, setRows] = useState<TopupRow[] | null>(null);
  const [filter, setFilter] = useState<Filter>("negative");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setRows((await fetchJson<{ items: TopupRow[] }>("/telegram/customer-messages/topup-candidates")).items);
    } catch (reason) {
      setRows(null);
      setError(reason instanceof Error ? reason.message : "Không đối chiếu được ngân sách.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const shown: TopupRow[] = rows ? (filterTopup(rows, filter) as TopupRow[]) : [];

  return (
    <div className="space-y-2 rounded-lg border border-slate-200 p-3">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-bold">Đối chiếu ngân sách hôm nay</h2>
        <button type="button" className="btn" disabled={loading || disabled} onClick={() => void load()}>Tải lại</button>
      </div>
      {loading && <p role="status" className="text-xs text-slate-500">Đang đọc Sheet và đối chiếu chi tiêu Meta…</p>}
      {error && <p role="alert" className="text-xs text-red-700">{error}</p>}
      {rows && !loading && (
        <>
          <div className="flex flex-wrap gap-2">
            {FILTERS.map((item) => (
              <button key={item.key} type="button" aria-pressed={filter === item.key}
                className={`btn ${filter === item.key ? "primary" : ""}`} onClick={() => setFilter(item.key)}>
                {admin && item.key === "all" ? "Tất cả khách" : item.label} ({filterTopup(rows, item.key).length})
              </button>
            ))}
          </div>
          {shown.length === 0 && (
            <p className="text-xs text-slate-500">
              {filter === "negative" ? "Không có khách nào được xác định đang âm ngân sách." : "Không có khách nào."}
              {filter === "negative" && filterTopup(rows, "problem").length > 0 && " Kiểm tra thêm tab Thiếu dữ liệu."}
            </p>
          )}
          <ul className="max-h-96 space-y-2 overflow-y-auto">
            {shown.map((row) => (
              <li key={row.customer_id}>
                <button type="button" aria-pressed={selectedId === row.customer_id} disabled={disabled}
                  onClick={() => onSelect(row.customer_id)}
                  className={`w-full rounded-lg border p-2 text-left text-xs ${selectedId === row.customer_id ? "border-blue-600 bg-blue-50" : "border-slate-200 bg-white"}`}>
                  <span className="flex flex-wrap items-center justify-between gap-2">
                    <strong>{row.customer_name} <span className="tabular-nums text-slate-500">(#{row.customer_id})</span></strong>
                    <span className={`pill ${row.connected ? "good" : "warn"}`}>{row.connected ? "Đã liên kết" : "Chưa liên kết"}</span>
                  </span>
                  <span className="mt-1 grid grid-cols-3 gap-2 tabular-nums">
                    <span><span className="block text-slate-500">Ngân sách Sheet</span>{formatBalanceVnd(row.sheet_balance)}</span>
                    <span>
                      <span className="block text-slate-500">Chi tiêu Meta hôm nay</span>
                      {formatBalanceVnd(row.today_meta_spend)}
                      {row.today_meta_fee !== null && <span className="block text-slate-500">+ phí {formatBalanceVnd(row.today_meta_fee)}</span>}
                    </span>
                    <span>
                      <span className="block text-slate-500">Còn lại thực tế</span>
                      <strong className={row.is_negative ? "text-red-700" : ""}>
                        {row.remaining_budget !== null && !row.complete ? "≤ " : ""}{formatBalanceVnd(row.remaining_budget)}
                      </strong>
                    </span>
                  </span>
                  {Number(row.sheet_recorded_today) > 0 && (
                    <span className="mt-1 block text-slate-500">Sheet đã ghi hôm nay: {formatBalanceVnd(row.sheet_recorded_today)} (không trừ lại)</span>
                  )}
                  {row.sheet_error && <span className="mt-1 block text-red-700">{row.sheet_error}</span>}
                  {row.meta_error && <span className="mt-1 block text-amber-700">{row.meta_error}</span>}
                  {row.warnings.map((warning) => <span key={warning} className="mt-1 block text-amber-700">{warning}</span>)}
                  {row.meta_synced_at && <span className="mt-1 block text-slate-500">Meta đồng bộ lúc {time(row.meta_synced_at)}</span>}
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
