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
const avatarTones = ["orange", "blue", "purple", "emerald", "rose", "sky"];

type SavedColPrefs = { order: string[]; hidden: string[] };

export function AssetTable({ audience, rows, columns, settings, totals, selected, onSelect, notes, onSaveNote,
  currency, onCurrency, onHideCurrency, page, pages, onPage, busy, emptyMessage, accountTable = false,
  columnOrderStorageKey }: {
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
  accountTable?: boolean;
  columnOrderStorageKey?: string;
}) {
  const allCheckbox = useRef<HTMLInputElement>(null);
  const [copyResult, setCopyResult] = useState<{ key: string; ok: boolean } | null>(null);
  const copyTimeout = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const [editing, setEditing] = useState<{ key: string; text: string } | null>(null);
  const [logRow, setLogRow] = useState<AssetRow | null>(null);
  const [dragColId, setDragColId] = useState<string | null>(null);
  const defaultOrder = columns.map((c) => c.id);
  const [colPrefs, setColPrefs] = useState<SavedColPrefs>(() => {
    if (typeof window === "undefined" || !columnOrderStorageKey) {
      return { order: defaultOrder, hidden: [] };
    }
    try {
      const raw = window.localStorage.getItem(columnOrderStorageKey);
      if (!raw) return { order: defaultOrder, hidden: [] };
      const parsed = JSON.parse(raw) as Partial<SavedColPrefs>;
      const validOrder = Array.isArray(parsed.order) ? parsed.order.filter((id) => defaultOrder.includes(id)) : [];
      const missing = defaultOrder.filter((id) => !validOrder.includes(id));
      const hidden = Array.isArray(parsed.hidden) ? parsed.hidden.filter((id) => defaultOrder.includes(id)) : [];
      return { order: [...validOrder, ...missing], hidden };
    } catch {
      return { order: defaultOrder, hidden: [] };
    }
  });

  const savePrefs = (next: SavedColPrefs) => {
    setColPrefs(next);
    if (columnOrderStorageKey) {
      try {
        window.localStorage.setItem(columnOrderStorageKey, JSON.stringify(next));
      } catch {
        // ignore storage quota errors
      }
    }
  };

  const picked = rows.filter((row) => selected.has(row.key));
  const allSelected = picked.length > 0 && picked.length === rows.length;
  const showSource = audience === "staff" && settings.showSource;
  const allowedMap = new Map(
    columns
      .filter((column) => !column.billing || (audience === "staff" && !settings.hideBilling))
      .map((c) => [c.id, c])
  );
  const orderedAllowedColumns = (columnOrderStorageKey ? colPrefs.order : defaultOrder)
    .map((id) => allowedMap.get(id))
    .filter((c): c is Column => Boolean(c));
  const visibleColumns = orderedAllowedColumns.filter(
    (c) => !columnOrderStorageKey || !colPrefs.hidden.includes(c.id)
  );
  const moveColumn = (colId: string, delta: -1 | 1) => {
    const order = [...colPrefs.order];
    const idx = order.indexOf(colId);
    const nextIdx = idx + delta;
    if (idx < 0 || nextIdx < 0 || nextIdx >= order.length) return;
    [order[idx], order[nextIdx]] = [order[nextIdx], order[idx]];
    savePrefs({ ...colPrefs, order });
  };
  const reorderColumn = (fromId: string, toId: string) => {
    if (fromId === toId) return;
    const order = [...colPrefs.order];
    const fromIdx = order.indexOf(fromId);
    const toIdx = order.indexOf(toId);
    if (fromIdx < 0 || toIdx < 0) return;
    order.splice(fromIdx, 1);
    order.splice(toIdx, 0, fromId);
    savePrefs({ ...colPrefs, order });
  };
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
      {(columnOrderStorageKey || accountTable) && orderedAllowedColumns.length > 0 && <div className="ws-table-tools">
        <details className="ws-column-menu">
          <summary className="ws-button"><MonoIcon name="filter" /> Cột hiển thị ({visibleColumns.length}/{orderedAllowedColumns.length}) <MonoIcon name="chevron-down" /></summary>
          <div style={{ minWidth: 260, maxHeight: 320, overflowY: "auto" }}>
            {columnOrderStorageKey && (
              <div className="mb-1.5 flex items-center justify-between border-b border-slate-200 pb-1.5 text-[11px]">
                <span className="text-slate-500">Kéo tiêu đề cột hoặc bấm ◀ ▶</span>
                <button
                  type="button"
                  className="ws-button"
                  style={{ padding: "1px 6px", fontSize: 11 }}
                  onClick={() => savePrefs({ order: defaultOrder, hidden: [] })}
                >
                  Đặt lại mặc định
                </button>
              </div>
            )}
            {orderedAllowedColumns.map((column) => {
              const isVisible = !colPrefs.hidden.includes(column.id);
              return (
                <div key={column.id} className="flex items-center justify-between gap-2 py-0.5">
                  <label className="flex flex-1 cursor-pointer items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={isVisible}
                      onChange={(event) => {
                        const checked = event.target.checked;
                        const hidden = checked
                          ? colPrefs.hidden.filter((id) => id !== column.id)
                          : [...colPrefs.hidden, column.id];
                        savePrefs({ ...colPrefs, hidden });
                      }}
                    />
                    <span>{column.label}</span>
                  </label>
                  {columnOrderStorageKey && (
                    <span className="inline-flex gap-0.5">
                      <button type="button" className="ws-icon" style={{ width: 20, height: 20 }} title="Sang trái" onClick={() => moveColumn(column.id, -1)}>◀</button>
                      <button type="button" className="ws-icon" style={{ width: 20, height: 20 }} title="Sang phải" onClick={() => moveColumn(column.id, 1)}>▶</button>
                    </span>
                  )}
                </div>
              );
            })}
          </div>
        </details>
      </div>}
      <div className="ws-table-scroll overflow-x-auto" tabIndex={0} aria-label="Cuộn bảng tài sản">
        {busy ? <div className="ws-table-message" role="status">Đang tải dữ liệu…</div> : !rows.length ? (
          <div className="ws-table-message"><MonoIcon name="account" /><strong>Chưa có dữ liệu</strong><span>{emptyMessage}</span></div>
        ) : (
          <table className="ws-table" aria-label="Tài sản Workspace">
            <thead><tr>
              <th scope="col" className="ws-check-cell"><input type="checkbox" ref={allCheckbox} checked={allSelected}
                onChange={() => onSelect(allSelected ? new Set() : new Set(rows.map((row) => row.key)))} aria-label="Chọn tất cả hàng trên trang" /></th>
              <th scope="col">Trạng thái</th><th scope="col">{accountTable ? "Tài khoản" : "Tài sản / ID"}</th>
              <th scope="col">Ghi chú</th>
              {visibleColumns.map((column) => (
                <th
                  scope="col"
                  key={column.id}
                  draggable={Boolean(columnOrderStorageKey)}
                  onDragStart={columnOrderStorageKey ? () => setDragColId(column.id) : undefined}
                  onDragOver={columnOrderStorageKey ? (e) => e.preventDefault() : undefined}
                  onDrop={columnOrderStorageKey ? () => { if (dragColId) reorderColumn(dragColId, column.id); setDragColId(null); } : undefined}
                  title={columnOrderStorageKey ? "Kéo thả trái/phải để đổi thứ tự cột" : undefined}
                  className={column.numeric ? "ws-numeric" : undefined}
                  style={columnOrderStorageKey ? { cursor: "grab" } : undefined}
                >
                  {column.label}
                </th>
              ))}
              {showSource && <th scope="col">VIA</th>}
              <th scope="col" className={accountTable ? "ws-progress-cell" : undefined}>Tiến trình</th>
            </tr></thead>
            <tbody>{rows.map((row) => {
              const note = notes[row.key] ?? row.note ?? "";
              const save = () => {
                if (editing?.key === row.key) onSaveNote?.(row.key, editing.text.trim());
                setEditing(null);
              };
              const copied = copyResult?.key === row.key ? copyResult.ok : null;
              const initial = Array.from(row.name.trim())[0]?.toLocaleUpperCase("vi") || "?";
              return (
                <tr key={row.key} data-selected={selected.has(row.key)}>
                  <td className="ws-check-cell"><input type="checkbox" checked={selected.has(row.key)} onChange={() => toggle(row.key)} aria-label={`Chọn ${row.name} (${row.id})`} /></td>
                  <td><span className="ws-status" data-tone={row.status.tone}>{row.status.label}</span>
                    {row.status.detail && <div className="ws-sub">{row.status.detail}</div>}</td>
                  <td><div className="ws-asset-cell">
                    <span className="ws-asset-avatar" data-tone={avatarTones[(initial.codePointAt(0) ?? 0) % avatarTones.length]} aria-hidden="true">{initial}</span>
                    <div><strong className="ws-asset-name" title={row.name}>{row.name}</strong>
                    <div className="ws-asset-id"><span>{row.id}</span>
                      <button type="button" className="ws-icon ws-inline-icon" aria-label={`Sao chép ID ${row.id}`} title={copied ? "Đã sao chép" : "Sao chép ID"}
                        onClick={() => void copyId(row)}><MonoIcon name={copied ? "check" : "copy"} /></button>
                      {copied !== null && <span className="ws-sub" role="status">{copied ? "Đã chép" : "Không sao chép được"}</span>}
                    </div></div></div></td>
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
                  {visibleColumns.map((column) => <td key={column.id} className={column.numeric ? "ws-numeric" : column.id === "type" ? "ws-account-type" : undefined}
                    title={typeof row.cells[column.id] === "string" && !column.currency ? String(row.cells[column.id]) : undefined}>
                    {column.currency && settings.hideCurrency ? "••••" : row.cells[column.id] ?? "—"}
                  </td>)}
                  {showSource && <td className="ws-account-type" title={row.source || undefined}>{row.source || "—"}</td>}
                  <td className={accountTable ? "ws-progress-cell" : undefined}><div className="ws-progress">
                    <span className="ws-status" data-tone={row.log.tone || "idle"}>{accountTable && row.log.tone === "live" ? "READY" : row.log.label}</span>
                    <button type="button" className="ws-icon ws-inline-icon" onClick={() => setLogRow(row)} title="Xem Log"
                      aria-label={`Xem Log ${row.name}`}><MonoIcon name="menu" /></button>
                  </div></td>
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
          {currency && onCurrency && <>
            <select value={currency} onChange={(event) => onCurrency(event.target.value as CurrencyFilter)} aria-label="Lọc tiền tệ">
              {(["Mix", "VND", "USD"] as const).map((option) => <option key={option}>{option}</option>)}
            </select>
            <button type="button" className="ws-button" aria-pressed={settings.hideCurrency} onClick={onHideCurrency}>{settings.hideCurrency ? "Hiện tiền tệ" : "Ẩn tiền tệ"}</button>
          </>}
          {!settings.hideCurrency && totals.spendByCurrency && Object.keys(totals.spendByCurrency).length > 0 && (
            <span aria-label="Tổng chi tiêu">Đã tiêu {Object.entries(totals.spendByCurrency).map(([unit, amount]) => moneyText(amount, unit)).join(" · ")}</span>
          )}
          {!settings.hideCurrency && pickedSpends.size > 0 && (
            <span aria-label="Chi tiêu dòng đã chọn">Đã tiêu (chọn) {[...pickedSpends].map(([unit, values]) => moneyText(sumMoney(values), unit)).join(" · ")}</span>
          )}
        </div>
        <div className="ws-footer-actions">
          {pages > 1 && <nav className="ws-pager" aria-label="Phân trang tài sản">
            <button type="button" className="ws-icon" aria-label="Trang trước" onClick={() => onPage(page - 1)} disabled={page <= 1 || busy}><MonoIcon name="chevron-left" /></button>
            <span>{page}/{pages}</span>
            <button type="button" className="ws-icon" aria-label="Trang sau" onClick={() => onPage(page + 1)} disabled={page >= pages || busy}><MonoIcon name="chevron-right" /></button>
          </nav>}
          <span className="ws-live bg-emerald-100 text-emerald-700 font-bold rounded-full">Live / Hoạt động: {countFormat.format(totals.live)}</span>
          <span className="ws-die bg-rose-100 text-rose-700 font-bold rounded-full">Die / Khác: {countFormat.format(accountTable ? Math.max(totals.die, totals.count - totals.live) : totals.die)}</span>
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
