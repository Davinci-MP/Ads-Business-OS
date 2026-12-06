"use client";

import Link from "next/link";
import StaffAccessManager from "../../components/StaffAccessManager";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Empty, ErrorNotice, Metric, PageHeading } from "../../components/admin-ui";
import { StaffFormModal } from "../../components/StaffFormModal";
import { fetchJson, postJson } from "../../lib/api";
import { PAGE_CACHE_TTL_MS, useUiPreferences } from "../../components/ui-preferences";

type StaffSummary = {
  active_staff_count: number;
  managed_customers_count: number;
  new_brought_customers_count: number;
  total_payroll_estimated: string;
};

type StaffListItem = {
  id: number;
  name: string;
  phone: string | null;
  telegram_chat_id: string | null;
  telegram_username: string | null;
  role_title: string;
  joined_at: string | null;
  base_salary: string;
  status: "ACTIVE" | "INACTIVE";
  user_id: number | null;
  note: string | null;
  customers_count: number;
  new_brought_count: number;
  customers_spend: string;
  data_status?: string;
  commission_amount: string;
  total_income: string;
};

type StaffOverviewResponse = {
  month: string;
  summary: StaffSummary;
  items: StaffListItem[];
};

function currentMonthVn() {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Ho_Chi_Minh",
    year: "numeric",
    month: "2-digit",
  }).format(new Date());
}

function fmtMoney(val: string | number) {
  const num = Number(val || 0);
  return num.toLocaleString("vi-VN", { minimumFractionDigits: 0, maximumFractionDigits: 2 });
}

export default function StaffCrmPage() {
  const { getPageCache, setPageCache } = useUiPreferences();
  const [month, setMonth] = useState(currentMonthVn);
  const [data, setData] = useState<StaffOverviewResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [accessRequest, setAccessRequest] = useState<{ crmStaffId: number } | null>(null);

  const [showAddModal, setShowAddModal] = useState(false);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const [name, setName] = useState("");
  const [roleTitle, setRoleTitle] = useState("CSKH");
  const [phone, setPhone] = useState("");
  const [tgChatId, setTgChatId] = useState("");
  const [tgUsername, setTgUsername] = useState("");
  const [joinedAt, setJoinedAt] = useState("");
  const [baseSalary, setBaseSalary] = useState("0");
  const [note, setNote] = useState("");

  const load = useCallback(async (force = false) => {
    const cacheKey = `staff:${month}`;
    const cached = getPageCache<StaffOverviewResponse>(cacheKey);
    if (cached && !force) {
      setData(cached.data);
      setLoading(false);
      if (Date.now() - cached.updatedAt <= PAGE_CACHE_TTL_MS) return;
    } else if (!cached) {
      setLoading(true);
    }
    setError(null);
    try {
      const res = await fetchJson<StaffOverviewResponse>(`/staff-crm?month=${encodeURIComponent(month)}`);
      setData(res);
      setPageCache(cacheKey, res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể tải danh sách nhân viên.");
    } finally {
      setLoading(false);
    }
  }, [month, getPageCache, setPageCache]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleCreate = async (e: FormEvent) => {
    e.preventDefault();
    if (saving) return;
    setSaving(true);
    setFormError(null);
    try {
      await postJson("/staff-crm", {
        name: name.trim(),
        role_title: roleTitle.trim() || "CSKH",
        phone: phone.trim() || null,
        telegram_chat_id: tgChatId.trim() || null,
        telegram_username: tgUsername.trim().replace(/^@/, "") || null,
        joined_at: joinedAt || null,
        base_salary: baseSalary.trim() || "0",
        note: note.trim() || null,
      });
      setShowAddModal(false);
      setName("");
      setPhone("");
      setTgChatId("");
      setTgUsername("");
      setJoinedAt("");
      setBaseSalary("0");
      setNote("");
      await load();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "Không thể tạo nhân viên.");
    } finally {
      setSaving(false);
    }
  };

  const summary = data?.summary;
  const items = data?.items || [];

  return (
    <>
      <StaffAccessManager accessRequest={accessRequest} onSaved={() => load(true)} />
      <PageHeading
        eyebrow="CRM NHÂN SỰ & HOA HỒNG"
        title="Quản lý Nhân viên"
        description="Theo dõi hồ sơ nhân sự, khách hàng phụ trách, tỷ lệ chia sẻ hoa hồng và thu nhập dự kiến theo tháng."
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <input
              type="month"
              aria-label="Tháng tính lương"
              value={month}
              onChange={(e) => setMonth(e.target.value)}
              className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-semibold tabular-nums dark:border-slate-700 dark:bg-slate-900"
            />
            <button type="button" className="btn primary" onClick={() => setShowAddModal(true)}>
              + Thêm nhân viên
            </button>
          </div>
        }
      />

      <ErrorNotice message={error} retry={() => void load()} />

      <div className="metric-grid">
        <Metric
          label="Nhân viên đang làm"
          value={loading && !data ? "—" : summary?.active_staff_count ?? 0}
          note="Trạng thái ACTIVE"
        />
        <Metric
          label="Khách đã có người quản lý"
          value={loading && !data ? "—" : summary?.managed_customers_count ?? 0}
          note="Phân công hiện hành"
          tone="emerald"
        />
        <Metric
          label="Khách mới NV mang về"
          value={loading && !data ? "—" : summary?.new_brought_customers_count ?? 0}
          note={`Trong tháng ${month}`}
        />
        <Metric
          label="Tổng quỹ lương & hoa hồng"
          value={loading && !data ? "—" : fmtMoney(summary?.total_payroll_estimated || "0")}
          note="Lương cứng + hoa hồng dự kiến"
          tone="amber"
        />
      </div>

      <section className="panel">
        <div className="panel-heading">
          <div>
            <h2 className="text-lg font-extrabold">Danh sách nhân viên ({items.length})</h2>
            <p className="text-xs">Chọn nhân viên để gán khách hàng, chỉnh % chia sẻ và đồng bộ phạm vi Bot Telegram.</p>
          </div>
        </div>

        {!items.length ? (
          <Empty description={loading ? "Đang tải danh sách nhân viên…" : "Chưa có nhân viên nào. Bấm '+ Thêm nhân viên' để bắt đầu."} />
        ) : (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>Nhân viên</th>
                  <th>Ngày vào làm</th>
                  <th>Telegram</th>
                  <th>Khách quản lý</th>
                  <th className="text-right">Lương cứng</th>
                  <th className="text-right">Hoa hồng tạm tính</th>
                  <th className="text-right">Tổng thu nhập</th>
                  <th>Thao tác</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <Link href={`/staff/${item.id}`}>
                        <strong>{item.name}</strong>
                      </Link>
                      <small className="table-muted">
                        {item.role_title} ·{" "}
                        <span className={item.status === "ACTIVE" ? "text-emerald-600" : "text-slate-400"}>
                          {item.status === "ACTIVE" ? "Đang làm" : "Nghỉ"}
                        </span>
                      </small>
                    </td>
                    <td className="tabular-nums">{item.joined_at || "—"}</td>
                    <td className="tabular-nums">
                      {item.telegram_username ? `@${item.telegram_username}` : item.telegram_chat_id || "Chưa gắn"}
                      {item.telegram_username && item.telegram_chat_id && (
                        <small className="table-muted">ID: {item.telegram_chat_id}</small>
                      )}
                    </td>
                    <td className="tabular-nums">
                      <strong>{item.customers_count}</strong> khách
                      {item.new_brought_count > 0 && (
                        <span className="ml-2 rounded-full bg-emerald-100 px-2 py-0.5 text-[11px] font-bold text-emerald-800">
                          +{item.new_brought_count} mới
                        </span>
                      )}
                    </td>
                    <td className="mono text-right tabular-nums">{fmtMoney(item.base_salary)}</td>
                    <td className="mono text-right font-semibold text-[#f59e0b] tabular-nums">
                      {fmtMoney(item.commission_amount)}
                      {item.data_status === "UNVERIFIED" && <small className="block text-amber-700">Chưa đủ chi tiêu Campaign</small>}
                    </td>
                    <td className="mono text-right font-extrabold text-[#0070f3] tabular-nums">
                      {fmtMoney(item.total_income)}
                    </td>
                    <td>
                      <button type="button" className="btn" disabled={item.status !== "ACTIVE"} onClick={() => setAccessRequest({ crmStaffId: item.id })}>
                        {item.user_id ? "Phân quyền tài khoản" : "Cấp tài khoản / Phân quyền"}
                      </button>
                      <Link href={`/staff/${item.id}`} className="btn">
                        Chi tiết →
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {showAddModal && (
        <StaffFormModal title="Thêm nhân viên mới" onClose={() => { if (!saving) setShowAddModal(false); }} onSubmit={(e) => void handleCreate(e)}
          footer={<><button type="button" className="btn" disabled={saving} onClick={() => setShowAddModal(false)}>Hủy</button><button type="submit" className="btn primary" disabled={saving}>{saving ? "Đang lưu…" : "Lưu nhân viên"}</button></>}>
            <div className="form-grid">
              <label>
                Họ tên nhân viên
                <input required maxLength={200} value={name} onChange={(e) => setName(e.target.value)} />
              </label>
              <label>
                Vai trò (CSKH / Sale / Media)
                <input required maxLength={64} value={roleTitle} onChange={(e) => setRoleTitle(e.target.value)} />
              </label>
            </div>
            <div className="form-grid">
              <label>
                Ngày vào làm
                <input type="date" value={joinedAt} onChange={(e) => setJoinedAt(e.target.value)} />
              </label>
              <label>
                Lương cứng (VND / USD)
                <input type="number" min="0" step="0.01" value={baseSalary} onChange={(e) => setBaseSalary(e.target.value)} />
              </label>
            </div>
            <div className="form-grid">
              <label>
                Telegram Chat ID (tự đồng bộ Bot)
                <input maxLength={64} placeholder="Ví dụ: 7123456" value={tgChatId} onChange={(e) => setTgChatId(e.target.value)} />
              </label>
              <label>
                Telegram @username
                <input maxLength={64} placeholder="@nhanvien" value={tgUsername} onChange={(e) => setTgUsername(e.target.value)} />
              </label>
            </div>
            <label>
              Số điện thoại
              <input maxLength={64} value={phone} onChange={(e) => setPhone(e.target.value)} />
            </label>
            <label>
              Ghi chú
              <input value={note} onChange={(e) => setNote(e.target.value)} />
            </label>
            <ErrorNotice message={formError} />
        </StaffFormModal>
      )}
    </>
  );
}
