export const BILL_CURRENCIES: string[];
export function normalizeAmountInput(value: unknown): string | null;
export function buildApproveBody(input: {
  customerId: unknown; amount: unknown; currency: string; duplicateWarning?: string | null; confirmDuplicate?: boolean;
}): { error: string; body?: undefined } | { body: { approve: true; customer_id: number; amount: string; currency: string; confirm_duplicate: boolean }; error?: undefined };
export function confidenceLabel(confidence: string | number | null | undefined): string;
export function suggestionBadge(customerId: number | null | undefined, confidence: string | null | undefined): { label: string; tone: "high" | "medium" | "unknown" };
export function initialCustomerId(bill: { customer_id: number | null; suggested_customer_id: number | null }): string;
export function orderCustomers<T extends { id: number; name: string }>(customers: T[], scopeIds: number[] | null | undefined): { inScope: T[]; rest: T[] };
