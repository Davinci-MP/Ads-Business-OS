import type { ReactNode } from "react";
import { statusInfo, type Tone } from "../../lib/status-labels.mjs";

/** Badge trạng thái: chấm + chữ ≥ 12px, màu theo sắc thái. */
export function Badge({ tone = "neutral", title, children }: { tone?: Tone; title?: string; children: ReactNode }) {
  return <span className={`badge ${tone}`} title={title}>{children}</span>;
}

/** Badge từ mã trạng thái thô; nhãn tiếng Việt, mã gốc trong tooltip. */
export function StatusBadge({ code, label }: { code: string | null | undefined; label?: string }) {
  const info = statusInfo(code);
  return <Badge tone={info.tone} title={info.code || undefined}>{label ?? info.label}</Badge>;
}
