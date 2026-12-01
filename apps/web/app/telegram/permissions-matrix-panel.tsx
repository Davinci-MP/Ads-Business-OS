"use client";

import { useCallback, useEffect, useState } from "react";
import { fetchJson, putJson } from "../../lib/api";

type RoleKey = "admin" | "staff" | "customer_linked" | "customer_guest";

type PermissionDef = {
  key: string;
  label: string;
  category: string;
};

type PermissionsConfigResponse = {
  permissions: Record<RoleKey, Record<string, boolean>>;
  definitions: PermissionDef[];
  locked_rules: {
    admin: string[];
    staff_forbidden: string[];
    customer_linked_forbidden: string[];
    customer_guest_forbidden: string[];
  };
};

const ROLE_COLUMNS: Array<{ key: RoleKey; label: string; sub: string }> = [
  { key: "admin", label: "Admin", sub: "Tối cao" },
  { key: "staff", label: "Nhân viên", sub: "Theo phạm vi" },
  { key: "customer_linked", label: "Khách hiện hữu", sub: "Đã gắn ID" },
  { key: "customer_guest", label: "Khách mới", sub: "Chưa gắn ID" },
];

export default function PermissionsMatrixPanel() {
  const [data, setData] = useState<PermissionsConfigResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchJson<PermissionsConfigResponse>("/telegram/permissions-config");
      setData(res);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không tải được Ma trận Quyền Bot.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const isCellLocked = (role: RoleKey, permKey: string): boolean => {
    if (!data?.locked_rules) return false;
    if (role === "admin") return data.locked_rules.admin.includes(permKey);
    if (role === "staff") return data.locked_rules.staff_forbidden.includes(permKey);
    if (role === "customer_linked") return data.locked_rules.customer_linked_forbidden.includes(permKey);
    if (role === "customer_guest") return data.locked_rules.customer_guest_forbidden.includes(permKey);
    return false;
  };

  const togglePerm = (role: RoleKey, permKey: string) => {
    if (!data || isCellLocked(role, permKey)) return;
    setData((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        permissions: {
          ...prev.permissions,
          [role]: {
            ...prev.permissions[role],
            [permKey]: !prev.permissions[role]?.[permKey],
          },
        },
      };
    });
  };

  const handleSave = async () => {
    if (!data) return;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const res = await putJson<PermissionsConfigResponse>("/telegram/permissions-config", {
        permissions: data.permissions,
      });
      setData(res);
      setNotice("Đã lưu Ma trận Quyền Telegram Bot (áp dụng ngay lập tức).");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không lưu được Ma trận Quyền.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <section className="min-w-0 rounded-xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-700 dark:bg-slate-900">
      <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
        <div>
          <h2 className="m-0 text-base font-bold">Ma trận Cấu hình Quyền Bot (4 vai trò)</h2>
          <p className="mt-0.5 text-xs text-slate-500">
            Kiểm soát lệnh &amp; thông báo theo từng nhóm đối tượng. Quyền nội bộ của Khách và Quỹ công ty của Nhân viên được khóa cứng an toàn.
          </p>
        </div>
        <button type="button" className="btn primary" disabled={saving || !data} onClick={() => void handleSave()}>
          {saving ? "Đang lưu…" : "Lưu Ma trận Quyền"}
        </button>
      </div>

      {error && (
        <div className="mb-3 rounded-lg border border-rose-300 bg-rose-50 px-3 py-2 text-xs text-rose-700">
          {error}
        </div>
      )}
      {notice && (
        <div className="mb-3 rounded-lg border border-emerald-300 bg-emerald-50 px-3 py-2 text-xs font-semibold text-emerald-800">
          {notice}
        </div>
      )}

      {loading && !data ? (
        <p className="text-xs text-slate-500">Đang tải ma trận quyền…</p>
      ) : !data ? null : (
        <div className="w-full min-w-0 overflow-x-auto">
          <table className="w-full border-collapse text-xs">
            <thead>
              <tr className="border-b border-slate-200 bg-slate-50 dark:border-slate-700 dark:bg-slate-800/60">
                <th className="p-2.5 text-left font-semibold">Chức năng / Quyền hạn</th>
                {ROLE_COLUMNS.map((col) => (
                  <th key={col.key} className="p-2.5 text-center font-semibold">
                    <div>{col.label}</div>
                    <div className="text-[10px] font-normal text-slate-500">{col.sub}</div>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {data.definitions.map((def) => (
                <tr key={def.key} className="border-b border-slate-100 dark:border-slate-800">
                  <td className="p-2.5">
                    <span className="mr-1.5 rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-semibold text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                      {def.category}
                    </span>
                    <span className="font-medium">{def.label}</span>
                  </td>
                  {ROLE_COLUMNS.map((col) => {
                    const checked = Boolean(data.permissions?.[col.key]?.[def.key]);
                    const locked = isCellLocked(col.key, def.key);
                    return (
                      <td key={col.key} className="p-2.5 text-center">
                        <label className="inline-flex cursor-pointer items-center justify-center gap-1">
                          <input
                            type="checkbox"
                            checked={checked}
                            disabled={locked}
                            onChange={() => togglePerm(col.key, def.key)}
                          />
                          {locked && <span title="Khóa cứng theo chính sách bảo mật" className="text-[10px] text-slate-400">🔒</span>}
                        </label>
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
