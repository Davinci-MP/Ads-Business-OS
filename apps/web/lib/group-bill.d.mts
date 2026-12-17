export const BILL_CURRENCIES: string[];
export function normalizeAmountInput(value: unknown): string | null;
export function buildApproveBody(input: {
  customerId: unknown; amount: unknown; currency: string; duplicateWarning?: string | null; confirmDuplicate?: boolean; exchangeRate?: unknown;
}): { error: string; body?: undefined } | { body: { approve: true; customer_id: number; amount: string; currency: string; confirm_duplicate: boolean; exchange_rate?: string }; error?: undefined };
export function confidenceLabel(confidence: string | number | null | undefined): string;
export function suggestionBadge(customerId: number | null | undefined, confidence: string | null | undefined): { label: string; tone: "high" | "medium" | "unknown" };
export function initialCustomerId(bill: { customer_id: number | null; suggested_customer_id: number | null }): string;
export function orderCustomers<T extends { id: number; name: string }>(customers: T[], scopeIds: number[] | null | undefined): { inScope: T[]; rest: T[] };
export function convertUsdtToVnd(amount: unknown, rate: unknown): string | null;
export function formatVi(value: unknown): string;
export function formatVnd(value: unknown): string;
export function previewUsdtVnd(amount: unknown, rate: unknown): string | null;
export function rateReminder(currency: string, rate: unknown): string;
export function sheetBadge(bill: {
  status?: string | null; sheet_sync_status?: string | null; sheet_tab_name?: string | null; sheet_row?: number | null; sheet_sync_error?: string | null;
} | null | undefined): { tone: "ok" | "error" | "none"; label: string; canRetry: boolean } | null;
