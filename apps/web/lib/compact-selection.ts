export type CompactSelectOption = { id: number; name: string; description?: string };

function searchText(value: string): string {
  return value.normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/[đĐ]/g, "d").toLowerCase().trim();
}

export function filterSelectOptions(options: CompactSelectOption[], query: string): CompactSelectOption[] {
  const needle = searchText(query);
  return options.filter((option) => searchText(`${option.id} ${option.name} ${option.description || ""}`).includes(needle));
}

export function selectAllVisible(selectedIds: number[], options: CompactSelectOption[]): number[] {
  return [...new Set([...selectedIds, ...options.map((option) => option.id)])];
}

/** Lọc danh sách đang xem theo tên, không phân biệt hoa/thường và dấu. */
export function filterByName<T extends { name: string }>(rows: T[], query: string): T[] {
  return filterByText(rows, query, (row) => row.name);
}

/** Như `filterByName` nhưng tìm trong chuỗi do `textOf` trả về (vd. tên + ID). */
export function filterByText<T>(rows: T[], query: string, textOf: (row: T) => string): T[] {
  const needle = searchText(query);
  return rows.filter((row) => searchText(textOf(row)).includes(needle));
}
