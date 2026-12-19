"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";

export type MenuItem = { label: string; onClick: () => void; danger?: boolean; disabled?: boolean };

/**
 * Header trang chuẩn (DESIGN.md §7.1): tiêu đề + mô tả; bên phải tối đa 1 nút chính (`primary`), vài nút phụ (`actions`)
 * và menu `Tác vụ nâng cao ▾` (`menu`) cho mọi hành động còn lại. Đóng menu khi click ngoài / Esc.
 */
export function PageHeader({ title, description, primary, actions, menu }: {
  title: string; description?: string; primary?: ReactNode; actions?: ReactNode; menu?: MenuItem[];
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", away); document.removeEventListener("keydown", esc); };
  }, [open]);
  return <header className="page-heading">
    <div><h1>{title}</h1>{description && <p>{description}</p>}</div>
    <div className="page-actions">
      {actions}
      {menu && menu.length > 0 && <div className="menu-anchor" ref={ref}>
        <button type="button" className="btn" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((v) => !v)}>Tác vụ nâng cao ▾</button>
        {open && <div className="menu-list" role="menu">{menu.map((m) =>
          <button key={m.label} type="button" role="menuitem" className={m.danger ? "danger" : ""} disabled={m.disabled} onClick={() => { setOpen(false); m.onClick(); }}>{m.label}</button>)}</div>}
      </div>}
      {primary}
    </div>
  </header>;
}
