"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { Modal } from "../admin-ui";
import { MonoIcon } from "../mono-icon";
import { moneyText, sumMoney } from "../../lib/admin-utils.mjs";
import type { CurrencyFilter, WorkspaceAudience, WorkspaceSettings } from "./types";

type Tone = "live" | "die" | "warn" | "idle";
export type AssetRow = {
  key: string;
  id: string;
  name: string;
  note?: string | null;
  source?: string | null;
  status: { label: string; tone: Tone; detail?: string | null };
  log: { label: string; lines: string[]; tone?: Tone };
  cells: Record<string, ReactNode>;
  spend?: { currency: string; amount: string | number };
};

type Column = { id: string; label: string; numeric?: boolean; currency?: boolean; billing?: boolean };
type TableTotals = { count: number; live: number; die: number; spendByCurrency?: Record<string, number> };
const countFormat = new Intl.NumberFormat("vi-VN");

export function AssetTable({ audience, rows, columns, settings, totals, selected, onSelect, notes, onSaveNote,
  currency, onCurrency, onHideCurrency, page, pages, onPage, busy, emptyMessage }: {
  audience: WorkspaceAudience;
  rows: AssetRow[];
  columns: Column[];
  settings: WorkspaceSettings;
  totals: TableTotals;
  selected: Set<string>;
  onSelect: (keys: Set<string>) => void;
  notes: Record<string, string>;
  onSaveNote?: (key: string, text: string) => void;
  currency?: CurrencyFilter;
  onCurrency?: (currency: CurrencyFilter) => void;
  onHideCurrency: () => void;
  page: number;
  pages: number;
  onPage: (page: number) => void;
  busy: boolean;
  emptyMessage: string;
}) {
  const allCheckbox = useRef<HTMLInputElement>(null);
  const [copyResult, setCopyResult] = useState<{ key: string; ok: boolean } | null>(null);
  const copyTimeout = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const [editing, setEditing] = useState<{ key: string; text: string } | null>(null);
  const [logRow, setLogRow] = useState<AssetRow | null>(null);
  const picked = rows.filter((row) => selected.has(row.key));
  const allSelected = picked.length > 0 && picked.length === rows.length;
  const showSource = audience === "staff" && settings.showSource;
  const visibleColumns = columns.filter((column) => !column.billing || (audience === "staff" && !settings.hideBilling));
  const editable = audience === "staff" && !!onSaveNote;
  const pickedSpends = new Map<string, (string | number)[]>();
  for (const row of picked) {
    if (!row.spend) continue;
    const values = pickedSpends.get(row.spend.currency) ?? [];
    values.push(row.spend.amount);
    pickedSpends.set(row.spend.currency, values);
  }

  useEffect(() => {
    if (allCheckbox.current) allCheckbox.current.indeterminate = picked.length > 0 && !allSelected;
  }, [picked.length, allSelected]);
  useEffect(() => () => clearTimeout(copyTimeout.current), []);

  async function copyId(row: AssetRow) {
    try {
      await navigator.clipboard.writeText(row.id);
      setCopyResult({ key: row.key, ok: true });
    } catch {
      setCopyResult({ key: row.key, ok: false });
    }
    clearTimeout(copyTimeout.current);
    copyTimeout.current = setTimeout(() => setCopyResult(null), 1600);
  }

  function toggle(rowKey: string) {
    const next = new Set(selected);
    if (next.has(rowKey)) next.delete(rowKey);
    else next.add(rowKey);
    onSelect(next);
  }

  return (
    <section className="ws-table-panel" data-compact={settings.compactRows} data-borders={settings.verticalBorders} aria-busy={busy}>
      <div className="ws-table-scroll" tabIndex={0} aria-label="Cuộn bảng tài sản">
        {busy ? <div className="ws-table-message" role="status">Đang tải dữ liệu…</div> : !rows.length ? (
          <div className="ws-table-message"><MonoIcon name="account" /><strong>Chưa có dữ liệu</strong><span>{emptyMessage}</span></div>
        ) : (
          <table className="ws-table" aria-label="Tài sản Workspace">
            <thead><tr>
              <th scope="col" className="ws-check-cell"><input type="checkbox" ref={allCheckbox} checked={allSelected}
                onChange={() => onSelect(allSelected ? new Set() : new Set(rows.map((row) => row.key)))} aria-label="Chọn tất cả hàng trên trang" /></th>
              <th scope="col">Trạng thái</th><th scope="col">Tài sản / ID</th>
              {visibleColumns.map((column) => <th scope="col" key={column.id} className={column.numeric ? "ws-numeric" : undefined}>{column.label}</th>)}
              {showSource && <th scope="col">VIA</th>}
              <th scope="col">Ghi chú</th><th scope="col">Tiến trình</th>
            </tr></thead>
            <tbody>{rows.map((row) => {
              const note = notes[row.key] ?? row.note ?? "";
              const save = () => {
                if (editing?.key === row.key) onSaveNote?.(row.key, editing.text.trim());
                setEditing(null);
              };
              const copied = copyResult?.key === row.key ? copyResult.ok : null;
              return (
                <tr key={row.key} data-selected={selected.has(row.key)}>
                  <td className="ws-check-cell"><input type="checkbox" checked={selected.has(row.key)} onChange={() => toggle(row.key)} aria-label={`Chọn ${row.name} (${row.id})`} /></td>
                  <td><span className="ws-status" data-tone={row.status.tone}>{row.status.label}</span>
                    {row.status.detail && <div className="ws-sub">{row.status.detail}</div>}</td>
                  <td><strong className="ws-asset-name">{row.name}</strong>
                    <div className="ws-asset-id"><span>{row.id}</span>
                      <button type="button" className="ws-icon ws-inline-icon" aria-label={`Sao chép ID ${row.id}`} title={copied ? "Đã sao chép" : "Sao chép ID"}
                        onClick={() => void copyId(row)}><MonoIcon name={copied ? "check" : "copy"} /></button>
                      {copied !== null && <span className="ws-sub" role="status">{copied ? "Đã chép" : "Không sao chép được"}</span>}
                    </div></td>
                  {visibleColumns.map((column) => <td key={column.id} className={column.numeric ? "ws-numeric" : undefined}>
                    {column.currency && settings.hideCurrency ? "••••" : row.cells[column.id] ?? "—"}
                  </td>)}
                  {showSource && <td>{row.source || "—"}</td>}
                  <td className="ws-note" onDoubleClick={editable ? () => setEditing({ key: row.key, text: note }) : undefined}>
                    {editing?.key === row.key ? <form className="ws-note-edit" onSubmit={(event) => { event.preventDefault(); save(); }}>
                      <input autoFocus type="text" aria-label={`Ghi chú ${row.name}`} value={editing.text} maxLength={400}
                        onChange={(event) => setEditing({ key: row.key, text: event.target.value })}
                        onKeyDown={(event) => { if (event.key === "Escape") setEditing(null); }} />
                      <button type="submit" className="ws-icon" aria-label="Lưu ghi chú"><MonoIcon name="check" /></button>
                      <button type="button" className="ws-icon" onClick={() => setEditing(null)} aria-label="Hủy sửa ghi chú"><MonoIcon name="close" /></button>
                    </form> : <div className="ws-note-text"><span title={note || undefined}>{note || "—"}</span>
                      {editable && <button type="button" className="ws-icon ws-inline-icon" title="Sửa ghi chú" aria-label={`Sửa ghi chú ${row.name}`}
                        onClick={() => setEditing({ key: row.key, text: note })}><MonoIcon name="edit" /></button>}
                    </div>}
                  </td>
                  <td><button type="button" className="ws-status ws-log-button" data-tone={row.log.tone || "idle"} onClick={() => setLogRow(row)}
                    aria-label={`Xem Log ${row.name}`}>{row.log.label}<MonoIcon name="chevron-right" /></button></td>
                </tr>
              );
            })}</tbody>
          </table>
        )}
      </div>
      <footer className="ws-table-footer">
        <div className="ws-totals">
          <span><b>TỔNG</b> {countFormat.format(totals.count)}</span>
          <span><b>CHỌN</b> {countFormat.format(picked.length)}</span>
          <span className="ws-live">Live {countFormat.format(totals.live)}</span>
          <span className="ws-die">Die {countFormat.format(totals.die)}</span>
          {!settings.hideCurrency && totals.spendByCurrency && Object.keys(totals.spendByCurrency).length > 0 && (
            <span aria-label="Tổng chi tiêu">Đã tiêu {Object.entries(totals.spendByCurrency).map(([unit, amount]) => moneyText(amount, unit)).join(" · ")}</span>
          )}
          {!settings.hideCurrency && pickedSpends.size > 0 && (
            <span aria-label="Chi tiêu dòng đã chọn">Đã tiêu (chọn) {[...pickedSpends].map(([unit, values]) => moneyText(sumMoney(values), unit)).join(" · ")}</span>
          )}
        </div>
        <div className="ws-footer-actions">
          {currency && onCurrency && <>
            <div className="ws-segments" role="group" aria-label="Lọc tiền tệ">
              {(["Mix", "VND", "USD"] as const).map((option) => <button key={option} type="button" aria-pressed={currency === option} onClick={() => onCurrency(option)}>{option}</button>)}
            </div>
            <button type="button" className="ws-button" aria-pressed={settings.hideCurrency} onClick={onHideCurrency}>{settings.hideCurrency ? "Hiện tiền tệ" : "Ẩn tiền tệ"}</button>
          </>}
          {pages > 1 && <nav className="ws-pager" aria-label="Phân trang tài sản">
            <button type="button" className="ws-icon" aria-label="Trang trước" onClick={() => onPage(page - 1)} disabled={page <= 1 || busy}><MonoIcon name="chevron-left" /></button>
            <span>{page}/{pages}</span>
            <button type="button" className="ws-icon" aria-label="Trang sau" onClick={() => onPage(page + 1)} disabled={page >= pages || busy}><MonoIcon name="chevron-right" /></button>
          </nav>}
        </div>
      </footer>
      {logRow && <Modal title={`Log · ${logRow.name}`} onClose={() => setLogRow(null)}>
        <div className="ws-log-body">
          <p className="ws-asset-id">{logRow.id} · {logRow.log.label}</p>
          <p>{logRow.log.lines[0] || "Chưa có log cho tài sản này."}</p>
          {logRow.log.lines.length > 1 && <details open={settings.expandedLog || undefined}>
            <summary>Chi tiết ({logRow.log.lines.length - 1})</summary>
            <ul>{logRow.log.lines.slice(1).map((line, index) => <li key={index}>{line}</li>)}</ul>
          </details>}
        </div>
      </Modal>}
    </section>
  );
}
