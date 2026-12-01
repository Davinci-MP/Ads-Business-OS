"use client";

import { useState } from "react";
import { API_BASE } from "../../lib/api";
import type { WorkspaceAudience, WorkspaceIdentity, WorkspaceSettings } from "./types";

const tabs = [
  "Cài đặt chung",
  "Thông tin bảo mật",
  "Popup thông tin",
  "Đồng bộ",
  "Thông báo",
  "Tài khoản",
] as const;

export type SecurityTokensState = {
  eaag: string;
  eaab: string;
  eaai: string;
  eaah: string;
  cookie: string;
};

type SettingsModalProps = {
  audience: WorkspaceAudience;
  settings: WorkspaceSettings;
  onChange: (next: WorkspaceSettings) => void;
  onClose: () => void;
  engineMode?: "api" | "token";
  onChangeEngineMode?: (next: "api" | "token") => void;
  securityTokens?: SecurityTokensState;
  onChangeSecurityTokens?: (next: SecurityTokensState) => void;
  onReloadSecurityTokens?: () => Promise<void>;
  reloadingSecurity?: boolean;
  extKey?: string;
  onSaveExtKey?: (nextKey: string) => Promise<void>;
  staff?: WorkspaceIdentity;
};

export function SettingsModal({
  audience,
  settings,
  onChange,
  onClose,
  engineMode = "api",
  onChangeEngineMode,
  securityTokens = { eaag: "", eaab: "", eaai: "", eaah: "", cookie: "" },
  onChangeSecurityTokens,
  onReloadSecurityTokens,
  reloadingSecurity = false,
  extKey = "",
  onSaveExtKey,
  staff,
}: SettingsModalProps) {
  const [tab, setTab] = useState<(typeof tabs)[number]>("Cài đặt chung");
  const [revealed, setRevealed] = useState<Record<string, boolean>>({});
  const [copiedField, setCopiedField] = useState<string | null>(null);
  const [popupEnabled, setPopupEnabled] = useState(() => {
    if (typeof window === "undefined") return true;
    return window.localStorage.getItem("adsos.popup.enabled") !== "0";
  });
  const [popupPos, setPopupPos] = useState(() => {
    if (typeof window === "undefined") return "bottom-right";
    return window.localStorage.getItem("adsos.popup.position") || "bottom-right";
  });
  const [soundAlert, setSoundAlert] = useState(() => {
    if (typeof window === "undefined") return false;
    return window.localStorage.getItem("adsos.notify.sound") === "1";
  });
  const [keyDraft, setKeyDraft] = useState(extKey);
  const [savingKey, setSavingKey] = useState(false);
  const [keyMsg, setKeyMsg] = useState<string | null>(null);

  function setting(
    key: "compactRows" | "verticalBorders" | "hideCurrency" | "hideBilling" | "expandedLog" | "notifications" | "showSource",
    label: string,
    detail: string
  ) {
    return (
      <label className="flex items-center justify-between gap-4 rounded-xl border border-slate-200 bg-white px-3.5 py-2.5 text-xs">
        <span>
          <strong className="block text-slate-900">{label}</strong>
          <small className="text-slate-500">{detail}</small>
        </span>
        <input
          type="checkbox"
          role="switch"
          checked={settings[key]}
          onChange={(event) => onChange({ ...settings, [key]: event.target.checked })}
          className="h-4 w-4 accent-[#0754C3]"
        />
      </label>
    );
  }

  async function copyVal(field: string, value: string) {
    if (!value) return;
    try {
      await navigator.clipboard.writeText(value);
      setCopiedField(field);
      setTimeout(() => setCopiedField(null), 1600);
    } catch { /* ignore */ }
  }

  const securityFields: Array<{ key: keyof SecurityTokensState; label: string; placeholder: string }> = [
    { key: "eaag", label: "TOKEN EAAG", placeholder: "EAAG..." },
    { key: "eaab", label: "TOKEN EAAB", placeholder: "EAAB..." },
    { key: "eaai", label: "TOKEN EAAI", placeholder: "EAAI..." },
    { key: "eaah", label: "TOKEN EAAH", placeholder: "EAAH..." },
    { key: "cookie", label: "COOKIE", placeholder: "c_user=...; xs=...; datr=..." },
  ];

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Cài đặt Workspace"
    >
      <div className="flex w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xl">
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3.5">
          <h2 className="m-0 text-base font-bold text-slate-900">Cài đặt Workspace</h2>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg px-2 py-1 text-slate-500 hover:bg-slate-100"
            aria-label="Đóng"
          >
            ✕
          </button>
        </div>

        <div className="grid min-h-[420px] grid-cols-1 md:grid-cols-[210px_1fr]">
          {/* Cột trái: 6 tab */}
          <nav className="flex flex-row gap-1 overflow-x-auto border-b border-slate-200 bg-slate-50 p-2.5 md:flex-col md:border-b-0 md:border-r" aria-label="Nhóm cài đặt">
            {tabs.map((name) => {
              const active = name === tab;
              return (
                <button
                  key={name}
                  type="button"
                  aria-pressed={active}
                  onClick={() => setTab(name)}
                  className={`whitespace-nowrap rounded-xl px-3 py-2 text-left text-xs font-semibold transition ${
                    active
                      ? "bg-[#0754C3] text-white shadow-sm"
                      : "text-slate-700 hover:bg-slate-200/70"
                  }`}
                >
                  {name}
                </button>
              );
            })}
          </nav>

          {/* Cột phải: Nội dung tab */}
          <div className="max-h-[70vh] overflow-y-auto p-5 space-y-3">
            {tab === "Cài đặt chung" && (
              <>
                {onChangeEngineMode && (
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-xs">
                    <span>
                      <strong className="block text-slate-900">Nguồn dữ liệu mặc định</strong>
                      <small className="text-slate-500">Chọn API Meta Chính thức hoặc TOKEN (Cookie · EAAG · EAAB).</small>
                    </span>
                    <div className="inline-flex rounded-lg border border-slate-300 bg-white p-0.5 font-semibold">
                      <button
                        type="button"
                        onClick={() => onChangeEngineMode("api")}
                        className={`rounded-md px-2.5 py-1 ${engineMode === "api" ? "bg-[#0754C3] text-white" : "text-slate-600"}`}
                      >
                        API
                      </button>
                      <button
                        type="button"
                        onClick={() => onChangeEngineMode("token")}
                        className={`rounded-md px-2.5 py-1 ${engineMode === "token" ? "bg-[#0754C3] text-white" : "text-slate-600"}`}
                      >
                        TOKEN
                      </button>
                    </div>
                  </div>
                )}
                {setting("compactRows", "Thu gọn dòng", "Giảm khoảng cách theo chiều dọc trong bảng.")}
                {setting("verticalBorders", "Vạch kẻ dọc", "Hiển thị đường phân cách giữa các cột.")}
                {setting("hideCurrency", "Ẩn tiền tệ", "Che các số tiền trên bảng và thanh tổng kết.")}
                <label className="flex items-center justify-between gap-4 rounded-xl border border-slate-200 bg-white px-3.5 py-2.5 text-xs">
                  <span>
                    <strong className="block text-slate-900">Số dòng mỗi trang</strong>
                    <small className="text-slate-500">Áp dụng cho danh sách có phân trang.</small>
                  </span>
                  <select
                    value={settings.pageSize}
                    onChange={(event) => onChange({ ...settings, pageSize: Number(event.target.value) })}
                    className="rounded-lg border border-slate-300 px-2.5 py-1 text-xs"
                  >
                    <option value={25}>25 dòng</option>
                    <option value={50}>50 dòng</option>
                    <option value={100}>100 dòng</option>
                    <option value={200}>200 dòng</option>
                  </select>
                </label>
              </>
            )}

            {tab === "Thông tin bảo mật" && (
              <div className="space-y-3">
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <h3 className="m-0 text-sm font-bold text-slate-900">Thông tin Facebook</h3>
                    <p className="mt-0.5 text-xs text-slate-500">
                      Các thông tin bảo mật, không chia sẻ với bất kỳ ai
                    </p>
                  </div>
                  <button
                    type="button"
                    disabled={reloadingSecurity || !onReloadSecurityTokens}
                    onClick={() => void onReloadSecurityTokens?.()}
                    className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-600 px-3 py-1.5 text-xs font-bold text-white hover:bg-emerald-700 disabled:opacity-50"
                  >
                    <span>↻</span> {reloadingSecurity ? "Đang tải..." : "Tải lại"}
                  </button>
                </div>

                <div className="space-y-2.5">
                  {securityFields.map((f) => {
                    const val = securityTokens[f.key] || "";
                    const isShown = Boolean(revealed[f.key]);
                    return (
                      <div key={f.key} className="space-y-1">
                        <div className="flex items-center justify-between">
                          <label className="text-[11px] font-bold uppercase tracking-wide text-slate-600">
                            {f.label}
                          </label>
                          <button
                            type="button"
                            disabled={!val}
                            onClick={() => void copyVal(f.key, val)}
                            className="text-[11px] font-semibold text-[#0754C3] hover:underline disabled:text-slate-400"
                          >
                            {copiedField === f.key ? "Đã copy ✓" : "Copy"}
                          </button>
                        </div>
                        <div className="flex items-center gap-1.5">
                          <input
                            type={isShown ? "text" : "password"}
                            value={val}
                            onChange={(e) =>
                              onChangeSecurityTokens?.({ ...securityTokens, [f.key]: e.target.value })
                            }
                            placeholder={f.placeholder}
                            className="h-9 flex-1 rounded-xl border border-slate-300 bg-slate-50 px-3 font-mono text-xs text-slate-800 focus:border-[#0754C3] focus:bg-white focus:outline-none"
                          />
                          <button
                            type="button"
                            onClick={() => setRevealed((prev) => ({ ...prev, [f.key]: !prev[f.key] }))}
                            className="flex h-9 w-9 items-center justify-center rounded-xl border border-slate-300 bg-white text-slate-600 hover:bg-slate-50"
                            title={isShown ? "Ẩn giá trị" : "Hiện giá trị"}
                            aria-label={isShown ? `Ẩn ${f.label}` : `Hiện ${f.label}`}
                          >
                            {isShown ? "🙈" : "👁"}
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>

                {audience === "staff" &&
                  setting("hideBilling", "Ẩn thông tin thẻ trên bảng", "Ẩn cột thẻ thanh toán trên bảng TKQC.")}
              </div>
            )}

            {tab === "Popup thông tin" && (
              <>
                <label className="flex items-center justify-between gap-4 rounded-xl border border-slate-200 bg-white px-3.5 py-2.5 text-xs">
                  <span>
                    <strong className="block text-slate-900">Popup nổi trên Facebook Ads Manager</strong>
                    <small className="text-slate-500">Hiển thị bảng thông tin nhanh khi mở Ads Manager / Billing.</small>
                  </span>
                  <input
                    type="checkbox"
                    role="switch"
                    checked={popupEnabled}
                    onChange={(e) => {
                      const next = e.target.checked;
                      setPopupEnabled(next);
                      window.localStorage.setItem("adsos.popup.enabled", next ? "1" : "0");
                    }}
                    className="h-4 w-4 accent-[#0754C3]"
                  />
                </label>
                <label className="flex items-center justify-between gap-4 rounded-xl border border-slate-200 bg-white px-3.5 py-2.5 text-xs">
                  <span>
                    <strong className="block text-slate-900">Vị trí Popup nổi</strong>
                    <small className="text-slate-500">Vị trí neo trên màn hình Ads Manager.</small>
                  </span>
                  <select
                    value={popupPos}
                    onChange={(e) => {
                      setPopupPos(e.target.value);
                      window.localStorage.setItem("adsos.popup.position", e.target.value);
                    }}
                    className="rounded-lg border border-slate-300 px-2.5 py-1 text-xs"
                  >
                    <option value="bottom-right">Góc dưới phải</option>
                    <option value="top-right">Góc trên phải</option>
                  </select>
                </label>
                {setting("expandedLog", "Mở sẵn chi tiết Log", "Hiện các dòng chi tiết khi mở Log của tài sản.")}
              </>
            )}

            {tab === "Đồng bộ" && (
              <div className="space-y-3">
                <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-xs space-y-2">
                  <strong className="block text-slate-900">Key Extension cá nhân (X-Extension-Key)</strong>
                  <div className="flex items-center gap-2">
                    <input
                      type="password"
                      value={keyDraft}
                      onChange={(e) => setKeyDraft(e.target.value)}
                      placeholder="adsos_ext_..."
                      className="h-8 flex-1 rounded-lg border border-slate-300 bg-white px-2.5 font-mono text-xs"
                    />
                    {onSaveExtKey && (
                      <button
                        type="button"
                        disabled={savingKey}
                        onClick={async () => {
                          setSavingKey(true);
                          setKeyMsg(null);
                          try {
                            await onSaveExtKey(keyDraft.trim());
                            setKeyMsg("Đã cập nhật Key Extension.");
                          } catch (err) {
                            setKeyMsg(err instanceof Error ? err.message : "Key không hợp lệ.");
                          } finally {
                            setSavingKey(false);
                          }
                        }}
                        className="rounded-lg bg-[#0754C3] px-3 py-1.5 font-semibold text-white hover:bg-[#0645a3] disabled:opacity-50"
                      >
                        {savingKey ? "Đang lưu..." : "Lưu Key"}
                      </button>
                    )}
                  </div>
                  {keyMsg && <div className="text-[11px] font-medium text-slate-700">{keyMsg}</div>}
                </div>
                <label className="flex items-center justify-between gap-4 rounded-xl border border-slate-200 bg-white px-3.5 py-2.5 text-xs">
                  <span>
                    <strong className="block text-slate-900">Tự làm mới bảng</strong>
                    <small className="text-slate-500">Tải lại dữ liệu đã đồng bộ khi Workspace đang hiển thị.</small>
                  </span>
                  <select
                    value={settings.refreshSeconds}
                    onChange={(event) => onChange({ ...settings, refreshSeconds: Number(event.target.value) })}
                    className="rounded-lg border border-slate-300 px-2.5 py-1 text-xs"
                  >
                    <option value={0}>Thủ công</option>
                    <option value={30}>30 giây</option>
                    <option value={60}>1 phút</option>
                    <option value={120}>2 phút</option>
                  </select>
                </label>
                <div className="rounded-xl border border-slate-200 bg-white px-3.5 py-2.5 text-xs">
                  <strong className="block text-slate-900">URL Máy chủ API</strong>
                  <code className="mt-1 block font-mono text-[11px] text-slate-600">{API_BASE}</code>
                </div>
              </div>
            )}

            {tab === "Thông báo" && (
              <>
                {setting("notifications", "Hiện thông báo thành công", "Hiện kết quả thao tác ngay phía trên bảng.")}
                <label className="flex items-center justify-between gap-4 rounded-xl border border-slate-200 bg-white px-3.5 py-2.5 text-xs">
                  <span>
                    <strong className="block text-slate-900">Âm thanh cảnh báo</strong>
                    <small className="text-slate-500">Phát âm thanh ngắn khi quét xong hoặc có TKQC lỗi.</small>
                  </span>
                  <input
                    type="checkbox"
                    role="switch"
                    checked={soundAlert}
                    onChange={(e) => {
                      const next = e.target.checked;
                      setSoundAlert(next);
                      window.localStorage.setItem("adsos.notify.sound", next ? "1" : "0");
                    }}
                    className="h-4 w-4 accent-[#0754C3]"
                  />
                </label>
              </>
            )}

            {tab === "Tài khoản" && (
              <div className="space-y-3">
                <div className="rounded-xl border border-slate-200 bg-slate-50 p-3.5 text-xs space-y-1">
                  <div className="text-[11px] font-bold uppercase tracking-wide text-slate-500">Phiên đang sử dụng</div>
                  <div className="text-sm font-bold text-slate-900">{staff?.name || "Tài khoản Workspace"}</div>
                  <div className="text-slate-600">Vai trò: <strong>{staff?.detail || audience}</strong></div>
                </div>
                {audience === "staff" && setting("showSource", "Hiện VIA nguồn", "Hiện cột hồ sơ đã đồng bộ từng tài sản.")}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
