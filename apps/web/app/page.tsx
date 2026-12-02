"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

export default function RootPage() {
  const router = useRouter();

  useEffect(() => {
    const host = typeof window !== "undefined" ? window.location.hostname.toLowerCase() : "";
    if (host === "app.vextech.vn") {
      router.replace("/adscheck?ext=1");
      return;
    }
    const token = localStorage.getItem("adsos_auth_token");
    const storedUser = localStorage.getItem("adsos_auth_user");
    router.replace(token && storedUser ? "/dashboard" : "/login");
  }, [router]);

  return <p className="loading">Đang chuyển trang…</p>;
}
