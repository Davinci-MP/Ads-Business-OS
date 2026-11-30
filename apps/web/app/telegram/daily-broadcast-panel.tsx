"use client";

import { useEffect, useState, type FormEvent } from "react";
import { fetchJson, postJson, putJson } from "../../lib/api";

type BroadcastCustomer = {
  id: number;
  name: string;
  telegram_chat_id: string | null;
  telegram_username: string | null;
};

type BroadcastConfig = {
  enabled: boolean;
  send_time: string;
  message_type: string;
  message_template: string;
  recipient_mode: "all" | "selected";
  customer_ids: number[];
  available_customers?: BroadcastCustomer[];
};

const EMPTY_BROADCAST: BroadcastConfig = {
  enabled: false,
  send_time: "09:00",
  message_type: "Thông báo",
  message_template: "Xin chào {customer_name}, chúc bạn một ngày chạy quảng cáo hiệu quả!",
  recipient_mode: "all",
  customer_ids: [],
};

export function DailyBroadcastPanel() {
  const [cfg, setCfg] = useState<BroadcastConfig>(EMPTY_BROADCAST);
  const [customers, setCustomers] = useState<BroadcastCustomer[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    fetchJson<BroadcastConfig>("/telegram/daily-broadcast/config")
      .then((res) => {
        setCfg({
          enabled: res.enabled,
          send_time: res.send_time,
          message_type: res.message_type,
          message_template: res.message_template,
          recipient_mode: res.recipient_mode,
          customer_ids: res.customer_ids || [],
        });
        setCustomers(res.available_customers || []);
      })
      .catch((e) => setErr(e instanceof Error ? e.message : "Không tải được cấu hình gửi tin tự động."))
      .finally(() => setLoading(false));
  }, []);

  async function saveConfig(e: FormEvent) {
    e.preventDefault();
    setSaving(true);
    setMsg(null);
    setErr(null);
    try {
      const saved = await putJson<BroadcastConfig>("/telegram/daily-broadcast/config", cfg);
      setCfg((prev) => ({ ...prev, ...saved }));
      setMsg("Đã lưu cấu hình gửi tin nhắn tự động hàng ngày.");
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Không lưu được cấu hình.");
    } finally {
      setSaving(false);
    }
  }

  async function sendTest(dryRun: boolean) {
    setTesting(true);
    setMsg(null);
    setErr(null);
    try {
      const res = await postJson<{
        status: string;
        eligible: number;
        sent: number;
        queued_outbox: number;
        previews?: Array<{ customer_name: string; html: string }>;
      }>("/telegram/daily-broadcast/test", { dry_run: dryRun });
      if (dryRun) {
        setMsg(`Dry-run: sẽ gửi cho ${res.eligible} khách hàng.`);
      } else {
        setMsg(`Đã gửi test: ${res.sent} thành công, ${res.queued_outbox} vào outbox (trên ${res.eligible} khách).`);
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Không gửi test được.");
    } finally {
      setTesting(false);
    }
  }

  function toggleCustomer(cid: number) {
    setCfg((prev) => {
      const exists = prev.customer_ids.includes(cid);
      return {
        ...prev,
        customer_ids: exists ? prev.customer_ids.filter((id) => id !== cid) : [...prev.customer_ids, cid],
      };
    });
  }

  return (
    <div
      className="min-w-0"
      style={{
        background: "#ffffff",
        border: "1px solid rgba(0,0,0,0.08)",
        borderRadius: 12,
        padding: 20,
        marginBottom: 28,
      }}
    >
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 style={{ fontSize: 16, fontWeight: 700, margin: 0 }}>
            Gửi tin nhắn tự động hàng ngày (Nhắc nhở / Khuyến mãi / Chúc mừng)
          </h2>
          <div style={{ fontSize: 12, color: "#666666", marginTop: 2 }}>
            Tự động gửi theo giờ VN (Asia/Ho_Chi_Minh), hỗ trợ biến <code>{"{customer_name}"}</code> và chống gửi trùng trong ngày.
          </div>
        </div>
      </div>

      {loading ? (
        <p style={{ fontSize: 12, color: "#666666" }}>Đang tải cấu hình…</p>
      ) : (
        <form onSubmit={(e) => void saveConfig(e)} className="grid gap-3">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <label className="flex items-center gap-2 text-xs font-semibold">
              <input
                type="checkbox"
                checked={cfg.enabled}
                onChange={(e) => setCfg({ ...cfg, enabled: e.target.checked })}
              />
              Bật tự động gửi hàng ngày
            </label>
            <label className="text-xs font-semibold">
              Giờ gửi (VN)
              <input
                type="time"
                value={cfg.send_time}
                onChange={(e) => setCfg({ ...cfg, send_time: e.target.value })}
                className="mt-1 block w-full rounded-md border border-slate-300 px-2.5 py-1.5 text-xs"
              />
            </label>
            <label className="text-xs font-semibold">
              Loại thông điệp
              <select
                value={cfg.message_type}
                onChange={(e) => setCfg({ ...cfg, message_type: e.target.value })}
                className="mt-1 block w-full rounded-md border border-slate-300 px-2.5 py-1.5 text-xs"
              >
                <option value="Thông báo">Thông báo</option>
                <option value="Nhắc nhở">Nhắc nhở</option>
                <option value="Chúc mừng">Chúc mừng</option>
                <option value="Khuyến mãi">Khuyến mãi</option>
              </select>
            </label>
          </div>

          <label className="text-xs font-semibold">
            Nội dung tin nhắn mẫu
            <textarea
              rows={3}
              required
              value={cfg.message_template}
              onChange={(e) => setCfg({ ...cfg, message_template: e.target.value })}
              className="mt-1 block w-full rounded-md border border-slate-300 px-2.5 py-1.5 text-xs"
            />
          </label>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="text-xs font-semibold">
              Phạm vi người nhận
              <select
                value={cfg.recipient_mode}
                onChange={(e) =>
                  setCfg({ ...cfg, recipient_mode: e.target.value === "selected" ? "selected" : "all" })
                }
                className="mt-1 block w-full rounded-md border border-slate-300 px-2.5 py-1.5 text-xs"
              >
                <option value="all">Tất cả khách hàng active có Chat ID ({customers.length})</option>
                <option value="selected">Chọn danh sách khách hàng cụ thể</option>
              </select>
            </label>

            {cfg.recipient_mode === "selected" && (
              <div className="max-h-32 overflow-y-auto rounded-md border border-slate-200 p-2 text-xs">
                {customers.length === 0 ? (
                  <span className="text-slate-500">Chưa có khách hàng nào gắn Telegram Chat ID.</span>
                ) : (
                  customers.map((c) => (
                    <label key={c.id} className="flex items-center gap-2 py-0.5">
                      <input
                        type="checkbox"
                        checked={cfg.customer_ids.includes(c.id)}
                        onChange={() => toggleCustomer(c.id)}
                      />
                      <span>
                        {c.name} {c.telegram_username ? `(@${c.telegram_username})` : ""}
                      </span>
                    </label>
                  ))
                )}
              </div>
            )}
          </div>

          {err && <p style={{ color: "crimson", fontSize: 12, margin: 0 }}>{err}</p>}
          {msg && <p style={{ color: "#15803d", fontSize: 12, margin: 0 }}>{msg}</p>}

          <div className="flex flex-wrap gap-2">
            <button type="submit" className="btn primary" disabled={saving}>
              {saving ? "Đang lưu…" : "Lưu cấu hình gửi tin"}
            </button>
            <button type="button" className="btn" disabled={testing} onClick={() => void sendTest(true)}>
              {testing ? "Đang kiểm tra…" : "Xem thử (Dry-run)"}
            </button>
            <button type="button" className="btn" disabled={testing} onClick={() => void sendTest(false)}>
              {testing ? "Đang gửi…" : "Gửi test ngay"}
            </button>
          </div>
        </form>
      )}
    </div>
  );
}
