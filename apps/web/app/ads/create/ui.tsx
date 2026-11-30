"use client";

import { useState } from "react";
import { BudgetType, Media, formatMoney } from "./model";

export function Card({ title, hint, right, children, id }: { title: string; hint?: string; right?: React.ReactNode; children?: React.ReactNode; id?: string }) {
  return (
    <div className="amc-card" id={id}>
      <div className="amc-card-head">
        <h3>{title}</h3>
        {hint && <code className="amc-hint">{hint}</code>}
        {right && <div className="amc-card-right">{right}</div>}
      </div>
      {children}
    </div>
  );
}

export function Field({ label, hint, children, help }: { label: React.ReactNode; hint?: string; children: React.ReactNode; help?: React.ReactNode }) {
  return (
    <div className="amc-field" role="group" aria-label={typeof label === "string" ? label : undefined}>
      <div className="amc-label">{label}{hint && <code className="amc-hint">{hint}</code>}</div>
      {children}
      {help && <small className="amc-help block">{help}</small>}
    </div>
  );
}

export function Toggle({ on, onChange, label }: { on: boolean; onChange: (v: boolean) => void; label?: string }) {
  return <button type="button" role="switch" aria-checked={on} aria-label={label} className={`amc-toggle ${on ? "on" : ""}`} onClick={() => onChange(!on)}><span /></button>;
}

export function MoneyInput({ value, currency, onChange, placeholder }: { value: string; currency: string; onChange: (v: string) => void; placeholder?: string }) {
  return (
    <div className="amc-money">
      <input className="amc-input" inputMode="decimal" value={value} placeholder={placeholder ?? "0"} onChange={e => onChange(e.target.value.replace(/[^\d.]/g, ""))} />
      <span>{currency}</span>
    </div>
  );
}

export function BudgetRow({ type, amount, currency, onType, onAmount }: { type: BudgetType; amount: string; currency: string; onType: (t: BudgetType) => void; onAmount: (v: string) => void }) {
  return (
    <div className="amc-grid2">
      <Field label="Ngân sách" hint={type === "daily" ? "daily_budget" : "lifetime_budget"}>
        <select className="amc-select" value={type} onChange={e => onType(e.target.value as BudgetType)}>
          <option value="daily">Ngân sách hằng ngày</option>
          <option value="lifetime">Ngân sách trọn đời</option>
        </select>
      </Field>
      <Field label="Số tiền" help={amount ? formatMoney(amount, currency) : undefined}>
        <MoneyInput value={amount} currency={currency} onChange={onAmount} />
      </Field>
    </div>
  );
}

export function Radios<T extends string>({ value, options, onChange, name }: { value: T; options: { key: T; label: string; desc?: string; disabled?: boolean }[]; onChange: (v: T) => void; name: string }) {
  return (
    <div className="amc-optlist">
      {options.map(o => (
        <label key={o.key} className={`amc-opt ${value === o.key ? "on" : ""} ${o.disabled ? "disabled" : ""}`}>
          <input type="radio" name={name} checked={value === o.key} disabled={o.disabled} onChange={() => onChange(o.key)} />
          <span><strong>{o.label}</strong>{o.desc && <small>{o.desc}</small>}</span>
        </label>
      ))}
    </div>
  );
}

// Ô tìm + danh sách đã chọn dạng chip
export function Picker<T>({ selected, onRemove, search, onPick, render, keyOf, placeholder, renderChip, tone }: {
  selected: T[]; onRemove: (item: T) => void; search: (q: string) => T[]; onPick: (item: T) => void;
  render: (item: T) => React.ReactNode; renderChip?: (item: T) => React.ReactNode; keyOf: (item: T) => string; placeholder: string; tone?: "exclude";
}) {
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(false);
  const results = open ? search(q) : [];
  return (
    <div className="amc-picker">
      {selected.length > 0 && (
        <div className="amc-chips">
          {selected.map(item => (
            <span key={keyOf(item)} className={`amc-chip on ${tone === "exclude" ? "ex" : ""}`}>
              {renderChip ? renderChip(item) : render(item)}
              <button type="button" aria-label="Bỏ" onClick={() => onRemove(item)}>×</button>
            </span>
          ))}
        </div>
      )}
      <input className="amc-input" placeholder={placeholder} value={q} onFocus={() => setOpen(true)} onBlur={() => window.setTimeout(() => setOpen(false), 150)} onChange={e => setQ(e.target.value)} />
      {open && (
        <div className="amc-suggest">
          {results.length === 0 ? <div className="amc-help pad">Không có gợi ý.</div> : results.slice(0, 8).map(item => (
            <button type="button" key={keyOf(item)} onMouseDown={e => e.preventDefault()} onClick={() => { onPick(item); setQ(""); }}>{render(item)}</button>
          ))}
        </div>
      )}
    </div>
  );
}

export function MediaDrop({ media, onChange, compact }: { media: Media | null; onChange: (m: Media | null) => void; compact?: boolean }) {
  return (
    <div className={`amc-drop ${compact ? "compact" : ""}`}>
      <label>
        <input type="file" accept="image/jpeg,image/png,video/mp4,video/quicktime" onChange={e => {
          const f = e.target.files?.[0];
          if (f) onChange({ url: URL.createObjectURL(f), kind: f.type.startsWith("video") ? "video" : "image", name: f.name });
        }} />
        {media ? (
          media.kind === "video" ? <video src={media.url} muted /> : <img src={media.url} alt={media.name} />
        ) : (
          <span>＋ {compact ? "Chọn file" : "Chọn ảnh hoặc video"}{!compact && <small>JPG/PNG tối thiểu 1080×1080 · MP4/MOV tối đa 4GB. Chỉ xem trước trên máy, chưa tải lên.</small>}</span>
        )}
      </label>
      {media && <div className="amc-drop-bar"><span title={media.name}>{media.name}</span><button type="button" onClick={() => onChange(null)}>Gỡ</button></div>}
    </div>
  );
}
