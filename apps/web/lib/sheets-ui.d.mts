export type StatusTone = "good" | "warn" | "bad" | "muted";
export function statusBadge(code: string | null | undefined): { label: string; tone: StatusTone; code: string };
export const TONE_CLASS: Record<StatusTone, string>;
export const QUICK_FILTERS: Array<[string, string]>;
export function isNegativeAmount(value: unknown): boolean;
export function matchesQuickFilter(row: { tab?: any; customerName?: string | null; closing?: unknown }, filter: string): boolean;
export function sameName(a: unknown, b: unknown): boolean;
export function totalsRow(rows: Array<{ opening?: unknown; spend?: unknown; fee?: unknown; closing?: unknown }>): { opening: string; spend: string; fee: string; closing: string };
