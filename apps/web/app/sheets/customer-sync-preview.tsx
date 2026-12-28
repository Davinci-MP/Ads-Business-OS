"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { Badge, Button, DataTable, Field, Input, Modal, Td, Th } from "../../components/ui/index";
import { postJson } from "../../lib/api";
import { filterByText } from "../../lib/compact-selection";
import {
  SYNC_FILTERS, SYNC_STATUS, filterSyncItems, initialSelection, isSelectable, sortSyncItems, syncConflictReason, syncDateBounds, syncDay, syncDiff, syncItemKey, syncPosition, syncSearchText, syncUsd, syncVnd,
  type SyncFilter, type SyncItem, type SyncPreview,
} from "../../lib/customer-sync-preview";

function Money({ vnd, usd }: { vnd: string | null; usd: string | null }) {
  const usdText = syncUsd(usd);
  return <><div className="whitespace-nowrap">{syncVnd(vnd)}</div>{usdText && <div className="whitespace-nowrap text-[12px] text-[var(--text-muted)]">{usdText}</div>}</>;
}

// Màn hẹp: bảng cuộn ngang trong khung, ghim ô tích và tên khách.
const PIN_CHECK = "!w-[44px] min-w-[44px] !px-0 max-lg:sticky max-lg:left-0 max-lg:z-[2] max-lg:bg-[var(--surface)] max-lg:!shadow-none";
const PIN_NAME = "min-w-[92px] max-lg:sticky max-lg:left-[44px] max-lg:z-[2] max-lg:max-w-[120px] max-lg:bg-[var(--surface)] max-lg:shadow-[1px_0_0_var(--border)]";

/** D-133 giai đoạn 1: chỉ xem trước đối chiếu Sheet khách → Sheet nội bộ. Lựa chọn chỉ nằm trên màn hình, chưa gửi đi đâu. */
export default function CustomerSyncPreview({ sourceId, period, onClose }: { sourceId: number; period: string; onClose: () => void }) {
  const [bounds] = useState(() => syncDateBounds(period));
  const [from, setFrom] = useState(bounds.initial);
  const [to, setTo] = useState(bounds.initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<SyncPreview | null>(null);
  const [filter, setFilter] = useState<SyncFilter>("ALL");
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  const badRange = !from || !to ? "Chọn đủ từ ngày và đến ngày." : from > to ? "Từ ngày phải trước hoặc bằng đến ngày." : null;
  const changeDate = (set: (value: string) => void) => (value: string) => { set(value); setResult(null); setError(null); };

  async function scan() {
    const controller = new AbortController();
    request.current = controller;
    setBusy(true); setError(null); setResult(null);
    try {
      const data = await postJson<SyncPreview>(`/sheet-report-sources/${sourceId}/sync-from-customer-sheets/preview`,
        { date_from: from, date_to: to }, { signal: controller.signal, detailedErrors: true });
      setResult(data); setSelected(initialSelection(data.items)); setFilter("ALL"); setQuery("");
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "Không quét được dữ liệu so sánh.");
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  function toggle(item: SyncItem) {
    const key = syncItemKey(item);
    setSelected((current) => { const next = new Set(current); if (!next.delete(key)) next.add(key); return next; });
  }

  const items = useMemo(() => sortSyncItems(result?.items ?? []), [result]);
  const matches = useMemo(() => filterByText(items, query, syncSearchText), [items, query]);
  const visible = filterSyncItems(matches, filter);
  const hiddenSelected = selected.size - visible.filter((item) => selected.has(syncItemKey(item))).length;
  const kpis = result ? [
    ["Thêm mới", result.summary.add], ["Lệch số tiền", result.summary.conflict], ["Đã khớp", result.summary.matched], ["Lỗi/bỏ qua", result.summary.skipped_error],
  ] as const : [];

  return (
    <Modal title="Xem trước đồng bộ từ Sheet khách → Nội bộ" size="xl" onClose={onClose}>
      <div className="grid min-w-0 gap-[16px]">
        <p className="m-0 rounded-[8px] border border-[var(--border)] bg-[var(--surface-2)] px-[12px] py-[10px] text-[13px]">
          <strong>Giai đoạn 1:</strong> chỉ xem trước đối chiếu — chưa ghi lên Sheet nội bộ.
        </p>
        <div className="grid grid-cols-2 items-start gap-[12px] sm:grid-cols-[1fr_1fr_auto]">
          <Field label="Từ ngày"><Input type="date" value={from} min={bounds.min} max={bounds.max} disabled={busy} onChange={(e) => changeDate(setFrom)(e.target.value)} /></Field>
          <Field label="Đến ngày"><Input type="date" value={to} min={bounds.min} max={bounds.max} disabled={busy} onChange={(e) => changeDate(setTo)(e.target.value)} /></Field>
          <Button variant="primary" className="col-span-2 sm:col-span-1 sm:mt-[24px]" disabled={busy || !!badRange} onClick={() => void scan()}>
            {busy ? "Đang quét…" : "Quét so sánh"}
          </Button>
        </div>
        {badRange && <p className="m-0 text-[13px] text-[var(--danger)]">{badRange}</p>}
        {error && <p role="alert" className="m-0 text-[13px] text-[var(--danger)]">{error}</p>}
        {busy && <p role="status" className="m-0 text-[13px] text-[var(--text-muted)]">Đang đọc Sheet khách và Sheet nội bộ. Có thể mất vài phút nếu nhiều khách.</p>}

        {result && <>
          <dl className="m-0 grid grid-cols-2 gap-[8px] sm:grid-cols-4" aria-label="Tóm tắt so sánh">
            {kpis.map(([label, value]) => (
              <div key={label} className="rounded-[8px] border border-[var(--border)] px-[12px] py-[8px]">
                <dt className="text-[12px] text-[var(--text-muted)]">{label}</dt>
                <dd className="m-0 text-[18px] font-bold tabular-nums">{value}</dd>
              </div>
            ))}
          </dl>
          <p className="m-0 text-[13px] text-[var(--text-muted)]">
            Đã kiểm tra {result.summary.customers_checked} khách.
            {result.summary.internal_only > 0 && ` ${result.summary.internal_only} dòng chỉ có bên Sheet nội bộ, không thuộc phạm vi đồng bộ.`}
          </p>
          <div className="flex flex-wrap items-center gap-[8px]">
          <div className="flex flex-wrap gap-[8px]" role="group" aria-label="Lọc theo trạng thái">
            {SYNC_FILTERS.map(([key, label]) => (
              <Button key={key} size="sm" variant={filter === key ? "primary" : "secondary"} aria-pressed={filter === key} onClick={() => setFilter(key)}>
                {label} ({filterSyncItems(matches, key).length})
              </Button>
            ))}
          </div>
          <div className="relative w-[240px] max-sm:w-full lg:ml-auto">
            <input type="text" inputMode="search" enterKeyHint="search" autoComplete="off" aria-label="Lọc tên khách hoặc ID TK" placeholder="Lọc tên khách / ID TK..."
              className="w-full !pr-[44px]" value={query} onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Escape" && query) { e.preventDefault(); setQuery(""); } }} />
            {query && (
              <button type="button" aria-label="Xóa bộ lọc" title="Xóa bộ lọc" onClick={() => setQuery("")}
                className="absolute inset-y-0 right-0 w-[44px] !min-h-0 !p-0 !border-0 !bg-transparent !shadow-none text-[18px] leading-none !text-[var(--text-muted)] hover:!text-[var(--text)]">×</button>
            )}
          </div>
          </div>
          {visible.length === 0 ? <p className="m-0 py-[16px] text-center text-[13px] text-[var(--text-muted)]">Không có dòng nào.</p> : (
            <DataTable className="lg:max-xl:[&_td]:!px-[8px] lg:max-xl:[&_th]:!px-[8px] max-lg:[&>table]:!min-w-[1120px]">
              <thead><tr>
                <Th className={`${PIN_CHECK} max-lg:!bg-[var(--surface-2)]`}><span className="sr-only">Chọn</span></Th><Th className={`${PIN_NAME} max-lg:!bg-[var(--surface-2)]`}>Khách</Th>
                <Th>Ngày</Th><Th>TKQC</Th><Th>Trạng thái</Th><Th num>Sheet khách</Th><Th num>Nội bộ</Th><Th num>Chênh lệch</Th><Th>Ghi chú / Vị trí</Th>
              </tr></thead>
              <tbody>
                {visible.map((item, index) => {
                  const status = SYNC_STATUS[item.status];
                  const reason = syncConflictReason(item), position = syncPosition(item);
                  return (
                    <tr key={`${syncItemKey(item)}|${index}`}>
                      <Td className={PIN_CHECK}>
                        {isSelectable(item) && <label className="flex min-h-[44px] items-center justify-center lg:min-h-[32px]">
                          <input type="checkbox" checked={selected.has(syncItemKey(item))} onChange={() => toggle(item)}
                            aria-label={`Chọn ${item.name} ngày ${syncDay(item.date)} TK ${item.ad_account_id}`} />
                        </label>}
                      </Td>
                      <Td className={`${PIN_NAME} font-semibold [overflow-wrap:anywhere]`}>{item.name}
                        {item.warning && <div className="mt-[4px] lg:hidden"><Badge tone="warning" title={item.warning}>Chênh</Badge></div>}</Td>
                      <Td className="whitespace-nowrap font-semibold tabular-nums">{syncDay(item.date)}</Td>
                      <Td className="tabular-nums">
                        {item.account_name && <div className="max-w-[180px] [overflow-wrap:anywhere]">{item.account_name}</div>}
                        <div className={`whitespace-nowrap ${item.account_name ? "text-[12px] text-[var(--text-muted)]" : ""}`}>{item.ad_account_id ?? "—"}</div>
                      </Td>
                      <Td><Badge tone={status.tone}>{status.text}</Badge></Td>
                      <Td num><Money vnd={item.customer_vnd} usd={item.customer_usd} /></Td>
                      <Td num><Money vnd={item.internal_vnd} usd={item.internal_usd} /></Td>
                      <Td num className={`whitespace-nowrap ${item.status === "CONFLICT" ? "bg-[var(--warning-soft)] font-bold text-[var(--danger)]" : ""}`}>{syncDiff(item.diff_vnd)}</Td>
                      <Td className="text-[12px] [overflow-wrap:anywhere]">
                        {item.warning && <div className="mb-[4px] rounded-[6px] bg-[var(--warning-soft)] px-[8px] py-[4px] font-semibold text-[var(--warning)]">⚠ {item.warning}</div>}
                        {(reason || item.message) && <div>{[reason, item.message].filter(Boolean).join(". ")}</div>}
                        {position && <div className="text-[var(--text-muted)]">{position}</div>}
                      </Td>
                    </tr>
                  );
                })}
              </tbody>
            </DataTable>
          )}
          <p className="m-0 text-[13px]" aria-live="polite">Đang tích {selected.size} dòng{hiddenSelected > 0 && ` (${hiddenSelected} dòng đang bị bộ lọc ẩn)`}. Lựa chọn này chưa được lưu và chưa ghi lên Sheet nội bộ.</p>
        </>}
      </div>
    </Modal>
  );
}
