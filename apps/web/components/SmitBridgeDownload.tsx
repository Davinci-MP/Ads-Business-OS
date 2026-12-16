"use client";

import { useEffect, useRef, useState } from "react";
import { MonoIcon } from "./mono-icon";
import { downloadSmitBridgeZip } from "../lib/api";
import { SMIT_INSTALL_STEPS } from "../lib/download.mjs";
import { isAdminUser, readStoredAuthUser } from "../lib/rbac";

/** Nút tải gói Chrome Extension smit-crm-bridge (chỉ OWNER/ADMIN). Không hiển thị Bridge Token. */
export function SmitBridgeDownload() {
  const [admin, setAdmin] = useState(false);
  const [busy, setBusy] = useState(false);
  const [help, setHelp] = useState(false);
  const box = useRef<HTMLSpanElement>(null);
  const [pos, setPos] = useState({ top: 0, right: 16 });
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => setAdmin(isAdminUser(readStoredAuthUser())), []);
  if (!admin) return null;

  // Thanh công cụ có overflow nên popover dùng vị trí cố định theo nút.
  const place = () => {
    const r = box.current?.getBoundingClientRect();
    if (r) setPos({ top: r.bottom + 6, right: Math.max(8, window.innerWidth - r.right) });
  };

  const download = async () => {
    place();
    setBusy(true); setMessage(null);
    try {
      const name = await downloadSmitBridgeZip();
      setMessage({ ok: true, text: `Đã tải ${name}` }); setHelp(true);
    } catch (e) {
      setMessage({ ok: false, text: e instanceof Error ? e.message : "Không tải được gói SMIT Bridge." });
    } finally { setBusy(false); }
  };

  return (
    <span ref={box} style={{ display: "inline-flex", gap: 4 }} data-testid="smit-bridge-download">
      <button type="button" className="ws-button ws-toolbar-icon" onClick={() => void download()} disabled={busy}
        aria-label="Tải SMIT Bridge (.zip)" title="Tải Chrome Extension đồng bộ TKQC từ SMIT về CRM">
        <MonoIcon name="export" /> <span>{busy ? "Đang tải…" : "Tải SMIT Bridge (.zip)"}</span>
      </button>
      <button type="button" className="ws-button ws-toolbar-icon" onClick={() => { place(); setHelp((v) => !v); }} aria-expanded={help}
        aria-label="Hướng dẫn cài SMIT Bridge" title="Hướng dẫn cài nhanh">?</button>
      {(help || message) && (
        <div role="status" className="rounded-xl"
          style={{ position: "fixed", top: pos.top, right: pos.right, zIndex: 60, width: 320, padding: 12, fontSize: 12, background: "var(--surface)", border: "1px solid var(--line)", boxShadow: "0 8px 24px rgba(0,0,0,.18)" }}>
          {message && <p style={{ color: message.ok ? "#047857" : "#b91c1c", marginBottom: help ? 8 : 0 }} role={message.ok ? "status" : "alert"}>{message.text}</p>}
          {help && (
            <>
              <strong>Cài nhanh 3 bước</strong>
              <ol style={{ paddingLeft: 18, marginTop: 4, listStyle: "decimal" }}>{SMIT_INSTALL_STEPS.map((s) => <li key={s}>{s}</li>)}</ol>
              <p style={{ marginTop: 6, opacity: 0.75 }}>Bridge Token do quản trị viên đặt trên máy chủ (ADSOS_SMIT_BRIDGE_TOKEN) và không hiển thị ở đây.</p>
              <button type="button" className="btn" style={{ marginTop: 6 }} onClick={() => { setHelp(false); setMessage(null); }}>Đóng</button>
            </>
          )}
        </div>
      )}
    </span>
  );
}
