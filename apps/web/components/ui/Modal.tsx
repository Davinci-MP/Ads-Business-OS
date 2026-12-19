"use client";

import type { ReactNode } from "react";
import { Modal as BaseModal } from "../admin-ui";

/** Modal chuẩn: dialog native (khoá cuộn nền, Esc đóng, trả focus). Cỡ: sm 420 · md 560 · lg 720. */
export function Modal({ title, onClose, size = "md", children }: { title: string; onClose: () => void; size?: "sm" | "md" | "lg"; children: ReactNode }) {
  return <BaseModal title={title} onClose={onClose} className={`modal-${size}`}>{children}</BaseModal>;
}
