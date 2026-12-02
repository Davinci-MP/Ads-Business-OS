"use client";

import Link from "next/link";
import { AccessTierPanel } from "./access-tier-panel";
import { useCallback, useEffect, useRef, useState } from "react";
import { PageHeading } from "../../components/admin-ui";
import { useUiPreferences } from "../../components/ui-preferences";
import { AiProvidersPanel } from "../../components/AiProvidersPanel";
import { fetchJson, postJson, putJson } from "../../lib/api";
import { DEFAULT_FX_RATES } from "../../lib/currency";
import {
  EMPTY_REALTIME_CONFIG,
  RealtimeMonitorConfigPanel,
  type RealtimeConfig,
} from "./realtime-monitor-panel";

type MetaCheck = {
  mode: string;
  api_version: string;
  accounts_accessible: number;
  accounts: string[];
  ok: boolean;
  error: string | null;
};

type LatestBalance = {
  balance: string | null;
  read_at: string | null;
  source: string | null;
  note: string | null;
};

type Wallet = {
  id: number;
  wallet_name: string;
  wallet_address: string;
  network: string;
  contract: string;
  auto_sync: boolean;
  last_checked_at: string | null;
  last_ok_at: string | null;
  last_error: string | null;
  latest_balance: LatestBalance | null;
};

type WalletConfig = {
  mode_live: boolean;
  wallet: Wallet | null;
  env_wallet_configured: boolean;
  network: string;
  contract: string;
  disclaimers: string[];
};

type VerifyResult = {
  ok: boolean;
  balance: string | null;
  read_at: string | null;
  note: string | null;
  error?: string;
  saved_wallet_address?: string | null;
};

type SavedResult = { saved: boolean; wallet_address: string; verified: boolean };
type ReadResult = { balance: string | null; read_at: string | null; note: string | null };

type MetaAccountItem =
  | string
  | {
      meta_ad_account_id?: string;
      name?: string;
      timezone_name?: string;
      currency?: string;
    };

type ConfigTab = "meta_sheets" | "payments" | "cron" | "system" | "ai_providers";

function formatMetaAccount(acc: MetaAccountItem): string {
  if (typeof acc === "string") return acc.replace(/\bact_(\d+)/g, "$1");
  if (!acc || typeof acc !== "object") return String(acc ?? "");
  const id = String(acc.meta_ad_account_id || "").replace(/^act_/, "");
  const name = acc.name ? `${String(acc.name)} (${id})` : id;
  const meta = [acc.currency, acc.timezone_name].filter(Boolean).map(String).join(" · ");
  return meta ? `${name} — ${meta}` : name;
}

function getMetaAccountKey(acc: MetaAccountItem, index: number): string {
  if (typeof acc === "string") return `${acc}-${index}`;
  return String(acc?.meta_ad_account_id || `acc-${index}`);
}

function normalizeMetaCheckResponse(raw: unknown): MetaCheck {
  const obj = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
  const rawList = Array.isArray(obj.accounts_accessible)
    ? obj.accounts_accessible
    : Array.isArray(obj.sample_accounts)
      ? obj.sample_accounts
      : Array.isArray(obj.accounts)
        ? obj.accounts
        : [];
  const accounts = rawList.map((item) => formatMetaAccount(item as MetaAccountItem)).filter(Boolean);
  const count =
    typeof obj.accounts_accessible === "number" ? obj.accounts_accessible : accounts.length;
  return {
    mode: String(obj.mode ?? ""),
    api_version: String(obj.api_version ?? ""),
    accounts_accessible: count,
    accounts,
    ok: Boolean(obj.ok),
    error: obj.error != null ? String(obj.error) : null,
  };
}

export default function ConfigPage() {
  const { fxRates, updatePreferences } = useUiPreferences();
  const [fxMonth, setFxMonth] = useState<string>(() => new Date().toISOString().slice(0, 7));
  const [fxDraft, setFxDraft] = useState<Record<string, string>>({
    USD: String(fxRates.USD ?? DEFAULT_FX_RATES.USD),
    GBP: String(fxRates.GBP ?? DEFAULT_FX_RATES.GBP),
    EUR: String(fxRates.EUR ?? DEFAULT_FX_RATES.EUR),
    THB: String(fxRates.THB ?? DEFAULT_FX_RATES.THB),
  });
  const [fxSaving, setFxSaving] = useState(false);
  const [fxSavedMsg, setFxSavedMsg] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    fetchJson<{ month: string; fx_rates: Record<string, number> }>(`/preferences/monthly-rates?month=${encodeURIComponent(fxMonth)}`)
      .then((res) => {
        if (!active || !res?.fx_rates) return;
        setFxDraft({
          USD: String(res.fx_rates.USD ?? DEFAULT_FX_RATES.USD),
          GBP: String(res.fx_rates.GBP ?? DEFAULT_FX_RATES.GBP),
          EUR: String(res.fx_rates.EUR ?? DEFAULT_FX_RATES.EUR),
          THB: String(res.fx_rates.THB ?? DEFAULT_FX_RATES.THB),
        });
      })
      .catch(() => {
        if (!active) return;
        setFxDraft({
          USD: String(fxRates.USD ?? DEFAULT_FX_RATES.USD),
          GBP: String(fxRates.GBP ?? DEFAULT_FX_RATES.GBP),
          EUR: String(fxRates.EUR ?? DEFAULT_FX_RATES.EUR),
          THB: String(fxRates.THB ?? DEFAULT_FX_RATES.THB),
        });
      });
    return () => { active = false; };
  }, [fxMonth, fxRates]);

  async function saveFxRates() {
    setFxSaving(true);
    setFxSavedMsg(null);
    try {
      const nextRates: Record<string, number> = { VND: 1 };
      for (const code of ["USD", "GBP", "EUR", "THB"] as const) {
        const parsed = Number(fxDraft[code]);
        nextRates[code] = Number.isFinite(parsed) && parsed > 0 ? parsed : DEFAULT_FX_RATES[code];
      }
      await putJson("/preferences/monthly-rates", { month: fxMonth, fx_rates: nextRates });
      const currentMonth = new Date().toISOString().slice(0, 7);
      if (fxMonth === currentMonth) {
        await updatePreferences({ fx_rates: nextRates });
      }
      setFxSavedMsg(`Đã lưu tỷ giá cho tháng ${fxMonth}.`);
    } catch (err) {
      setFxSavedMsg(err instanceof Error ? `Lỗi: ${err.message}` : "Không thể lưu tỷ giá.");
    } finally {
      setFxSaving(false);
    }
  }
  const [activeTab, setActiveTab] = useState<ConfigTab>("meta_sheets");
  const [check, setCheck] = useState<MetaCheck | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [rtConfig, setRtConfig] = useState<RealtimeConfig>(EMPTY_REALTIME_CONFIG);

  const runCheck = useCallback(async () => {
    setBusy(true);
    setError(null);
    try {
      const raw = await fetchJson<unknown>("/meta-sync/check");
      const data = normalizeMetaCheckResponse(raw);
      setCheck(data);
      if (!data.ok && data.error) setError(data.error);
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e);
      setError(message);
      setCheck(null);
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void runCheck();
    fetchJson<RealtimeConfig>("/telegram/realtime-config")
      .then((res) => {
        if (res && typeof res === "object") {
          setRtConfig({
            ...EMPTY_REALTIME_CONFIG,
            ...res,
            cron_interval_minutes: Number(res.cron_interval_minutes) || 5,
          });
        }
      })
      .catch(() => {});
  }, [runCheck]);

  // ===== Ví USDT TRC20 =====
  const [config, setConfig] = useState<WalletConfig | null>(null);
  const [walletError, setWalletError] = useState<string | null>(null);
  const [walletMsg, setWalletMsg] = useState<string | null>(null);
  const [conflict, setConflict] = useState<string | null>(null);
  const [verifying, setVerifying] = useState(false);
  const [saving, setSaving] = useState(false);
  const [reading, setReading] = useState(false);
  const [wName, setWName] = useState("Ví chung USDT TRC20");
  const [wAddr, setWAddr] = useState("TPVT4NSNjCCEeaR5FpAq3Q9g65hXF8Uh9r");
  const [verifyResult, setVerifyResult] = useState<VerifyResult | null>(null);
  const loadedOnce = useRef(false);

  const loadWallet = useCallback(async () => {
    setWalletError(null);
    try {
      const data = await fetchJson<WalletConfig>("/usdt/wallet");
      setConfig(data);
      if (data.wallet && !loadedOnce.current) {
        loadedOnce.current = true;
        setWName(data.wallet.wallet_name);
        setWAddr(data.wallet.wallet_address);
      }
    } catch (e) {
      setWalletError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void loadWallet();
  }, [loadWallet]);

  const verify = useCallback(async () => {
    setVerifying(true);
    setWalletMsg(null);
    setConflict(null);
    setWalletError(null);
    setVerifyResult(null);
    try {
      const result = await postJson<VerifyResult>("/usdt/wallet/verify", { address: wAddr });
      setVerifyResult(result);
      setWalletMsg("Kiểm tra kết nối THÀNH CÔNG. Bấm Lưu để lưu địa chỉ theo dõi.");
    } catch (e) {
      const msg = (e as Error).message;
      setWalletError(msg);
      setVerifyResult({ ok: false, balance: null, read_at: null, note: null, error: msg });
    } finally {
      setVerifying(false);
    }
  }, [wAddr]);

  const save = useCallback(async () => {
    setSaving(true);
    setWalletMsg(null);
    setConflict(null);
    setWalletError(null);
    try {
      const res = await postJson<SavedResult>("/usdt/wallet", { wallet_name: wName, address: wAddr });
      setWalletMsg(`Đã lưu ví ${res.wallet_address} (đã kiểm tra kết nối).`);
      loadedOnce.current = false;
      await loadWallet();
    } catch (e) {
      const message = (e as Error).message;
      if (message.includes("Đã có ví khác được theo dõi") || message.includes("409")) {
        setConflict(message);
      } else {
        setWalletError(message);
      }
    } finally {
      setSaving(false);
    }
  }, [wAddr, wName, loadWallet]);

  const toggleSync = useCallback(
    async (next: boolean) => {
      setWalletMsg(null);
      setWalletError(null);
      try {
        await fetch("/api/v1/usdt/wallet", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ auto_sync: next }),
        });
        setWalletMsg(next ? "Đã BẬT tự đồng bộ." : "Đã TẮT tự đồng bộ.");
        await loadWallet();
      } catch (e) {
        setWalletError((e as Error).message);
      }
    },
    [loadWallet]
  );

  const readBalance = useCallback(async () => {
    setReading(true);
    setWalletMsg(null);
    setWalletError(null);
    try {
      const res = await postJson<ReadResult>("/usdt/wallet/read-balance", {});
      setWalletMsg(
        res.balance == null
          ? `Đã kiểm tra (${res.read_at}) — chưa có dữ liệu USDT trên ví; không giả 0.`
          : `Số dư hiện tại: ${res.balance} USDT (lúc ${res.read_at}).`
      );
      await loadWallet();
    } catch (e) {
      setWalletError(`Không đọc được số dư: ${(e as Error).message}`);
    } finally {
      setReading(false);
    }
  }, [loadWallet]);

  const fmtAt = (iso?: string | null) => {
    if (!iso) return "—";
    try {
      const d = new Date(iso);
      return Number.isNaN(d.getTime())
        ? "—"
        : d.toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" });
    } catch {
      return "—";
    }
  };

  const hasAgencyPay = Boolean(rtConfig.usdt_trc20_address || rtConfig.bank_account_number);

  return (
    <div className="min-w-0 space-y-5">
      {/* Tầng 1: Header gọn */}
      <PageHeading
        eyebrow="HỆ THỐNG & TÍCH HỢP"
        title="Cài đặt Hệ thống & Kết nối"
        description="Quản lý kết nối Meta Marketing API, Google Sheets, thanh toán Agency và lịch Cron giám sát realtime."
        actions={
          <div className="flex flex-wrap gap-2">
            <Link className="btn" href="/telegram">
              Cấu hình Bot Telegram ↗
            </Link>
            <button
              type="button"
              className="btn primary"
              disabled={busy}
              onClick={() => {
                void runCheck();
                void loadWallet();
              }}
            >
              {busy ? "Đang kiểm tra…" : "↻ Kiểm tra kết nối"}
            </button>
          </div>
        }
      />

      {/* Tầng 2: 4 thẻ trạng thái nhanh */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <article className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-700 dark:bg-slate-900">
          <div className="text-xs font-bold uppercase tracking-wider text-slate-500">Meta Marketing API</div>
          <div className="mt-1.5 text-lg font-extrabold tabular-nums text-slate-900 dark:text-slate-50">
            {check?.ok ? "Đã kết nối" : "Chưa kết nối"}{" "}
            <span className="text-sm font-semibold text-blue-600">
              · {check?.accounts_accessible ?? 0} TKQC
            </span>
          </div>
          <div className="mt-1 text-xs text-slate-500">
            Mode: {check?.mode || "—"} · {check?.api_version || "v26.0"}
          </div>
        </article>

        <article className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-700 dark:bg-slate-900">
          <div className="text-xs font-bold uppercase tracking-wider text-slate-500">Google Sheets</div>
          <div className="mt-1.5 text-lg font-extrabold text-slate-900 dark:text-slate-50">
            Chế độ chỉ đọc
          </div>
          <div className="mt-1 text-xs text-slate-500">
            <Link href="/sheets" className="font-semibold text-blue-600 hover:underline">
              Mở trang đối soát Sheets →
            </Link>
          </div>
        </article>

        <article className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-700 dark:bg-slate-900">
          <div className="text-xs font-bold uppercase tracking-wider text-slate-500">Ví &amp; Thanh toán</div>
          <div className="mt-1.5 text-lg font-extrabold tabular-nums text-slate-900 dark:text-slate-50">
            {config?.wallet ? "Đã gắn ví TRC20" : "Chưa gắn ví"}
          </div>
          <div className="mt-1 text-xs text-slate-500">
            {hasAgencyPay ? "Đã cài TRC20 / Bank nhắc nạp" : "Chưa cài thông tin nhận nạp"}
          </div>
        </article>

        <article className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-700 dark:bg-slate-900">
          <div className="text-xs font-bold uppercase tracking-wider text-slate-500">Cron Giám sát Realtime</div>
          <div className="mt-1.5 text-lg font-extrabold tabular-nums text-slate-900 dark:text-slate-50">
            {rtConfig.cron_enabled ? `Đang BẬT (${rtConfig.cron_interval_minutes}p)` : "Đang TẮT"}
          </div>
          <div className="mt-1 text-xs text-slate-500 tabular-nums">
            Khung giờ VN: {rtConfig.cron_active_start} – {rtConfig.cron_active_end}
          </div>
        </article>
      </div>

      {/* Thanh chọn 4 Tab */}
      <div className="flex flex-wrap gap-2 border-b border-slate-200 pb-2 dark:border-slate-700">
        {(
          [
            { id: "meta_sheets", label: "1. Meta & Google Sheets" },
            { id: "payments", label: "2. Thanh toán & Ví Sàn" },
            { id: "cron", label: "3. Cron & Giám sát Realtime" },
            { id: "system", label: "4. Hệ thống & Lưu ý" },
            { id: "ai_providers", label: "5. AI Copilot & API Keys" },
          ] as Array<{ id: ConfigTab; label: string }>
        ).map((tab) => (
          <button
            key={tab.id}
            type="button"
            onClick={() => setActiveTab(tab.id)}
            className={`btn ${activeTab === tab.id ? "primary" : ""}`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {/* TAB 1: Meta & Google Sheets */}
      {activeTab === "meta_sheets" && (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <AccessTierPanel />
          <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-700 dark:bg-slate-900">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="m-0 text-base font-bold">Kiểm tra quyền Meta Marketing API</h2>
              <button type="button" className="btn" onClick={() => void runCheck()} disabled={busy}>
                {busy ? "Đang kiểm…" : "Kiểm tra lại"}
              </button>
            </div>
            <p className="mt-1 text-xs text-slate-500">
              Endpoint <code>GET /api/v1/meta-sync/check</code> — không fallback mock khi live lỗi.
            </p>
            {error && <p className="text-xs font-semibold text-rose-600">{error}</p>}
            {check && (
              <ul className="mt-3 space-y-1 text-xs">
                <li>
                  Mode: <b>{check.mode}</b> · API: <b>{check.api_version}</b>
                </li>
                <li>
                  Quyền <code>ads_read</code>: <b>{check.ok ? "OK" : "LỖI"}</b>
                </li>
                <li>
                  Số ad account truy cập được: <b className="tabular-nums">{check.accounts_accessible}</b>
                </li>
              </ul>
            )}
            {check && check.accounts.length > 0 && (
              <details className="mt-3">
                <summary className="cursor-pointer text-xs font-semibold text-blue-600">
                  Xem danh sách {check.accounts.length} tài khoản mẫu
                </summary>
                <ul className="mt-2 max-h-[220px] space-y-1 overflow-y-auto rounded-lg border border-slate-200 p-2 text-xs dark:border-slate-700">
                  {check.accounts.map((accLabel, idx) => (
                    <li key={getMetaAccountKey(accLabel, idx)}>{accLabel}</li>
                  ))}
                </ul>
              </details>
            )}
          </section>

          <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-700 dark:bg-slate-900">
            <h2 className="m-0 text-base font-bold">Google Sheets (Chỉ đọc)</h2>
            <p className="mt-2 text-xs text-slate-600 dark:text-slate-300">
              Service Account đọc qua biến môi trường <code>ADSOS_GOOGLE_SERVICE_ACCOUNT_FILE</code> hoặc cấu hình tích hợp ở trang Cài đặt.
            </p>
            <div className="mt-4 flex flex-wrap gap-2">
              <Link className="btn primary" href="/sheets">
                Mở &amp; Kiểm tra Sheets ↗
              </Link>
              <Link className="btn" href="/settings">
                Cài đặt Tích hợp ↗
              </Link>
            </div>
          </section>
        </div>
      )}

      {/* TAB 2: Thanh toán & Ví Sàn */}
      {activeTab === "payments" && (
        <div className="grid gap-4">
          <RealtimeMonitorConfigPanel section="payments" onLoadedOrSaved={setRtConfig} />

          <section
            id="usdt-wallet"
            className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-700 dark:bg-slate-900"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="m-0 text-base font-bold">Ví USDT TRC20 On-chain (TRON Mainnet)</h2>
              <Link href="/config/wallets" className="btn">
                Ví &amp; tài khoản sàn — Binance ↗
              </Link>
            </div>
            <p className="mt-1 text-xs text-slate-500">
              Chỉ ĐỌC số dư on-chain, không yêu cầu private key / seed phrase.
            </p>
            {walletError && (
              <p className="text-xs font-semibold text-rose-600" role="alert">
                {walletError}{" "}
                <button type="button" className="underline" onClick={() => void loadWallet()}>
                  Thử lại
                </button>
              </p>
            )}
            {conflict && (
              <p className="text-xs font-semibold text-rose-600" role="alert">
                {conflict}
              </p>
            )}
            {walletMsg && <p className="text-xs font-semibold text-emerald-600">{walletMsg}</p>}

            {config?.wallet == null ? (
              <div className="mt-3 grid gap-3">
                <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                  <label className="grid gap-1 text-xs font-semibold">
                    <span>Tên ví</span>
                    <input value={wName} onChange={(e) => setWName(e.target.value)} className="w-full" />
                  </label>
                  <label className="grid gap-1 text-xs font-semibold">
                    <span>Địa chỉ công khai (TRON)</span>
                    <input value={wAddr} onChange={(e) => setWAddr(e.target.value)} className="w-full" />
                  </label>
                </div>
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    className="btn"
                    onClick={() => void verify()}
                    disabled={verifying || !wAddr.trim()}
                  >
                    {verifying ? "Đang kiểm tra…" : "Kiểm tra kết nối"}
                  </button>
                  <button
                    type="button"
                    className="btn primary"
                    onClick={() => void save()}
                    disabled={saving || !wAddr.trim()}
                  >
                    {saving ? "Đang lưu…" : "Lưu ví"}
                  </button>
                </div>
                {verifyResult && (
                  <p className="text-xs">
                    {verifyResult.ok ? "Kết nối OK" : "Kết nối THẤT BẠI"}
                    {verifyResult.balance == null
                      ? " — chưa có dữ liệu USDT (không giả 0)"
                      : ` — số dư: ${verifyResult.balance} USDT`}
                    {verifyResult.read_at ? ` (lúc ${fmtAt(verifyResult.read_at)})` : ""}
                  </p>
                )}
              </div>
            ) : (
              <div className="mt-3 space-y-2 text-xs">
                <div>
                  Tên ví: <b>{config.wallet.wallet_name}</b> · Địa chỉ:{" "}
                  <code>{config.wallet.wallet_address}</code>
                </div>
                <div>
                  Số dư USDT:{" "}
                  <b className="tabular-nums">
                    {typeof config.wallet.latest_balance?.balance === "object"
                      ? "—"
                      : (config.wallet.latest_balance?.balance ?? "—")}
                  </b>{" "}
                  · Đọc lúc: {fmtAt(config.wallet.latest_balance?.read_at)} · Trạng thái:{" "}
                  <b>{config.wallet.last_error ? "LỖI" : config.wallet.last_ok_at ? "OK" : "CHƯA ĐỌC"}</b>
                </div>
                <div className="flex flex-wrap items-center gap-3 pt-1">
                  <label className="flex items-center gap-2 font-semibold">
                    <input
                      type="checkbox"
                      checked={config.wallet.auto_sync}
                      onChange={(e) => void toggleSync(e.target.checked)}
                    />
                    <span>Tự đồng bộ số dư ({config.wallet.auto_sync ? "ĐANG BẬT" : "TẮT"})</span>
                  </label>
                  <button type="button" className="btn" onClick={() => void readBalance()} disabled={reading}>
                    {reading ? "Đang đọc…" : "Cập nhật số dư"}
                  </button>
                  <button type="button" className="btn" onClick={() => void loadWallet()}>
                    Tải lại
                  </button>
                </div>
              </div>
            )}
          </section>
        </div>
      )}

      {/* TAB 3: Cron & Giám sát Realtime */}
      {activeTab === "cron" && (
        <div className="grid gap-4">
          <RealtimeMonitorConfigPanel section="cron" onLoadedOrSaved={setRtConfig} />
          <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-700 dark:bg-slate-900">
            <h3 className="m-0 text-sm font-bold">Cơ chế cảnh báo tự động theo chu kỳ Cron</h3>
            <ul className="mt-2 space-y-1 text-xs text-slate-600 dark:text-slate-300">
              <li>• Nhắc nạp tiền: Tính ngân sách thực tế = Số dư Sheet − Tiền trôi Meta − Phí dịch vụ, chỉ gửi chat riêng (private) cho khách hàng.</li>
              <li>• Phát hiện campaign mới &amp; chống set trộm ads: Đối chiếu khung giờ VN &amp; từ khóa tên camp quen thuộc, gửi Admin kèm nút Tạm dừng / Chính chủ.</li>
            </ul>
          </section>
        </div>
      )}

      {/* TAB 4: Hệ thống & Lưu ý */}
      {activeTab === "system" && (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-700 dark:bg-slate-900">
            <h2 className="m-0 text-base font-bold">Tham số vận hành mặc định</h2>
            <ul className="mt-3 space-y-1.5 text-xs text-slate-600 dark:text-slate-300">
              <li>• Múi giờ chuẩn đối soát &amp; scheduler: <b>Asia/Ho_Chi_Minh</b> (checkpoint 09:00).</li>
              <li>• Phí dịch vụ mặc định: <b>4%</b> (khoản riêng, không gộp vào chi tiêu Meta).</li>
              <li>• Tính toán tiền tệ: <b>Decimal (ROUND_HALF_UP)</b>, tách riêng từng loại tiền tệ.</li>
            </ul>
            <div className="mt-4 flex flex-wrap gap-2">
              <Link className="btn primary" href="/telegram">
                Mở cấu hình Bot Telegram ↗
              </Link>
              <Link className="btn" href="/settings">
                Cài đặt chung ↗
              </Link>
            </div>
          </section>

          <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-700 dark:bg-slate-900">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="m-0 text-base font-bold">Tỷ giá quy đổi tiền tệ (→ VND)</h2>
              <label className="flex items-center gap-1.5 text-xs font-semibold text-slate-600 dark:text-slate-300">
                <span>Tháng áp dụng:</span>
                <input
                  type="month"
                  value={fxMonth}
                  onChange={(e) => { if (e.target.value) setFxMonth(e.target.value); }}
                  className="rounded-md border border-slate-300 bg-white px-2 py-1 text-xs font-bold dark:border-slate-700 dark:bg-slate-800"
                />
              </label>
            </div>
            <p className="mt-1 text-xs text-slate-500">
              Cấu hình riêng cho từng tháng (đổi tỷ giá tháng mới không làm lệch số liệu đã chốt của các tháng trước).
            </p>
            <div className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-4">
              {(["USD", "GBP", "EUR", "THB"] as const).map((code) => (
                <label key={code} className="block text-xs">
                  <span className="font-semibold text-slate-600 dark:text-slate-300">1 {code} = (VND)</span>
                  <input
                    type="number"
                    min={1}
                    step="1"
                    className="input mt-1 w-full"
                    value={fxDraft[code] ?? ""}
                    onChange={(e) => setFxDraft((prev) => ({ ...prev, [code]: e.target.value }))}
                  />
                </label>
              ))}
            </div>
            <div className="mt-3 flex items-center gap-3">
              <button type="button" className="btn primary" disabled={fxSaving} onClick={() => void saveFxRates()}>
                {fxSaving ? "Đang lưu..." : "Lưu tỷ giá"}
              </button>
              {fxSavedMsg ? <span className="text-xs font-medium text-emerald-600">{fxSavedMsg}</span> : null}
            </div>
          </section>

          <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-700 dark:bg-slate-900">
            <h2 className="m-0 text-base font-bold">Lưu ý an toàn &amp; đối soát</h2>
            <details className="mt-3" open>
              <summary className="cursor-pointer text-xs font-semibold">Danh sách quy tắc bảo mật tích hợp</summary>
              <ul className="mt-2 space-y-1 text-xs text-slate-600 dark:text-slate-300">
                {(Array.isArray(config?.disclaimers) ? config.disclaimers : []).map((d, idx) => (
                  <li key={`${idx}-${String(d)}`}>{String(d)}</li>
                ))}
              </ul>
            </details>
          </section>
        </div>
      )}

      {activeTab === "ai_providers" && <AiProvidersPanel />}
    </div>
  );
}
