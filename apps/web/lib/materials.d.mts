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
