"use client";

import { useEffect, useState, type FormEvent } from "react";
import { fetchJson, putJson } from "../../lib/api";

export type RealtimeConfig = {
  usdt_trc20_address: string;
  bank_bin: string;
  bank_name: string;
  bank_account_number: string;
  bank_account_holder: string;
  bank_transfer_note: string;
  cron_enabled: boolean;
  cron_interval_minutes: number;
  cron_active_start: string;
  cron_active_end: string;
};

export const EMPTY_REALTIME_CONFIG: RealtimeConfig = {
  usdt_trc20_address: "",
  bank_bin: "",
  bank_name: "",
  bank_account_number: "",
  bank_account_holder: "",
  bank_transfer_note: "",
  cron_enabled: true,
  cron_interval_minutes: 5,
  cron_active_start: "07:00",
  cron_active_end: "23:59",
};

export function RealtimeMonitorConfigPanel({
  section = "all",
  onLoadedOrSaved,
}: {
  section?: "all" | "payments" | "cron";
  onLoadedOrSaved?: (cfg: RealtimeConfig) => void;
}) {
  const [form, setForm] = useState<RealtimeConfig>(EMPTY_REALTIME_CONFIG);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    fetchJson<RealtimeConfig>("/telegram/realtime-config")
      .then((res) => {
        if (res && typeof res === "object") {
          const merged: RealtimeConfig = {
            ...EMPTY_REALTIME_CONFIG,
            ...res,
            cron_interval_minutes: Number(res.cron_interval_minutes) || 5,
          };
          setForm(merged);
          onLoadedOrSaved?.(merged);
        }
      })
      .catch((e) => setErr(e instanceof Error ? e.message : "Không tải được cấu hình."))
      .finally(() => setLoading(false));
  }, [onLoadedOrSaved]);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setSaving(true);
    setMsg(null);
    setErr(null);
    try {
      const saved = await putJson<RealtimeConfig>("/telegram/realtime-config", form);
      const merged: RealtimeConfig = {
        ...EMPTY_REALTIME_CONFIG,
        ...(saved && typeof saved === "object" ? saved : form),
        cron_interval_minutes: Number(saved?.cron_interval_minutes ?? form.cron_interval_minutes) || 5,
      };
      setForm(merged);
      onLoadedOrSaved?.(merged);
      setMsg(
        section === "payments"
          ? "Đã lưu thông tin nhận thanh toán (USDT TRC20 & Ngân hàng)."
          : "Đã lưu cấu hình & cập nhật chu kỳ Cron ngay lập tức."
      );
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Không thể lưu cấu hình.");
    } finally {
      setSaving(false);
    }
  }

  const showPayments = section === "all" || section === "payments";
  const showCron = section === "all" || section === "cron";

  return (
    <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-700 dark:bg-slate-900">
      <h2 className="m-0 text-base font-bold text-slate-900 dark:text-slate-100">
        {section === "payments"
          ? "Thông tin nhận nạp tiền của Agency (USDT TRC20 & Ngân hàng)"
          : section === "cron"
            ? "Cấu hình Cron Giám sát Realtime"
            : "Ví USDT TRC20, Ngân hàng & Cron Giám sát Realtime"}
      </h2>
      <p className="mt-1 mb-4 text-xs text-slate-500 dark:text-slate-400">
        {section === "payments"
          ? "Tự động chèn vào tin nhắn nhắc nạp tiền gửi riêng cho khách hàng qua Telegram."
          : "Tự động cập nhật chu kỳ quét chi tiêu, phát hiện campaign mới & cảnh báo set trộm ads ngay khi lưu."}
      </p>

      {loading ? (
        <p className="text-xs text-slate-500">Đang tải cấu hình…</p>
      ) : (
        <form onSubmit={(e) => void onSubmit(e)} className="grid gap-4">
          {showPayments && (
            <>
              <label className="grid gap-1 text-xs font-semibold">
                <span>Địa chỉ Ví USDT (TRC20)</span>
                <input
                  type="text"
                  placeholder="T..."
                  value={form.usdt_trc20_address}
                  onChange={(e) => setForm({ ...form, usdt_trc20_address: e.target.value })}
                  className="w-full"
                />
              </label>
              <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                <label className="grid gap-1 text-xs font-semibold">
                  <span>Tên Ngân hàng</span>
                  <input
                    type="text"
                    placeholder="VD: Techcombank / Vietcombank"
                    value={form.bank_name}
                    onChange={(e) => setForm({ ...form, bank_name: e.target.value })}
                    className="w-full"
                  />
                </label>
                <label className="grid gap-1 text-xs font-semibold">
                  <span>Mã ngân hàng VietQR (bank_bin)</span>
                  <input
                    type="text"
                    placeholder="VD: VCB, TCB, MB, ACB, BIDV, VPB"
                    value={form.bank_bin}
                    onChange={(e) => setForm({ ...form, bank_bin: e.target.value })}
                    className="w-full"
                  />
                </label>
                <label className="grid gap-1 text-xs font-semibold">
                  <span>Số tài khoản</span>
                  <input
                    type="text"
                    value={form.bank_account_number}
                    onChange={(e) => setForm({ ...form, bank_account_number: e.target.value })}
                    className="w-full"
                  />
                </label>
                <label className="grid gap-1 text-xs font-semibold">
                  <span>Tên chủ tài khoản</span>
                  <input
                    type="text"
                    value={form.bank_account_holder}
                    onChange={(e) => setForm({ ...form, bank_account_holder: e.target.value })}
                    className="w-full"
                  />
                </label>
                <label className="grid gap-1 text-xs font-semibold">
                  <span>Nội dung chuyển khoản</span>
                  <input
                    type="text"
                    placeholder="VD: NAP ADS [TEN KHACH]"
                    value={form.bank_transfer_note}
                    onChange={(e) => setForm({ ...form, bank_transfer_note: e.target.value })}
                    className="w-full"
                  />
                </label>
              </div>
            </>
          )}

          {showCron && (
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              <label className="flex items-center gap-2 text-xs font-semibold md:col-span-2">
                <input
                  type="checkbox"
                  checked={form.cron_enabled}
                  onChange={(e) => setForm({ ...form, cron_enabled: e.target.checked })}
                />
                <span>Bật Cron giám sát tự động</span>
              </label>
              <label className="grid gap-1 text-xs font-semibold">
                <span>Chu kỳ quét</span>
                <select
                  value={form.cron_interval_minutes}
                  onChange={(e) => setForm({ ...form, cron_interval_minutes: Number(e.target.value) })}
                  className="w-full"
                >
                  <option value={5}>5 phút / lần (Mặc định)</option>
                  <option value={10}>10 phút / lần</option>
                  <option value={15}>15 phút / lần</option>
                  <option value={30}>30 phút / lần</option>
                </select>
              </label>
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <label className="grid gap-1 text-xs font-semibold">
                  <span>Từ giờ (VN)</span>
                  <input
                    type="time"
                    value={form.cron_active_start}
                    onChange={(e) => setForm({ ...form, cron_active_start: e.target.value })}
                    className="w-full"
                  />
                </label>
                <label className="grid gap-1 text-xs font-semibold">
                  <span>Đến giờ (VN)</span>
                  <input
                    type="time"
                    value={form.cron_active_end}
                    onChange={(e) => setForm({ ...form, cron_active_end: e.target.value })}
                    className="w-full"
                  />
                </label>
              </div>
            </div>
          )}

          {err && <p className="m-0 text-xs font-semibold text-rose-600">{err}</p>}
          {msg && <p className="m-0 text-xs font-semibold text-emerald-600">{msg}</p>}

          <div className="flex flex-wrap gap-2">
            <button type="submit" className="btn primary" disabled={saving}>
              {saving
                ? "Đang lưu…"
                : section === "payments"
                  ? "Lưu thông tin thanh toán"
                  : section === "cron"
                    ? "Lưu cấu hình Cron"
                    : "Lưu cấu hình thanh toán & Cron"}
            </button>
          </div>
        </form>
      )}
    </section>
  );
}
