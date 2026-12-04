export const DEFAULT_COMMISSION_PCT = "0";

/** Khách còn gán được: chưa có trong bảng của nhân viên (gán lẻ lẫn theo Team). Khi sửa thì chỉ còn đúng khách đó. */
export function assignableCustomers(all, assignedRows, editingId = null) {
  if (editingId) return all.filter((customer) => customer.id === editingId);
  const taken = new Set(assignedRows.map((row) => row.customer_id));
  return all.filter((customer) => !taken.has(customer.id));
}
