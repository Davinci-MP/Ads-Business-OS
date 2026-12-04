"use client";

import { useState, useEffect } from "react";
import { API_BASE } from "../../lib/api";
import { syncAuthCookies } from "../../lib/rbac";

export default function LoginPage() {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(false);

  useEffect(() => {
    const host = typeof window !== "undefined" ? window.location.hostname.toLowerCase() : "";
    const targetUrl = host === "app.vextech.vn" ? "/adscheck?ext=1" : "/dashboard";
    const storedToken = localStorage.getItem("adsos_auth_token");
    const storedUser = localStorage.getItem("adsos_auth_user");
    if (storedToken && storedUser) {
      const controller = new AbortController();
      fetch(`${API_BASE}/api/v1/auth/me`, {
        headers: { Authorization: `Bearer ${storedToken}` }, signal: controller.signal,
      }).then(async (response) => {
        if (response.status === 401) {
          localStorage.removeItem("adsos_auth_token");
          localStorage.removeItem("adsos_auth_user");
          syncAuthCookies(null);
        } else if (response.ok) {
          const user = await response.json();
          if (controller.signal.aborted) return;
          localStorage.setItem("adsos_auth_user", JSON.stringify(user));
          syncAuthCookies(user);
          window.location.href = targetUrl;
        }
      }).catch(() => {});
      return () => controller.abort();
    }
  }, []);

  const handleLogin = async (event: React.FormEvent) => {
    event.preventDefault();
    setIsLoading(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/v1/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
        credentials: "include",
      });
      const data = await res.json();
      if (res.ok) {
        localStorage.setItem("adsos_auth_token", data.access_token);
        localStorage.setItem("adsos_auth_user", JSON.stringify(data.user));
        syncAuthCookies(data.user);
        const host = typeof window !== "undefined" ? window.location.hostname.toLowerCase() : "";
        window.location.href = host === "app.vextech.vn" ? "/adscheck?ext=1" : "/dashboard";
      } else {
        setError(data.detail || "Đăng nhập thất bại");
      }
    } catch (e) {
      setError("Lỗi kết nối đến server");
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <div
      style={{
        minHeight: "100vh",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        padding: "20px",
        background:
          "radial-gradient(900px 500px at 15% 10%, #6c5ce722, transparent 60%), radial-gradient(800px 500px at 90% 90%, #4f7df922, transparent 60%), var(--page)",
        color: "var(--ink)",
        fontFamily: "var(--font-be-vietnam-pro), -apple-system, system-ui, sans-serif",
      }}
    >
      <div
        style={{
          background: "var(--surface)",
          border: "1px solid var(--line)",
          borderRadius: "20px",
          padding: "40px",
          maxWidth: "400px",
          width: "100%",
          boxShadow: "0 24px 60px -24px rgba(79,70,229,0.35)",
        }}
      >
        <div
          aria-hidden="true"
          style={{
            width: "52px",
            height: "52px",
            margin: "0 auto 16px",
            borderRadius: "15px",
            background: "linear-gradient(135deg,#6c5ce7 0%,#4f7df9 100%)",
            color: "#fff",
            fontSize: "30px",
            fontWeight: 800,
            lineHeight: "50px",
            textAlign: "center",
            boxShadow: "0 10px 24px -10px rgba(108,92,231,0.7)",
          }}
        >
          a<span style={{ color: "#ffd166" }}>.</span>
        </div>
        <h2
          style={{
            margin: "0 0 20px",
            fontSize: "1.4rem",
            fontWeight: 750,
            letterSpacing: "-0.02em",
            color: "var(--ink)",
            textAlign: "center",
          }}
        >
          ADSOS BUSINESS OS
        </h2>
        <h3
          style={{
            margin: "0 0 20px",
            fontSize: "0.9rem",
            fontWeight: 400,
            color: "var(--muted)",
            textAlign: "center",
          }}
        >
          Đăng nhập hệ thống
        </h3>

        {error && (
          <div
            style={{
              marginBottom: "16px",
              padding: "8px",
              background: "#fff0f0",
              border: "1px solid #ffd0d0",
              color: "#b42318",
              borderRadius: "6px",
              fontSize: "0.85rem",
              textAlign: "center",
            }}
          >
            {error}
          </div>
        )}

        <form style={{ marginBottom: "24px" }} onSubmit={handleLogin}>
          <div style={{ marginBottom: "16px" }}>
            <label
              style={{
                display: "block",
                marginBottom: "6px",
                fontSize: "0.875rem",
              }}
            >
              Tên đăng nhập
            </label>
            <input
              type="text"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              style={{
                width: "100%",
                padding: "8px 12px",
                border: "1px solid var(--line)",
                borderRadius: "6px",
                background: "var(--surface)",
                color: "var(--ink)",
                fontSize: "0.9rem",
              }}
              required
            />
          </div>
          <div style={{ marginBottom: "24px" }}>
            <label
              style={{
                display: "block",
                marginBottom: "6px",
                fontSize: "0.875rem",
              }}
            >
              Mật khẩu
            </label>
            <div style={{ position: "relative" }}>
              <input
                type={showPassword ? "text" : "password"}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                style={{
                  width: "100%",
                  padding: "8px 12px",
                  border: "1px solid var(--line)",
                  borderRadius: "6px",
                  background: "var(--surface)",
                  color: "var(--ink)",
                  fontSize: "0.9rem",
                }}
                required
              />
              <button
                type="button"
                style={{
                  position: "absolute",
                  right: "12px",
                  top: "50%",
                  transform: "translateY(-50%)",
                  background: "transparent",
                  border: "none",
                  color: "var(--muted)",
                  fontSize: "0.8rem",
                  cursor: "pointer",
                  padding: "0 4px",
                }}
                onClick={() => setShowPassword(!showPassword)}
              >
                {showPassword ? "Ẩn" : "Hiện"}
              </button>
            </div>
          </div>

          <button
            type="submit"
            disabled={isLoading}
            style={{
              width: "100%",
              padding: "11px",
              background: "linear-gradient(135deg,#6c5ce7 0%,#4f7df9 100%)",
              color: "#fff",
              border: "none",
              borderRadius: "11px",
              boxShadow: "0 8px 20px -8px rgba(108,92,231,0.6)",
              fontSize: "0.9rem",
              fontWeight: 600,
              cursor: "pointer",
              transition: "opacity 0.2s",
            }}
          >
            {isLoading ? "Đang đăng nhập..." : "Đăng nhập"}
          </button>
        </form>

        <div style={{ marginTop: "20px", textAlign: "center", fontSize: "0.75rem", color: "var(--muted)" }}>
          <span>Chưa có tài khoản?</span> <a href="/register" style={{ color: "var(--accent)", textDecoration: "none" }}>Đăng ký</a>
        </div>

        <div
          style={{ marginTop: "20px", marginBottom: "10px", fontSize: "0.75rem", color: "var(--muted)" }}
        >
          <a href="/password-reset" style={{ color: "var(--accent)", textDecoration: "none" }}>
            Lấy lại mật khẩu
          </a>
        </div>

        <div style={{ marginTop: "20px", fontSize: "0.75rem", color: "var(--muted)" }}>
          <a href="/" style={{ color: "var(--muted)", textDecoration: "none" }}>
            Quay về AdsOS
          </a>
        </div>
      </div>
    </div>
  );
}
