import type { ButtonHTMLAttributes } from "react";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";

/** Nút chuẩn (DESIGN.md §6): tối đa 1 nút `primary` mỗi khu vực. Không gradient, không pill. */
export function Button({ variant = "secondary", size = "md", className = "", type = "button", ...rest }:
  ButtonHTMLAttributes<HTMLButtonElement> & { variant?: ButtonVariant; size?: "sm" | "md" }) {
  const cls = ["btn", variant === "secondary" ? "" : variant, size === "sm" ? "sm" : "", className].filter(Boolean).join(" ");
  return <button type={type} className={cls} {...rest} />;
}
