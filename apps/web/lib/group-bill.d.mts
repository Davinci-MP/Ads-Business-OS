export const BILL_CURRENCIES: string[];
export function normalizeAmountInput(value: unknown): string | null;
export function buildApproveBody(input: {
  customerId: unknown; amount: unknown; currency: string; duplicateWarning?: string | null; confirmDuplicate?: boolean;
}): { error: string; body?: undefined } | { body: { approve: true; customer_id: number; amount: string; currency: string; confirm_duplicate: boolean }; error?: undefined };
export function confidenceLabel(confidence: string | number | null | undefined): string;
