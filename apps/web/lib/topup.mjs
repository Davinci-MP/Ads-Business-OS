/** Lọc và sắp xếp danh sách đối chiếu "Nhắc nạp tiền". Số tiền là chuỗi thập phân từ API. */

const remaining = (row) => (row.remaining_budget === null ? null : Number(row.remaining_budget));

/** Âm nặng nhất đứng đầu; khách chưa tính được xếp cuối. Number chỉ dùng để so thứ tự. */
export function sortByRemaining(rows) {
  return [...rows].sort((a, b) => {
    const left = remaining(a);
    const right = remaining(b);
    if (left === right) return a.customer_name.localeCompare(b.customer_name, "vi");
    if (left === null) return 1;
    if (right === null) return -1;
    return left - right;
  });
}

export const TOPUP_FILTERS = {
  negative: (row) => row.is_negative === true,
  all: () => true,
  problem: (row) => Boolean(row.sheet_error || row.meta_error),
};

export function filterTopup(rows, filter) {
  return sortByRemaining(rows.filter(TOPUP_FILTERS[filter]));
}
