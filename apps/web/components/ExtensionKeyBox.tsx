"use client";

import { useEffect, useState } from "react";
import {
  createOrGetExtensionKey,
  getExtensionKeys,
  toggleExtensionKey,
  type ExtensionAccessKeyItem,
} from "@/lib/api";

type ExtensionKeyBoxProps = {
  customerId?: number;
  staffId?: number;
};

export function ExtensionKeyBox({ customerId, staffId }: ExtensionKeyBoxProps) {
  const [keyItem, setKeyItem] = useState<ExtensionAccessKeyItem | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!customerId && !staffId) return;
    let alive = true;
    setLoading(true);
    getExtensionKeys({ customer_id: customerId, staff_id: staffId })
      .then((res) => {
        if (alive) setKeyItem(res.items[0] || null);
      })
      .catch(() => {})
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [customerId, staffId]);

  async function handleCreateOrCopy() {
    setBusy(true);
    setError(null);
    try {
      let item = keyItem;
      if (!item) {
        const res = await createOrGetExtensionKey({
          customer_id: customerId,
          staff_id: staffId,
          reuse_existing: true,
        });
        item = res.item;
        setKeyItem(item);
      }
      await navigator.clipboard.writeText(item.key_value);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không tạo/copy được Key Extension.");
    } finally {
      setBusy(false);
    }
  }

  async function handleToggle() {
    if (!keyItem) return;
    setBusy(true);
    setError(null);
    try {
      const res = await toggleExtensionKey(keyItem.id);
      setKeyItem(res.item);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không cập nhật được trạng thái Key.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-xs">
      <span className="font-semibold text-slate-700">Key Extension ADS:</span>
      {loading ? (
        <span className="text-slate-400">Đang tải...</span>
      ) : keyItem ? (
        <>
          <code className="rounded bg-white px-2 py-0.5 font-mono text-[11px] text-slate-700 border border-slate-200">
            {keyItem.key_value.slice(0, 14)}…{keyItem.key_value.slice(-4)}
          </code>
          <span
            className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
              keyItem.is_active ? "bg-emerald-50 text-emerald-700" : "bg-rose-50 text-rose-700"
            }`}
          >
            {keyItem.is_active ? `Hoạt động (${keyItem.use_count} lượt)` : "Đã thu hồi"}
          </span>
        </>
      ) : (
        <span className="text-slate-500">Chưa có Key</span>
      )}

      <button
        type="button"
        disabled={loading || busy}
        onClick={() => void handleCreateOrCopy()}
        className="rounded-lg bg-[#0754C3] px-2.5 py-1 font-semibold text-white hover:bg-[#0645a3] disabled:opacity-50"
      >
        {copied ? "Đã copy Key!" : keyItem ? "Copy Key Extension" : "Tạo & Copy Key"}
      </button>

      {keyItem && (
        <button
          type="button"
          disabled={loading || busy}
          onClick={() => void handleToggle()}
          className={`rounded-lg border px-2.5 py-1 font-semibold disabled:opacity-50 ${
            keyItem.is_active
              ? "border-rose-200 bg-rose-50 text-rose-700 hover:bg-rose-100"
              : "border-emerald-200 bg-emerald-50 text-emerald-700 hover:bg-emerald-100"
          }`}
        >
          {keyItem.is_active ? "Thu hồi Key" : "Bật lại Key"}
        </button>
      )}
      {error && <span className="text-rose-600">{error}</span>}
    </div>
  );
}
