"use client";

import { useEffect, useState, type FormEvent } from "react";
import { fetchJson, putJson } from "../../lib/api";

type RealtimeConfig = {
  usdt_trc20_address: string;
  bank_name: string;
  bank_account_number: string;
  bank_account_holder: string;
  bank_transfer_note: string;
  cron_enabled: boolean;
  cron_interval_minutes: number;
  cron_active_start: string;
  cron_active_end: string;
};

const EMPTY_CONFIG: RealtimeConfig = {
  usdt_trc20_address: "",
  bank_name: "",
  bank_account_number: "",
  bank_account_holder: "",
  bank_transfer_note: "",
  cron_enabled: true,
  cron_interval_minutes: 5,
  cron_active_start: "07:00",
  cron_active_end: "23:59",
};

export function RealtimeMonitorConfigPanel() {
  const [form, setForm] = useState<RealtimeConfig>(EMPTY_CONFIG);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    fetchJson<RealtimeConfig>("/telegram/realtime-config")
      .then((res) => {
        if (res && typeof res === "object") {
          setForm({
            ...EMPTY_CONFIG,
            ...res,
            cron_interval_minutes: Number(res.cron_interval_minutes) || 5,
          });
        }
      })
      .catch((e) => setErr(e instanceof Error ? e.message : "Không tải được cấu hình."))
      .finally(() => setLoading(false));
  }, []);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setSaving(true);
    setMsg(null);
    setErr(null);
    try {
      const saved = await putJson<RealtimeConfig>("/telegram/realtime-config", form);
      setForm(saved);
      setMsg("Đã lưu cấu hình thanh toán & cập nhật chu kỳ Cron ngay lập tức.");
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Không thể lưu cấu hình.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="card" style={{ marginTop: 24 }}>
      <h2>Ví USDT TRC20, Ngân hàng &amp; Cron Giám sát Realtime</h2>
      <p className="muted" style={{ marginTop: 4 }}>
        Thông tin ví &amp; ngân hàng được chèn tự động vào tin nhắc nạp tiền gửi riêng cho khách hàng. Cron tự động cập nhật ngay khi lưu.
      </p>
      {loading ? (
        <p className="muted">Đang tải cấu hình…</p>
      ) : (
        <form onSubmit={(e) => void onSubmit(e)} style={{ display: "grid", gap: 12, marginTop: 12 }}>
          <label>
            <strong>Địa chỉ Ví USDT (TRC20)</strong>
            <input
              type="text"
              placeholder="T..."
              value={form.usdt_trc20_address}
              onChange={(e) => setForm({ ...form, usdt_trc20_address: e.target.value })}
              style={{ width: "100%", marginTop: 4 }}
            />
          </label>
          <div style={{ display: "grid", gap: 12, gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))" }}>
            <label>
              <strong>Tên Ngân hàng</strong>
              <input
                type="text"
                placeholder="VD: Techcombank / Vietcombank"
                value={form.bank_name}
                onChange={(e) => setForm({ ...form, bank_name: e.target.value })}
                style={{ width: "100%", marginTop: 4 }}
              />
            </label>
            <label>
              <strong>Số tài khoản</strong>
              <input
                type="text"
                value={form.bank_account_number}
                onChange={(e) => setForm({ ...form, bank_account_number: e.target.value })}
                style={{ width: "100%", marginTop: 4 }}
              />
            </label>
            <label>
              <strong>Tên chủ tài khoản</strong>
              <input
                type="text"
                value={form.bank_account_holder}
                onChange={(e) => setForm({ ...form, bank_account_holder: e.target.value })}
                style={{ width: "100%", marginTop: 4 }}
              />
            </label>
            <label>
              <strong>Nội dung chuyển khoản</strong>
              <input
                type="text"
                placeholder="VD: NAP ADS [TEN KHACH]"
                value={form.bank_transfer_note}
                onChange={(e) => setForm({ ...form, bank_transfer_note: e.target.value })}
                style={{ width: "100%", marginTop: 4 }}
              />
            </label>
          </div>

          <div
            style={{
              display: "grid",
              gap: 12,
              gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))",
              paddingTop: 8,
              borderTop: "1px solid #e5e7eb",
            }}
          >
            <label style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <input
                type="checkbox"
                checked={form.cron_enabled}
                onChange={(e) => setForm({ ...form, cron_enabled: e.target.checked })}
              />
              <strong>Bật Cron giám sát</strong>
            </label>
            <label>
              <strong>Chu kỳ quét</strong>
              <select
                value={form.cron_interval_minutes}
                onChange={(e) => setForm({ ...form, cron_interval_minutes: Number(e.target.value) })}
                style={{ width: "100%", marginTop: 4 }}
              >
                <option value={5}>5 phút / lần (Mặc định)</option>
                <option value={10}>10 phút / lần</option>
                <option value={15}>15 phút / lần</option>
                <option value={30}>30 phút / lần</option>
              </select>
            </label>
            <label>
              <strong>Từ giờ (VN)</strong>
              <input
                type="time"
                value={form.cron_active_start}
                onChange={(e) => setForm({ ...form, cron_active_start: e.target.value })}
                style={{ width: "100%", marginTop: 4 }}
              />
            </label>
            <label>
              <strong>Đến giờ (VN)</strong>
              <input
                type="time"
                value={form.cron_active_end}
                onChange={(e) => setForm({ ...form, cron_active_end: e.target.value })}
                style={{ width: "100%", marginTop: 4 }}
              />
            </label>
          </div>

          {err && <p style={{ color: "crimson", margin: 0 }}>{err}</p>}
          {msg && <p style={{ color: "#15803d", margin: 0 }}>{msg}</p>}

          <div>
            <button type="submit" className="btn primary" disabled={saving}>
              {saving ? "Đang lưu…" : "Lưu cấu hình thanh toán & Cron"}
            </button>
          </div>
        </form>
      )}
    </section>
  );
}
