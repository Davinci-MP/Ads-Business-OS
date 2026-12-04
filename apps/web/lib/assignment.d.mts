export const DEFAULT_COMMISSION_PCT: string;
export function assignableCustomers<T extends { id: number }>(
  all: T[], assignedRows: Array<{ customer_id: number }>, editingId?: number | null): T[];
