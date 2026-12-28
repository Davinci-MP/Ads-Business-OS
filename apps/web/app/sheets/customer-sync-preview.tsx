"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { Badge, Button, DataTable, Field, Input, Modal, Td, Th } from "../../components/ui/index";
import { postJson } from "../../lib/api";
import { filterByText } from "../../lib/compact-selection";
import {
  SYNC_FILTERS, SYNC_STATUS, filterSyncItems, isSelectable, sortSyncItems, syncConflictReason, syncCustomers, syncExecuteBody, syncSelection, syncDateBounds, syncDay, syncDiff, syncItemKey, syncPosition, syncSearchText, syncSelectAll, syncUsd, syncVnd,
  type SyncExecuteResult, type SyncFilter, type SyncItem, type SyncPreview,
} from "../../lib/customer-sync-preview";

function Money({ vnd, usd }: { vnd: string | null; usd: string | null }) {
  const usdText = syncUsd(usd);
  return <><div className="whitespace-nowrap">{syncVnd(vnd)}</div>{usdText && <div className="whitespace-nowrap text-[12px] text-[var(--text-muted)]">{usdText}</div>}</>;
}

// Màn hẹp: bảng cuộn ngang trong khung, ghim ô tích và tên khách.
const PIN_CHECK = "!w-[44px] min-w-[44px] !px-0 max-lg:sticky max-lg:left-0 max-lg:z-[2] max-lg:bg-[var(--surface)] max-lg:!shadow-none";
const PIN_NAME = "min-w-[92px] max-lg:sticky max-lg:left-[44px] max-lg:z-[2] max-lg:max-w-[120px] max-lg:bg-[var(--surface)] max-lg:shadow-[1px_0_0_var(--border)]";

/** D-133: đối chiếu Sheet khách → Sheet nội bộ, Admin chọn dòng rồi xác nhận mới ghi. Backend khóa ghi bằng biến môi trường. */
export default function CustomerSyncPreview({ sourceId, period, onClose }: { sourceId: number; period: string; onClose: () => void }) {
  const [bounds] = useState(() => syncDateBounds(period));
  const [from, setFrom] = useState(bounds.initial);
  const [to, setTo] = useState(bounds.initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<SyncPreview | null>(null);
  const [filter, setFilter] = useState<SyncFilter>("TODO");
  const [customer, setCustomer] = useState("");  // customer_id; "" = tất cả
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [confirming, setConfirming] = useState(false);
  const [writing, setWriting] = useState(false);
  const [written, setWritten] = useState<SyncExecuteResult | null>(null);
  const writeLock = useRef(false);  // chặn bấm đúp trước khi React kịp vẽ lại
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  const badRange = !from || !to ? "Chọn đủ từ ngày và đến ngày." : from > to ? "Từ ngày phải trước hoặc bằng đến ngày." : null;
  const changeDate = (set: (value: string) => void) => (value: string) => { set(value); setResult(null); setError(null); setWritten(null); };

  async function scan() {
    const controller = new AbortController();
    request.current = controller;
    setBusy(true); setError(null); setResult(null);
    try {
      const data = await postJson<SyncPreview>(`/sheet-report-sources/${sourceId}/sync-from-customer-sheets/preview`,
        { date_from: from, date_to: to }, { signal: controller.signal, detailedErrors: true });
      setResult(data); setSelected(new Set()); setFilter("TODO"); setCustomer(""); setQuery("");
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "Không quét được dữ liệu so sánh.");
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  async function write() {
    if (!result || writeLock.current) return;
    writeLock.current = true;
    setWriting(true); setError(null); setWritten(null);
    let failure: string | null = null;
    try {
      setWritten(await postJson<SyncExecuteResult>(`/sheet-report-sources/${sourceId}/sync-from-customer-sheets/execute`,
        syncExecuteBody(result, chosen.items), { detailedErrors: true }));
    } catch (e) {
      failure = `${e instanceof Error ? e.message : "Không nhận được kết quả ghi."} Hãy quét lại để kiểm tra trước khi ghi tiếp.`;
    }
    writeLock.current = false;
    setWriting(false); setConfirming(false);
    if (failure) { setResult(null); setError(failure); } else await scan();
  }

  function toggle(item: SyncItem) {
    const key = syncItemKey(item);
    setSelected((current) => { const next = new Set(current); if (!next.delete(key)) next.add(key); return next; });
  }

  const items = useMemo(() => sortSyncItems(result?.items ?? []), [result]);
  const customers = useMemo(() => syncCustomers(items), [items]);
  const matches = useMemo(() => filterByText(customer ? items.filter((item) => String(item.customer_id) === customer) : items, query, syncSearchText), [items, customer, query]);
  const visible = filterSyncItems(matches, filter);
  const all = syncSelectAll(visible, selected);
  const skippedNote = all.skipped > 0 ? `“Chọn tất cả” bỏ qua ${all.skipped} dòng của khách theo dõi Chênh, hãy tự tích từng dòng.` : null;
  const chosen = useMemo(() => syncSelection(items, selected), [items, selected]);
  const hiddenSelected = chosen.items.length - visible.filter((item) => selected.has(syncItemKey(item))).length;
  const kpis = result ? [
    ["Thêm mới", result.summary.add], ["Lệch số tiền", result.summary.conflict], ["Đã khớp", result.summary.matched], ["Lỗi/bỏ qua", result.summary.skipped_error],
  ] as const : [];

  return (
    <Modal title="Xem trước đồng bộ từ Sheet khách → Nội bộ" size="xl" onClose={() => { if (!writing) onClose(); }}>
      <div className="grid min-w-0 gap-[16px]">
        <p className="m-0 rounded-[8px] border border-[var(--border)] bg-[var(--surface-2)] px-[12px] py-[10px] text-[13px]">
          Quét chỉ đọc hai Sheet. Sheet nội bộ chỉ thay đổi khi bạn tích dòng, bấm <strong>Ghi vào Sheet nội bộ</strong> và xác nhận.
        </p>
        <div className="grid grid-cols-2 items-start gap-[12px] sm:grid-cols-[1fr_1fr_auto]">
          <Field label="Từ ngày"><Input type="date" value={from} min={bounds.min} max={bounds.max} disabled={busy} onChange={(e) => changeDate(setFrom)(e.target.value)} /></Field>
          <Field label="Đến ngày"><Input type="date" value={to} min={bounds.min} max={bounds.max} disabled={busy} onChange={(e) => changeDate(setTo)(e.target.value)} /></Field>
          <Button variant="primary" className="col-span-2 sm:col-span-1 sm:mt-[24px]" disabled={busy || !!badRange} onClick={() => { setWritten(null); void scan(); }}>
            {busy ? "Đang quét…" : "Quét so sánh"}
          </Button>
        </div>
        {badRange && <p className="m-0 text-[13px] text-[var(--danger)]">{badRange}</p>}
        {error && <p role="alert" className="m-0 text-[13px] text-[var(--danger)]">{error}</p>}
        {busy && <p role="status" className="m-0 text-[13px] text-[var(--text-muted)]">Đang đọc Sheet khách và Sheet nội bộ. Có thể mất vài phút nếu nhiều khách.</p>}

        {written && (
          <div role="status" className="rounded-[8px] border border-[var(--border)] bg-[var(--surface-2)] px-[12px] py-[10px] text-[13px]">
            <strong>Kết quả ghi:</strong> thêm {written.summary.added} dòng, cập nhật {written.summary.updated}, bỏ qua {written.summary.skipped}, lỗi {written.summary.failed}, chưa rõ kết quả {written.summary.unknown}.
            {written.results.some((row) => row.message) && (
              <ul className="m-0 mt-[6px] max-h-[160px] overflow-y-auto pl-[18px]">
                {written.results.filter((row) => row.message).map((row) => (
                  <li key={`${row.customer_id}|${row.date}|${row.ad_account_id}`} className="[overflow-wrap:anywhere]">{row.name ?? "Khách"} · {syncDay(row.date)} · {row.ad_account_id}: {row.message}</li>
                ))}
              </ul>
            )}
          </div>
        )}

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
            {result.summary.internal_only > 0 && ` ${result.summary.internal_only} dòng chỉ có bên Sheet nội bộ. Ngày có dòng như vậy sẽ không thêm dòng mới cho khách đó.`}
          </p>
          <div className="flex flex-wrap items-center gap-[8px]">
          <div className="flex flex-wrap gap-[8px]" role="group" aria-label="Lọc theo trạng thái">
            {SYNC_FILTERS.map(([key, label]) => (
              <Button key={key} size="sm" variant={filter === key ? "primary" : "secondary"} aria-pressed={filter === key} onClick={() => setFilter(key)}>
                {label} ({filterSyncItems(matches, key).length})
              </Button>
            ))}
          </div>
          <select aria-label="Lọc theo khách" value={customer} onChange={(e) => setCustomer(e.target.value)} className="!w-[200px] max-sm:!w-full lg:ml-auto">
            <option value="">Tất cả khách ({filterSyncItems(items, "TODO").length})</option>
            {customers.map(({ id, name, count }) => <option key={id} value={id}>{name} ({count})</option>)}
          </select>
          <div className="relative w-[240px] max-sm:w-full">
            <input type="text" inputMode="search" enterKeyHint="search" autoComplete="off" aria-label="Lọc tên khách hoặc ID TK" placeholder="Lọc tên khách / ID TK..."
              className="w-full !pr-[44px]" value={query} onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Escape" && query) { e.preventDefault(); setQuery(""); } }} />
            {query && (
              <button type="button" aria-label="Xóa bộ lọc" title="Xóa bộ lọc" onClick={() => setQuery("")}
                className="absolute inset-y-0 right-0 w-[44px] !min-h-0 !p-0 !border-0 !bg-transparent !shadow-none text-[18px] leading-none !text-[var(--text-muted)] hover:!text-[var(--text)]">×</button>
            )}
          </div>
          </div>
          {skippedNote && <p className="m-0 text-[12px] text-[var(--warning)]">{skippedNote}</p>}
          {visible.length === 0 ? <p className="m-0 py-[16px] text-center text-[13px] text-[var(--text-muted)]">{matches.some((item) => item.status !== "MATCHED") || query || customer ? "Không có dòng nào." : "Không có dòng cần xử lý."}</p> : (
            <DataTable className="lg:max-xl:[&_td]:!px-[8px] lg:max-xl:[&_th]:!px-[8px] max-lg:[&>table]:!min-w-[1120px]">
              <thead><tr>
                <Th className={`${PIN_CHECK} max-lg:!bg-[var(--surface-2)]`}>
                  <label className="flex min-h-[44px] items-center justify-center lg:min-h-[32px]" title={skippedNote ?? "Chọn tất cả dòng đang hiển thị"}>
                    <input type="checkbox" aria-label="Chọn tất cả dòng đang hiển thị" checked={all.checked} disabled={all.disabled}
                      ref={(box) => { if (box) box.indeterminate = all.indeterminate; }} onChange={() => setSelected(all.next)} />
                  </label>
                </Th><Th className={`${PIN_NAME} max-lg:!bg-[var(--surface-2)]`}>Khách</Th>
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
                        {item.blocked && <div className="mb-[4px] font-semibold text-[var(--danger)]">Không ghi tự động: {item.blocked}</div>}
                        {(reason || item.message) && <div>{[reason, item.message].filter(Boolean).join(". ")}</div>}
                        {position && <div className="text-[var(--text-muted)]">{position}</div>}
                      </Td>
                    </tr>
                  );
                })}
              </tbody>
            </DataTable>
          )}
          <div className="flex flex-wrap items-center justify-between gap-[12px]">
            <p className="m-0 text-[13px]" aria-live="polite">Đang tích {chosen.items.length} dòng{hiddenSelected > 0 && ` (${hiddenSelected} dòng đang bị bộ lọc ẩn)`}.
              {!result.writes_enabled && " Ghi thật đang tắt trên máy chủ nên chỉ xem trước được."}</p>
            <Button variant="primary" className="max-sm:w-full" disabled={busy || !result.writes_enabled || chosen.items.length === 0} onClick={() => setConfirming(true)}>Ghi vào Sheet nội bộ</Button>
          </div>
        </>}
      </div>
      {confirming && (
        <Modal title="Xác nhận ghi vào Sheet nội bộ" size="sm" onClose={() => { if (!writing) setConfirming(false); }}>
          <div className="grid gap-[12px] text-[13px]">
            <dl className="m-0 grid grid-cols-[1fr_auto] gap-x-[12px] gap-y-[6px]">
              <dt>Thêm mới</dt><dd className="m-0 text-right font-bold tabular-nums">{chosen.add} dòng</dd>
              <dt>Cập nhật dòng lệch</dt><dd className="m-0 text-right font-bold tabular-nums">{chosen.conflict} dòng</dd>
              <dt>Số khách</dt><dd className="m-0 text-right font-bold tabular-nums">{chosen.customers}</dd>
              <dt>Khoảng ngày</dt><dd className="m-0 text-right font-bold tabular-nums">{syncDay(from)} – {syncDay(to)}</dd>
            </dl>
            {chosen.conflict > 0 && <p className="m-0">Dòng lệch sẽ lấy số của Sheet khách thay cho số đang có trên Sheet nội bộ.</p>}
            {hiddenSelected > 0 && <p className="m-0">Trong đó có {hiddenSelected} dòng đang bị bộ lọc ẩn.</p>}
            {chosen.warned.length > 0 && (
              <p className="m-0 rounded-[6px] bg-[var(--warning-soft)] px-[8px] py-[6px] font-semibold text-[var(--warning)] [overflow-wrap:anywhere]">⚠ Đang chọn khách có theo dõi Chênh O:P: {chosen.warned.join(", ")}. Kiểm tra lại trước khi ghi.</p>
            )}
            {writing && <p role="status" className="m-0 text-[var(--text-muted)]">Đang ghi từng tab, đừng đóng trang.</p>}
            <div className="flex justify-end gap-[8px]">
              <Button disabled={writing} onClick={() => setConfirming(false)}>Hủy</Button>
              <Button variant="primary" disabled={writing} onClick={() => void write()}>{writing ? "Đang ghi…" : `Ghi ${chosen.items.length} dòng`}</Button>
            </div>
          </div>
        </Modal>
      )}
    </Modal>
  );
}
