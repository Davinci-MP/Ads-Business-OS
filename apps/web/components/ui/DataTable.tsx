import type { HTMLAttributes, ReactNode, TdHTMLAttributes, ThHTMLAttributes } from "react";

/** Khung bảng chuẩn (DESIGN.md §7.3): viền + bo 8px, cuộn ngang trong khung. Dùng với <Th>/<Td>. */
export function DataTable({ children, className = "", ...rest }: { children: ReactNode } & HTMLAttributes<HTMLDivElement>) {
  return <div className={`table-wrap ${className}`.trim()} {...rest}><table>{children}</table></div>;
}
/** `num`: cột tiền/số — căn phải + tabular-nums (cả ở tiêu đề). */
export function Th({ num, className = "", ...rest }: { num?: boolean } & ThHTMLAttributes<HTMLTableCellElement>) {
  return <th className={`${num ? "num" : ""} ${className}`.trim()} {...rest} />;
}
export function Td({ num, className = "", ...rest }: { num?: boolean } & TdHTMLAttributes<HTMLTableCellElement>) {
  return <td className={`${num ? "num" : ""} ${className}`.trim()} {...rest} />;
}
