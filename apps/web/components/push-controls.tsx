"use client";

import { useCallback, useEffect, useState } from "react";
import { fetchJson } from "../lib/api";
import { getRegistration, pushSupported, sendTestPush, subscribeThisDevice, unsubscribeThisDevice } from "../lib/push-client";
import { DENIED_HINT, IOS_INSTALL_HINT, pushUiState, type PushUiState } from "../lib/push.mjs";

// Nút bật/tắt Web Push cho /inbox (D-106): xử lý iOS Safari thường, quyền bị chặn, máy chủ chưa bật VAPID.
export function PushControls() {
  const [state, setState] = useState<PushUiState | null>(null);
  const [publicKey, setPublicKey] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    const ua = navigator.userAgent;
    const isIos = /iPad|iPhone|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    const standalone = window.matchMedia("(display-mode: standalone)").matches || (navigator as unknown as { standalone?: boolean }).standalone === true;
    const hasPush = pushSupported();
    let serverEnabled: boolean | null = null;
    let subscribed = false;
    if (hasPush) {
      try {
        const info = await fetchJson<{ enabled: boolean; public_key: string | null }>("/inbox/push/vapid-public-key");
        serverEnabled = info.enabled; setPublicKey(info.public_key);
      } catch { serverEnabled = null; }
      try { subscribed = !!(await (await getRegistration())?.pushManager.getSubscription()); } catch { subscribed = false; }
    }
    setState(pushUiState({ hasPush, isIos, standalone, permission: hasPush ? Notification.permission : "default", serverEnabled, subscribed }));
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  const run = async (fn: () => Promise<void>) => {
    setBusy(true); setNote(null);
    try { await fn(); } catch (e) { setNote(e instanceof Error ? e.message : "Có lỗi xảy ra."); }
    finally { setBusy(false); await refresh(); }
  };

  if (!state || state === "unsupported") return state ? <p className="text-xs opacity-70">Trình duyệt này không hỗ trợ thông báo đẩy.</p> : null;
  const small = { fontSize: 11, fontWeight: 600 } as const;
  return (
    <div className="flex flex-col gap-1" aria-label="Thông báo đẩy">
      {state === "ios-install" && <p className="text-xs" role="note">{IOS_INSTALL_HINT}</p>}
      {state === "denied" && <p className="text-xs" role="alert">{DENIED_HINT}</p>}
      {state === "server-off" && <p className="text-xs opacity-70">Máy chủ chưa bật thông báo đẩy (thiếu khóa VAPID).</p>}
      <div className="flex flex-wrap items-center gap-2">
        {state === "off" && publicKey && (
          <button type="button" className="btn" style={small} disabled={busy} onClick={() => run(() => subscribeThisDevice(publicKey))}>Bật thông báo</button>
        )}
        {state === "on" && (
          <>
            <span className="text-xs" style={{ color: "#047857" }}>✓ Đã bật thông báo</span>
            <button type="button" className="btn" style={small} disabled={busy}
              onClick={() => run(async () => { const r = await sendTestPush(); setNote(r.sent ? "Đã gửi thông báo thử." : "Không gửi được tới thiết bị nào."); })}>Gửi thử</button>
            <button type="button" className="btn" style={small} disabled={busy} onClick={() => run(unsubscribeThisDevice)}>Tắt</button>
          </>
        )}
      </div>
      {note && <p className="text-xs" role="status">{note}</p>}
    </div>
  );
}
