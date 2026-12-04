"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { getSessionToken } from "../lib/session.mjs";

export default function RootPage() {
  const router = useRouter();

  useEffect(() => {
    const host = typeof window !== "undefined" ? window.location.hostname.toLowerCase() : "";
    if (host === "app.vextech.vn") {
      router.replace("/adscheck?ext=1");
      return;
    }
    router.replace(getSessionToken() ? "/dashboard" : "/login");
  }, [router]);

  return <p className="loading">Đang chuyển trang…</p>;
}
