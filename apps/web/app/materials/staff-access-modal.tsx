"use client";

import { useEffect, useState } from "react";
import { fetchJson, putJson } from "../../lib/api";
import { FormModal, Notice, errText } from "./shared";

type StaffRow = { id: number; username: string; full_name: string | null; role: string; enabled: boolean };

/** Chỉ OWNER/ADMIN mở được (API 403 với Staff). Công tắc bật/tắt can_manage_materials 1 chạm, có AuditLog phía backend. */
export default function StaffAccessModal({ onClose }: { onClose: () => void }) {
  const [rows, setRows] = useState<StaffRow[]>([]);
  const [msg, setMsg] = useState({ text: "", error: false });
  useEffect(() => { fetchJson<StaffRow[]>("/materials/staff-access").then(setRows).catch((e) => setMsg({ text: errText(e), error: true })); }, []);
  const toggle = async (row: StaffRow) => {
    try {
      await putJson(`/materials/staff-access/${row.id}`, { enabled: !row.enabled }, { detailedErrors: true });
      setRows((prev) => prev.map((r) => (r.id === row.id ? { ...r, enabled: !r.enabled } : r)));
      setMsg({ text: `${row.username}: ${row.enabled ? "đã tắt" : "đã bật"} quyền dùng Kho & Bán nguyên liệu.`, error: false });
    } catch (e) { setMsg({ text: errText(e), error: true }); }
  };
  return <FormModal title="Phân quyền nhân viên — Kho & Bán nguyên liệu" onClose={onClose}>
    <p className="text-[var(--text-muted)]">Nhân viên được bật dùng đầy đủ 5 tab Kho & Bán nguyên liệu (báo cáo, bán hàng, kho VIA gồm xem bí mật/import/xuất file, cấp phát TKQC, nhập hàng, vốn quỹ, import Google Sheet) và thấy toàn bộ dữ liệu của module. Chỉ OWNER/ADMIN xem Nhật ký và đổi phân quyền.</p>
    <Notice {...msg} />
    <ul className="divide-y divide-[var(--border)]">
      {rows.map((r) => <li key={r.id} className="flex items-center justify-between py-2">
        <span><b>{r.full_name || r.username}</b> <span className="text-[var(--text-muted)]">@{r.username} · {r.role}</span></span>
        <label className="flex items-center gap-2"><input type="checkbox" role="switch" checked={r.enabled} onChange={() => void toggle(r)} aria-label={`Cho phép ${r.username} dùng Kho & Bán nguyên liệu`} />
          {r.enabled ? "Đang bật" : "Đang tắt"}</label></li>)}
      {rows.length === 0 && !msg.error && <li className="py-3 text-[var(--text-muted)]">Chưa có nhân viên nào.</li>}
    </ul>
  </FormModal>;
}
