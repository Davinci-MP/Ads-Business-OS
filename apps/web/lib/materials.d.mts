export const ITEM_TYPES: string[];
export const BUYER_KINDS: Array<[string, string]>;
export function formatUsd(value: unknown): string;
export function formatVndAmount(value: unknown): string;
export function normalizeQuantity(value: unknown): string | null;
export function normalizeUnitPrice(value: unknown): string | null;
export function saleTotal(quantity: unknown, unitPrice: unknown): string | null;
export function salePreview(quantity: unknown, unitPrice: unknown): string | null;
export function filterByBuyerKind<T extends { customer_id?: number | null; buyer_id?: number | null }>(rows: T[], kind: string): T[];
export function paymentLabel(status: string): string;
export type SaleBody = {
  sale_date: string; item_type: string; quantity: number; unit_price_usd: string; payment_status: "PAID" | "UNPAID";
  note?: string; customer_id?: number; buyer_id?: number; buyer_name?: string;
};
export function buildSaleBody(input: {
  saleDate: string; party: { mode: "CRM"; customerId: unknown } | { mode: "RETAIL"; buyerId?: unknown; buyerName?: string };
  itemType: string; quantity: unknown; unitPrice: unknown; paymentStatus: string; note?: string;
}): { error: string; body?: undefined } | { body: SaleBody; error?: undefined };
export function currentMonthKey(now?: Date): string;
export function formatVi(value: unknown): string;
export const PAGE_SIZES: number[];
export type Page<T> = { rows: T[]; page: number; pages: number; total: number; from: number; to: number };
export function paginate<T>(rows: T[], page: number, size: number): Page<T>;
export function pageLabel(p: { from: number; to: number; total: number }): string;
export type BadgeTone = "ok" | "bad" | "warn" | "crm" | "retail" | "muted";
export function badgeTone(value: unknown): BadgeTone;
export function sumDecimals(values: unknown[]): string;
export const PAYMENT_OPTIONS: Array<[string, string]>;
export function sellPreview(count: number, unitPrice: unknown): string | null;
export function buildSellBody(input: {
  viaIds: unknown[]; saleDate: string; party: { mode: "CRM"; customerId: unknown } | { mode: "RETAIL"; buyerId?: unknown; buyerName?: string };
  unitPrice: unknown; paymentStatus: string; note?: string;
}): { error: string; body?: undefined } | {
  body: { via_ids: number[]; sale_date: string; unit_price_usd: string; payment_status: "PAID" | "UNPAID"; note?: string; customer_id?: number; buyer_id?: number; buyer_name?: string };
  error?: undefined;
};
export function countViaLines(text: unknown): number;
export function buildAssignmentImportBody(input: { rawText: string; date?: string; status?: string; customerId?: string | number }): { raw_text: string; default_status: "LIVE" | "DIE"; default_date?: string; customer_id?: number };
export function assignmentImportSummary(r: { created?: number; updated?: number; skipped?: number; errors?: unknown[] } | null | undefined): string;
export function exportFileName(customerName: unknown, saleDate: unknown): string;
export function visibleTabIds(input: { admin: boolean; manager: boolean }): string[];
export const AUDIT_ACTION_LABELS: Record<string, string>;
export function auditActionLabel(action: string): string;
export function auditTone(action: string): BadgeTone;
export function auditSummary(item: { action: string; entity_id: string; detail: Record<string, any> | null }): string;
export function formatVnTime(iso: string): string;
