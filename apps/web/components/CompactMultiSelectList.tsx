"use client";

import { useId, useState } from "react";
import { filterSelectOptions, selectAllVisible, type CompactSelectOption } from "../lib/compact-selection";

export function CompactMultiSelectList({ label, options, selectedIds, onChange, noun = "khách hàng", disabled = false, single = false }: {
  label: string;
  options: CompactSelectOption[];
  selectedIds: number[];
  onChange: (ids: number[]) => void;
  noun?: string;
  disabled?: boolean;
  single?: boolean;
}) {
  const id = useId();
  const [query, setQuery] = useState("");
  const visible = filterSelectOptions(options, query);
  return <fieldset className="compact-multi-select min-w-0" disabled={disabled}>
    <legend id={`${id}-label`} className="mb-1.5 text-xs font-semibold">{label}</legend>
    <details className="rounded-xl border border-slate-200 bg-white text-slate-900">
      <summary className="flex cursor-pointer list-none items-center justify-between gap-3 px-3 py-2.5 text-xs">
        <span className="tabular-nums">{single ? options.find((option) => option.id === selectedIds[0])?.name ?? `Chọn ${noun}…` : `Đã chọn ${selectedIds.length} ${noun}`}</span><span aria-hidden="true">▾</span>
      </summary>
      <div className="border-t border-slate-200 p-2">
        <input type="search" name={`${id}-search`} autoComplete="off" aria-label={`Tìm ${label.toLowerCase()}`}
          placeholder="Tìm theo tên hoặc mã…" value={query} onChange={(event) => setQuery(event.target.value)} className="mb-2 w-full" />
        {!single && <div className="mb-2 flex flex-wrap gap-2">
          <button type="button" className="btn" disabled={disabled || !visible.length} onClick={() => onChange(selectAllVisible(selectedIds, visible))}>Chọn tất cả{query ? " đang lọc" : ""}</button>
          <button type="button" className="btn" disabled={disabled || !selectedIds.length} onClick={() => onChange([])}>Bỏ chọn</button>
        </div>}
        <div className="max-h-44 overflow-y-auto" role="group" aria-labelledby={`${id}-label`}>
          {visible.map((option) => <label key={option.id} className="compact-select-option">
            <input type={single ? "radio" : "checkbox"} name={single ? `${id}-choice` : undefined} checked={selectedIds.includes(option.id)}
              onChange={(event) => onChange(single ? [option.id] : event.target.checked
                ? [...selectedIds, option.id] : selectedIds.filter((selected) => selected !== option.id))} />
            <span className="min-w-0"><span className="block break-words">{option.name}</span><small className="block text-slate-500"><span className="tabular-nums">#{option.id}</span>{option.description ? ` · ${option.description}` : ""}</small></span>
          </label>)}
          {!visible.length && <p className="p-2 text-xs text-slate-500">Không có kết quả.</p>}
        </div>
      </div>
    </details>
  </fieldset>;
}
