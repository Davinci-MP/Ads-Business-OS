import type { ReactNode } from "react";

export function DashboardKpiCard({ label, value, note, tone = "emerald" }: {
  label: string; value: ReactNode; note?: ReactNode; tone?: "emerald" | "rose" | "amber";
}) {
  const color = tone === "rose" ? "text-[#ef4444]" : tone === "amber" ? "text-[#f59e0b]" : "text-[#0070f3]";
  const border = tone === "rose" ? "border-rose-300 dark:border-rose-900/60"
    : tone === "amber" ? "border-amber-300 dark:border-amber-900/60" : "border-slate-300 dark:border-slate-700";
  return <article className={`flex h-full min-w-0 flex-col overflow-hidden rounded-xl border ${border} bg-white p-4 text-slate-900 shadow-sm dark:bg-slate-900 dark:text-slate-50`}>
    <p title={label} className="m-0 h-12 shrink-0 line-clamp-3 text-xs font-bold uppercase leading-4 tracking-wider text-slate-600 dark:text-slate-300">{label}</p>
    <div className={`mt-2 min-h-0 flex-1 overflow-auto break-words text-xl font-black leading-tight tracking-tight tabular-nums xl:text-2xl ${color}`}>{value}</div>
    <div className="mt-2 h-8 shrink-0 overflow-hidden text-xs font-semibold leading-4 text-slate-600 dark:text-slate-300 tabular-nums">{note}</div>
  </article>;
}
