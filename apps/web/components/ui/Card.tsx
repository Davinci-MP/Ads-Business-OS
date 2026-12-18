import type { ReactNode } from "react";
import type { Tone } from "../../lib/status-labels.mjs";

export function Card({ title, actions, children, className = "" }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string }) {
  return <section className={`card ${className}`.trim()}>
    {(title || actions) && <div className="card-head">{title && <h3>{title}</h3>}{actions && <div className="card-actions">{actions}</div>}</div>}
    {children}
  </section>;
}

/** Thẻ KPI: nhãn → số (tabular-nums) → chú thích. Cảnh báo = vạch trái màu ngữ nghĩa, không đổ nền cả thẻ. */
export function KpiCard({ label, value, note, tone }: { label: ReactNode; value: ReactNode; note?: ReactNode; tone?: Tone }) {
  return <div className={`kpi ${tone ?? ""}`.trim()}>
    <div className="kpi-label">{label}</div>
    <div className="kpi-value">{value}</div>
    {note && <div className="kpi-note">{note}</div>}
  </div>;
}
