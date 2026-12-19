import type { ReactNode } from "react";
import { KpiCard } from "./ui/index";

/** Giữ API cũ (`tone` emerald/rose/amber) nhưng vẽ bằng KpiCard chuẩn: cảnh báo = vạch trái, không viền/nền màu cả thẻ. */
export function DashboardKpiCard({ label, value, note, tone = "emerald" }: {
  label: string; value: ReactNode; note?: ReactNode; tone?: "emerald" | "rose" | "amber";
}) {
  return <div className="h-full min-w-0" title={label}>
    <KpiCard label={label} value={value} note={note} tone={tone === "rose" ? "danger" : tone === "amber" ? "warning" : undefined} />
  </div>;
}
