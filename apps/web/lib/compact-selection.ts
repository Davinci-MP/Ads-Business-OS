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
