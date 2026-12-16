"use client";

import { useEffect } from "react";

// Đăng ký Service Worker (chỉ phục vụ Web Push, không cache) để app cài được và nhận push.
export function PwaRegister() {
  useEffect(() => {
    if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => undefined);
  }, []);
  return null;
}
