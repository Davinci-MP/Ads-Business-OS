"use client";

import { useCallback, useEffect, useState } from "react";
import { fetchJson, postJson, putJson } from "../lib/api";

export type AIProviderType = "gemini" | "openai" | "anthropic" | "openai_compatible";

export type AIProviderProfile = {
  id: string;
  label: string;
  provider: AIProviderType;
  model: string;
  api_key: string;
  api_key_masked?: string;
  has_api_key?: boolean;
  base_url: string;
  enabled: boolean;
  priority: number;
};

const PROVIDER_DEFAULTS: Record<AIProviderType, { label: string; model: string; base_url: string }> = {
  gemini: { label: "Google Gemini", model: "gemini-2.5-flash", base_url: "" },
  openai: { label: "OpenAI (ChatGPT)", model: "gpt-4o-mini", base_url: "https://api.openai.com/v1" },
  anthropic: { label: "Anthropic Claude", model: "claude-3-5-sonnet-latest", base_url: "https://api.anthropic.com" },
  openai_compatible: { label: "DeepSeek / Custom OpenAI", model: "deepseek-chat", base_url: "https://api.deepseek.com/v1" },
};

export function AiProvidersPanel() {
  const [profiles, setProfiles] = useState<AIProviderProfile[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [testStatus, setTestStatus] = useState<Record<string, { ok: boolean; message: string; latency_ms?: number } | null>>({});
  const [testingId, setTestingId] = useState<string | null>(null);

  const loadProfiles = useCallback(async () => {
    setLoading(true);
    setErr(null);
    try {
      const res = await fetchJson<{ profiles: AIProviderProfile[] }>("/ai/providers");
      setProfiles(
        (res.profiles || []).map((p, idx) => ({
          ...p,
          api_key: p.api_key_masked || "",
          base_url: p.base_url || "",
          priority: p.priority ?? idx + 1,
        }))
      );
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Không thể tải danh sách API Key AI (chỉ OWNER/ADMIN).");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadProfiles();
  }, [loadProfiles]);

  const addProfile = () => {
    const nextPriority = profiles.length ? Math.max(...profiles.map((p) => p.priority)) + 1 : 1;
    setProfiles((prev) => [
      ...prev,
      {
        id: `ai_${Date.now().toString(36)}`,
        label: `Key Gemini #${prev.length + 1}`,
        provider: "gemini",
        model: PROVIDER_DEFAULTS.gemini.model,
        api_key: "",
        base_url: "",
        enabled: true,
        priority: nextPriority,
      },
    ]);
  };

  const updateField = <K extends keyof AIProviderProfile>(idx: number, key: K, val: AIProviderProfile[K]) => {
    setProfiles((prev) =>
      prev.map((item, i) => {
        if (i !== idx) return item;
        if (key === "provider") {
          const pType = val as AIProviderType;
          const def = PROVIDER_DEFAULTS[pType];
          return {
            ...item,
            provider: pType,
            model: def.model,
            base_url: def.base_url,
          };
        }
        return { ...item, [key]: val };
      })
    );
  };

  const movePriority = (idx: number, delta: -1 | 1) => {
    const target = idx + delta;
    if (target < 0 || target >= profiles.length) return;
    setProfiles((prev) => {
      const copy = [...prev];
      const [moved] = copy.splice(idx, 1);
      copy.splice(target, 0, moved);
      return copy.map((item, i) => ({ ...item, priority: i + 1 }));
    });
  };

  const removeProfile = (idx: number) => {
    setProfiles((prev) => prev.filter((_, i) => i !== idx).map((item, i) => ({ ...item, priority: i + 1 })));
  };

  const handleSave = async () => {
    setSaving(true);
    setMsg(null);
    setErr(null);
    try {
      const res = await putJson<{ profiles: AIProviderProfile[] }>("/ai/providers", { profiles });
      setProfiles(
        (res.profiles || []).map((p, idx) => ({
          ...p,
          api_key: p.api_key_masked || "",
          base_url: p.base_url || "",
          priority: p.priority ?? idx + 1,
        }))
      );
      setMsg("Đã lưu cấu hình Multi-AI Provider (mã hóa Fernet).");
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Lỗi khi lưu cấu hình AI.");
    } finally {
      setSaving(false);
    }
  };

  const handleTest = async (profileId: string) => {
    setTestingId(profileId);
    setErr(null);
    try {
      const res = await postJson<{ ok: boolean; message: string; latency_ms?: number }>(
        `/ai/providers/${encodeURIComponent(profileId)}/test`,
        {}
      );
      setTestStatus((prev) => ({ ...prev, [profileId]: res }));
    } catch (e) {
      setTestStatus((prev) => ({
        ...prev,
        [profileId]: { ok: false, message: e instanceof Error ? e.message : "Lỗi kiểm tra kết nối." },
      }));
    } finally {
      setTestingId(null);
    }
  };

  return (
    <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-700 dark:bg-slate-900">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="m-0 text-base font-bold">AI Copilot &amp; Quản lý nhiều API Key / Model</h2>
          <p className="mt-1 text-xs text-slate-500">
            Cấu hình nhiều key Gemini, OpenAI, Claude hoặc DeepSeek. Khi key/model ưu tiên cao gặp quota 429 hoặc lỗi 401/503, hệ thống tự động xoay sang key kế tiếp.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button type="button" className="btn" onClick={addProfile}>
            + Thêm API Key / Model
          </button>
          <button type="button" className="btn primary" disabled={saving || loading} onClick={() => void handleSave()}>
            {saving ? "Đang lưu..." : "Lưu cấu hình AI"}
          </button>
        </div>
      </div>

      {err && <div className="mt-3 rounded-lg border border-rose-300 bg-rose-50 px-3 py-2 text-xs text-rose-800">{err}</div>}
      {msg && <div className="mt-3 rounded-lg border border-emerald-300 bg-emerald-50 px-3 py-2 text-xs text-emerald-800">{msg}</div>}

      {loading ? (
        <p className="mt-4 text-xs text-slate-500">Đang tải danh sách API Key AI…</p>
      ) : profiles.length === 0 ? (
        <div className="mt-4 rounded-lg border border-dashed border-slate-300 p-6 text-center text-xs text-slate-500">
          Chưa có API Key AI nào trong DB (đang dùng fallback biến môi trường nếu có). Bấm &ldquo;+ Thêm API Key / Model&rdquo; để bắt đầu.
        </div>
      ) : (
        <div className="mt-4 space-y-3">
          {profiles.map((p, idx) => {
            const tRes = testStatus[p.id];
            return (
              <div
                key={p.id}
                className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 dark:border-slate-700 dark:bg-slate-800/40"
              >
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="rounded bg-slate-200 px-2 py-0.5 text-[11px] font-bold text-slate-800 dark:bg-slate-700 dark:text-slate-100">
                      Ưu tiên #{p.priority}
                    </span>
                    <label className="flex items-center gap-1.5 text-xs font-semibold">
                      <input
                        type="checkbox"
                        checked={p.enabled}
                        onChange={(e) => updateField(idx, "enabled", e.target.checked)}
                      />
                      <span>Bật</span>
                    </label>
                  </div>
                  <div className="flex items-center gap-1.5">
                    <button type="button" className="btn" disabled={idx === 0} onClick={() => movePriority(idx, -1)}>
                      ↑
                    </button>
                    <button
                      type="button"
                      className="btn"
                      disabled={idx === profiles.length - 1}
                      onClick={() => movePriority(idx, 1)}
                    >
                      ↓
                    </button>
                    <button
                      type="button"
                      className="btn"
                      disabled={testingId === p.id}
                      onClick={() => void handleTest(p.id)}
                    >
                      {testingId === p.id ? "Đang test..." : "Kiểm tra kết nối"}
                    </button>
                    <button type="button" className="btn text-rose-600" onClick={() => removeProfile(idx)}>
                      Xóa
                    </button>
                  </div>
                </div>

                <div className="grid grid-cols-1 gap-3 md:grid-cols-5">
                  <label className="text-xs">
                    <span className="font-semibold">Tên gợi nhớ</span>
                    <input
                      type="text"
                      className="input mt-1 w-full"
                      value={p.label}
                      onChange={(e) => updateField(idx, "label", e.target.value)}
                    />
                  </label>
                  <label className="text-xs">
                    <span className="font-semibold">Nhà cung cấp</span>
                    <select
                      className="input mt-1 w-full"
                      value={p.provider}
                      onChange={(e) => updateField(idx, "provider", e.target.value as AIProviderType)}
                    >
                      <option value="gemini">Google Gemini</option>
                      <option value="openai">OpenAI (ChatGPT)</option>
                      <option value="anthropic">Anthropic Claude</option>
                      <option value="openai_compatible">DeepSeek / Custom OpenAI</option>
                    </select>
                  </label>
                  <label className="text-xs">
                    <span className="font-semibold">Model</span>
                    <input
                      type="text"
                      className="input mt-1 w-full"
                      value={p.model}
                      onChange={(e) => updateField(idx, "model", e.target.value)}
                      placeholder="gemini-2.5-flash"
                    />
                  </label>
                  <label className="text-xs">
                    <span className="font-semibold">API Key</span>
                    <input
                      type="password"
                      className="input mt-1 w-full"
                      value={p.api_key}
                      onChange={(e) => updateField(idx, "api_key", e.target.value)}
                      placeholder={p.api_key_masked || "Dán API Key mới..."}
                    />
                  </label>
                  <label className="text-xs">
                    <span className="font-semibold">Base URL (tùy chọn)</span>
                    <input
                      type="text"
                      className="input mt-1 w-full"
                      value={p.base_url}
                      onChange={(e) => updateField(idx, "base_url", e.target.value)}
                      placeholder="https://api.deepseek.com/v1"
                    />
                  </label>
                </div>

                {tRes && (
                  <div
                    className={`mt-2 text-xs font-semibold ${
                      tRes.ok ? "text-emerald-600" : "text-rose-600"
                    }`}
                  >
                    {tRes.ok ? "✅" : "❌"} {tRes.message}
                    {typeof tRes.latency_ms === "number" ? ` (${tRes.latency_ms} ms)` : ""}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
