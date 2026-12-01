"use client";

import { useEffect, useState } from "react";
import { getBridgeToken, resetBridgeToken } from "@/lib/api";

type BridgeTokenModalProps = {
  open: boolean;
  onClose: () => void;
};

export function BridgeTokenModal({ open, onClose }: BridgeTokenModalProps) {
  const [token, setToken] = useState("");
  const [loading, setLoading] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    let alive = true;
    setLoading(true);
    setError(null);
    setCopied(false);
    getBridgeToken()
      .then((res) => {
        if (alive) setToken(res.bridge_token);
      })
      .catch((err) => {
        if (alive) setError(err instanceof Error ? err.message : "Không tải được Bridge Token.");
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [open]);

  if (!open) return null;

  async function handleCopy() {
    if (!token) return;
    try {
      await navigator.clipboard.writeText(token);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setError("Không copy được vào clipboard.");
    }
  }

  async function handleReset() {
    if (!window.confirm("Tạo lại VIA Bridge Token? Token cũ trên các Chrome Profile sẽ ngừng hoạt động.")) return;
    setResetting(true);
    setError(null);
    try {
      const res = await resetBridgeToken();
      setToken(res.bridge_token);
      setCopied(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không tạo lại được Bridge Token.");
    } finally {
      setResetting(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4" role="dialog" aria-modal="true">
      <div className="w-full max-w-lg rounded-2xl border border-slate-200 bg-white p-5 shadow-xl">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h3 className="text-base font-bold text-slate-900">VIA Bridge Token (Extension ADS)</h3>
            <p className="mt-1 text-xs text-slate-500">
              Dán token này vào Extension trên các Chrome Profile chứa VIA để quét và đồng bộ TKQC về CRM mà không cần đăng nhập tài khoản Admin.
            </p>
          </div>
          <button type="button" onClick={onClose} className="rounded-lg px-2 py-1 text-slate-500 hover:bg-slate-100">
            ✕
          </button>
        </div>

        <div className="mt-4 space-y-3">
          <div className="rounded-xl border border-slate-200 bg-slate-50 p-3">
            <div className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">X-Bridge-Token</div>
            <div className="mt-1.5 flex items-center gap-2">
              <code className="flex-1 overflow-x-auto rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-mono text-slate-800 select-all">
                {loading ? "Đang tải..." : token || "—"}
              </code>
              <button
                type="button"
                disabled={!token || loading}
                onClick={() => void handleCopy()}
                className="rounded-lg bg-[#0754C3] px-3 py-2 text-xs font-semibold text-white hover:bg-[#0645a3] disabled:opacity-50"
              >
                {copied ? "Đã copy" : "Copy"}
              </button>
            </div>
          </div>

          {error && <p className="rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-700">{error}</p>}

          <div className="rounded-xl border border-amber-200 bg-amber-50/70 px-3 py-2 text-xs text-amber-900">
            Token này chỉ gọi được <code>/vias/bridge-sync</code> và <code>/adscheck/bridge-fallback-scan</code>; không truy cập được dashboard, tài chính hay khách hàng.
          </div>
        </div>

        <div className="mt-4 flex items-center justify-between gap-2">
          <button
            type="button"
            disabled={loading || resetting}
            onClick={() => void handleReset()}
            className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-semibold text-rose-700 hover:bg-rose-100 disabled:opacity-50"
          >
            {resetting ? "Đang tạo lại..." : "Tạo lại Token"}
          </button>
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl border border-slate-200 px-4 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
          >
            Đóng
          </button>
        </div>
      </div>
    </div>
  );
}
