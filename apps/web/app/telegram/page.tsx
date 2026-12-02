"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import CommandMenuPanel from "./command-menu-panel";
import { DailyBroadcastPanel } from "./daily-broadcast-panel";
import PermissionsMatrixPanel from "./permissions-matrix-panel";
import { PAGE_CACHE_TTL_MS, usePersistentState, useUiPreferences } from "../../components/ui-preferences";
import {
  deleteJson,
  fetchJson,
  fmtTime,
  fmtVnd,
  patchJson,
  postJson,
  putJson,
  type AutomationRule,
  type TelegramActivityLog,
  type TelegramConfigInfo,
  type TelegramFullStatus,
  type TelegramStaffScopeEntry,
} from "../../lib/api";
import type { Customer } from "../../types/admin";

export default function TelegramManagementPage() {
  const { getPageCache, setPageCache } = useUiPreferences();
  const [activeTab, setActiveTab] = usePersistentState<"connection" | "permissions" | "automation" | "commands">(
    "adsos.telegram.tab",
    "connection"
  );
  const [privacyReveal, setPrivacyReveal] = useState(false);
  const [inboxExpanded, setInboxExpanded] = useState(false);

  // --- States: Data ---
  const [status, setStatus] = useState<TelegramFullStatus | null>(null);
  const [config, setConfig] = useState<TelegramConfigInfo | null>(null);
  const [rules, setRules] = useState<AutomationRule[]>([]);
  const [logs, setLogs] = useState<TelegramActivityLog[]>([]);
  const [logsError, setLogsError] = useState(false);
  const [deliveryPaused, setDeliveryPaused] = useState<boolean | null>(null);
  const deliveryRead = useRef<AbortController | null>(null);
  const [loading, setLoading] = useState(true);

  // --- States: Forms & Actions ---
  const [testingConnection, setTestingConnection] = useState(false);
  const [evaluatingRules, setEvaluatingRules] = useState(false);
  const [savingConfig, setSavingConfig] = useState(false);
  const [updatingCommands, setUpdatingCommands] = useState(false);
  const [updatingDelivery, setUpdatingDelivery] = useState(false);
  const [toast, setToast] = useState<{ ok: boolean; text: string } | null>(null);

  // Form Config
  const [botTokenInput, setBotTokenInput] = useState("");
  const [adminChatIdInput, setAdminChatIdInput] = useState("");
  const [allowedChatsInput, setAllowedChatsInput] = useState("");
  const [webhookUrlInput, setWebhookUrlInput] = useState("");
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [botInboxSearch, setBotInboxSearch] = useState("");
  const [botInboxFilter, setBotInboxFilter] = useState<"all" | "linked" | "enabled">("all");
  const [savingBotInbox, setSavingBotInbox] = useState(false);
  const [crmStaff, setCrmStaff] = useState<
    Array<{
      id: number;
      name: string;
      telegram_chat_id: string | null;
      customers_count: number;
      full_team_names?: string[];
      status: string;
    }>
  >([]);
  const [staffScope, setStaffScope] = useState<Record<string, TelegramStaffScopeEntry>>({});
  const [newStaffChatId, setNewStaffChatId] = useState("");
  const [newStaffName, setNewStaffName] = useState("");

  // Daily Customer Report Config & Preview
  const [dailyEnabled, setDailyEnabled] = useState(false);
  const [dailyTime, setDailyTime] = useState("09:30");
  const [eligibleCustomers, setEligibleCustomers] = useState<
    Array<{
      id: number;
      name: string;
      telegram_username: string;
      telegram_chat_id: string;
      sheet_view_url?: string | null;
      missing_sheet_link?: boolean;
    }>
  >([]);
  const [selectedTestCustomerId, setSelectedTestCustomerId] = useState<number>(0);
  const [dailyPreviewHtml, setDailyPreviewHtml] = useState<string | null>(null);
  const [savingDaily, setSavingDaily] = useState(false);
  const [testingDaily, setTestingDaily] = useState(false);

  // Form Add Rule Modal
  const [showAddRuleModal, setShowAddRuleModal] = useState(false);
  const [ruleName, setRuleName] = useState("");
  const [ruleType, setRuleType] = useState("AUTO_PAUSE_SPEND_LIMIT");
  const [ruleThreshold, setRuleThreshold] = useState("5000000");
  const [ruleCurrency, setRuleCurrency] = useState("VND");
  const [ruleAction, setRuleAction] = useState("AUTO_PAUSE");
  const [creatingRule, setCreatingRule] = useState(false);

  // Interactive Command Runner
  const [consoleCmd, setConsoleCmd] = useState("/tk");
  const [consoleOutput, setConsoleOutput] = useState<string | null>(null);
  const [runningCmd, setRunningCmd] = useState(false);

  // --- Fetch Data (with RAM session cache) ---
  const loadData = useCallback(async (force = false) => {
    const cacheKey = "telegram:main";
    const cached = getPageCache<{
      st: TelegramFullStatus;
      cfg: TelegramConfigInfo;
      rls: AutomationRule[];
      custRes: Customer[];
      dailyCfg: {
        enabled: boolean;
        send_time: string;
        eligible_customers: Array<{
          id: number;
          name: string;
          telegram_username: string;
          telegram_chat_id: string;
          sheet_view_url?: string | null;
          missing_sheet_link?: boolean;
        }>;
      } | null;
      staffItems: Array<{
        id: number;
        name: string;
        telegram_chat_id: string | null;
        customers_count: number;
        full_team_names?: string[];
        status: string;
      }>;
    }>(cacheKey);

    if (cached && !force) {
      const { st, cfg, rls, custRes, dailyCfg, staffItems } = cached.data;
      setStatus(st);
      setConfig(cfg);
      setRules(rls);
      setCustomers(custRes.filter((c) => c.is_active));
      setCrmStaff(staffItems);
      if (dailyCfg) {
        setDailyEnabled(dailyCfg.enabled);
        setDailyTime(dailyCfg.send_time);
        setEligibleCustomers(dailyCfg.eligible_customers || []);
        setSelectedTestCustomerId((prev) => prev || (dailyCfg.eligible_customers?.[0]?.id ?? 0));
      }
      setAdminChatIdInput(cfg.admin_chat_id || "");
      setAllowedChatsInput(cfg.allowed_chat_ids || "");
      setStaffScope(cfg.staff_customer_scope || {});
      setWebhookUrlInput(cfg.webhook_url || cfg.suggested_webhook_url || "");
      setLoading(false);
      if (Date.now() - cached.updatedAt <= PAGE_CACHE_TTL_MS) return;
    } else if (!cached) {
      setLoading(true);
    }

    try {
      const [st, cfg, rls, custRes, dailyCfg, staffRes] = await Promise.all([
        fetchJson<TelegramFullStatus>("/telegram/status"),
        fetchJson<TelegramConfigInfo>("/telegram/config"),
        fetchJson<AutomationRule[]>("/telegram/rules"),
        fetchJson<Customer[]>("/customers").catch(() => [] as Customer[]),
        fetchJson<{
          enabled: boolean;
          send_time: string;
          eligible_customers: Array<{
            id: number;
            name: string;
            telegram_username: string;
            telegram_chat_id: string;
            sheet_view_url?: string | null;
            missing_sheet_link?: boolean;
          }>;
        }>("/telegram/daily-report/config").catch(() => null),
        fetchJson<{
          items: Array<{
            id: number;
            name: string;
            telegram_chat_id: string | null;
            customers_count: number;
            full_team_names?: string[];
            status: string;
          }>;
        }>("/staff-crm").catch(() => ({ items: [] })),
      ]);
      const staffItems = staffRes?.items || [];
      setStatus(st);
      setConfig(cfg);
      setRules(rls);
      setCustomers(custRes.filter((c) => c.is_active));
      setCrmStaff(staffItems);
      setPageCache(cacheKey, { st, cfg, rls, custRes, dailyCfg, staffItems });
      if (dailyCfg) {
        setDailyEnabled(dailyCfg.enabled);
        setDailyTime(dailyCfg.send_time);
        setEligibleCustomers(dailyCfg.eligible_customers || []);
        setSelectedTestCustomerId((prev) =>
          prev || (dailyCfg.eligible_customers?.[0]?.id ?? 0)
        );
      }

      setAdminChatIdInput(cfg.admin_chat_id || "");
      setAllowedChatsInput(cfg.allowed_chat_ids || "");
      setStaffScope(cfg.staff_customer_scope || {});
      // Chưa cấu hình webhook thì điền sẵn URL đúng của máy chủ (Telegram chỉ gọi được HTTPS công khai).
      setWebhookUrlInput(cfg.webhook_url || cfg.suggested_webhook_url || "");
    } catch (err) {
      setToast({ ok: false, text: `Lỗi tải dữ liệu: ${err instanceof Error ? err.message : String(err)}` });
    } finally {
      setLoading(false);
    }
  }, [getPageCache, setPageCache]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  useEffect(() => {
    const controller = new AbortController();
    deliveryRead.current = controller;
    void fetchJson<{ paused: boolean }>("/telegram/delivery", { signal: controller.signal })
      .then((res) => { if (!controller.signal.aborted) setDeliveryPaused(res.paused); })
      .catch(() => { if (!controller.signal.aborted) setDeliveryPaused(null); });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    let timer: number;
    async function refreshLogs() {
      try {
        if (!document.hidden) {
          const entries = await fetchJson<TelegramActivityLog[]>("/telegram/activity-logs?limit=30", { signal: controller.signal });
          if (!controller.signal.aborted) {
            setLogs(entries);
            setLogsError(false);
          }
        }
      } catch {
        if (!controller.signal.aborted) setLogsError(true);
      } finally {
        if (!controller.signal.aborted) timer = window.setTimeout(refreshLogs, 3000);
      }
    }
    void refreshLogs();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, []);

  // Toast auto-dismiss
  useEffect(() => {
    if (toast) {
      const t = setTimeout(() => setToast(null), 5000);
      return () => clearTimeout(t);
    }
  }, [toast]);

  // --- Handlers ---
  const handleToggleDelivery = async () => {
    deliveryRead.current?.abort();
    setUpdatingDelivery(true);
    try {
      const result = await putJson<{ paused: boolean }>("/telegram/delivery", { paused: deliveryPaused !== true });
      setDeliveryPaused(result.paused);
      setToast({ ok: true, text: result.paused ? "Đã tạm ngưng gửi Telegram." : "Đã bật lại gửi Telegram." });
    } catch (err) {
      setToast({ ok: false, text: err instanceof Error ? err.message : "Không đổi được trạng thái gửi Telegram." });
    } finally {
      setUpdatingDelivery(false);
    }
  };

  const handleTestConnection = async () => {
    setTestingConnection(true);
    try {
      const res = await postJson<{ success: boolean; message: string; bot: { username?: string; first_name?: string } }>(
        "/telegram/test-connection"
      );
      setToast({ ok: true, text: res.message });
      void loadData();
    } catch (err) {
      setToast({ ok: false, text: `Kiểm tra thất bại: ${err instanceof Error ? err.message : String(err)}` });
    } finally {
      setTestingConnection(false);
    }
  };

  const handleSaveConfig = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingConfig(true);
    try {
      const mergedAllowed = Array.from(
        new Set([
          ...allowedChatsInput
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean),
          ...Object.keys(staffScope).filter(Boolean),
        ])
      ).join(", ");
      const res = await postJson<{ success: boolean; message: string }>("/telegram/config", {
        bot_token: botTokenInput.trim() || undefined,
        admin_chat_id: adminChatIdInput.trim() || undefined,
        allowed_chat_ids: mergedAllowed || undefined,
        staff_customer_scope: staffScope,
        webhook_url: webhookUrlInput.trim() || undefined,
      });
      setToast({ ok: true, text: res.message });
      setBotTokenInput("");
      void loadData();
    } catch (err) {
      setToast({ ok: false, text: `Lỗi lưu cấu hình: ${err instanceof Error ? err.message : String(err)}` });
    } finally {
      setSavingConfig(false);
    }
  };

  const handleAddStaffMember = () => {
    const cid = newStaffChatId.trim();
    if (!cid) return;
    setStaffScope((prev) => ({
      ...prev,
      [cid]: prev[cid] ?? { name: newStaffName.trim(), customer_ids: [] },
    }));
    const existing = allowedChatsInput
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    if (!existing.includes(cid)) {
      setAllowedChatsInput([...existing, cid].join(", "));
    }
    setNewStaffChatId("");
    setNewStaffName("");
  };

  const handleToggleStaffCustomer = (staffCid: string, customerId: number) => {
    setStaffScope((prev) => {
      const current = prev[staffCid] ?? { name: "", customer_ids: [] };
      const exists = current.customer_ids.includes(customerId);
      const nextIds = exists
        ? current.customer_ids.filter((id) => id !== customerId)
        : [...current.customer_ids, customerId];
      return { ...prev, [staffCid]: { ...current, customer_ids: nextIds } };
    });
  };

  const handleRemoveStaffMember = (staffCid: string) => {
    setStaffScope((prev) => {
      const next = { ...prev };
      delete next[staffCid];
      return next;
    });
    const remaining = allowedChatsInput
      .split(",")
      .map((s) => s.trim())
      .filter((s) => s && s !== staffCid);
    setAllowedChatsInput(remaining.join(", "));
  };

  const handleSaveDailyConfig = async () => {
    setSavingDaily(true);
    try {
      const res = await putJson<{ enabled: boolean; send_time: string }>("/telegram/daily-report/config", {
        enabled: dailyEnabled,
        send_time: dailyTime,
      });
      setToast({
        ok: true,
        text: `Đã lưu lịch báo cáo hàng ngày: ${res.enabled ? "BẬT" : "TẮT"} lúc ${res.send_time} (giờ VN).`,
      });
    } catch (err) {
      setToast({ ok: false, text: err instanceof Error ? err.message : "Không lưu được lịch báo cáo." });
    } finally {
      setSavingDaily(false);
    }
  };

  const handlePreviewDailyReport = async () => {
    if (!selectedTestCustomerId) return;
    setTestingDaily(true);
    try {
      const res = await fetchJson<{ html: string }>(
        `/telegram/daily-report/preview?customer_id=${selectedTestCustomerId}`
      );
      setDailyPreviewHtml(res.html);
    } catch (err) {
      setToast({ ok: false, text: err instanceof Error ? err.message : "Không xem trước được báo cáo." });
    } finally {
      setTestingDaily(false);
    }
  };

  const handleSendTestDailyReport = async () => {
    if (!selectedTestCustomerId) return;
    setTestingDaily(true);
    try {
      const res = await postJson<{ success: boolean; chat_id: string; html: string }>(
        "/telegram/daily-report/test",
        { customer_id: selectedTestCustomerId }
      );
      setDailyPreviewHtml(res.html);
      setToast({ ok: true, text: `Đã gửi báo cáo test tới Chat ID ${res.chat_id}!` });
    } catch (err) {
      setToast({ ok: false, text: err instanceof Error ? err.message : "Không gửi được báo cáo test." });
    } finally {
      setTestingDaily(false);
    }
  };

  const handleUpdateCommands = async () => {
    setUpdatingCommands(true);
    try {
      const result = await postJson<{ message: string }>("/telegram/commands/sync");
      setToast({ ok: true, text: result.message });
    } catch (err) {
      setToast({ ok: false, text: err instanceof Error ? err.message : "Không cập nhật được menu Telegram." });
    } finally {
      setUpdatingCommands(false);
    }
  };

  const handleToggleRule = async (ruleId: number, current: boolean) => {
    try {
      await patchJson(`/telegram/rules/${ruleId}`, { is_enabled: !current });
      setRules((prev) => prev.map((r) => (r.id === ruleId ? { ...r, is_enabled: !current } : r)));
      setToast({ ok: true, text: `Đã ${!current ? "BẬT" : "TẮT"} quy tắc thành công!` });
    } catch (err) {
      setToast({ ok: false, text: `Lỗi đổi trạng thái quy tắc: ${err instanceof Error ? err.message : String(err)}` });
    }
  };

  const handleDeleteRule = async (ruleId: number, name: string) => {
    if (!confirm(`Bạn có chắc muốn xoá quy tắc '${name}'?`)) return;
    try {
      await deleteJson(`/telegram/rules/${ruleId}`);
      setRules((prev) => prev.filter((r) => r.id !== ruleId));
      setToast({ ok: true, text: `Đã xoá quy tắc '${name}'.` });
    } catch (err) {
      setToast({ ok: false, text: `Lỗi xoá quy tắc: ${err instanceof Error ? err.message : String(err)}` });
    }
  };

  const handleCreateRule = async (e: React.FormEvent) => {
    e.preventDefault();
    setCreatingRule(true);
    try {
      const num = Number(ruleThreshold.replace(/\D/g, ""));
      await postJson("/telegram/rules", {
        name: ruleName.trim(),
        rule_type: ruleType,
        threshold: num,
        currency: ruleCurrency,
        action_type: ruleAction,
        is_enabled: true,
      });
      setShowAddRuleModal(false);
      setRuleName("");
      setToast({ ok: true, text: "Tạo quy tắc tự động hóa mới thành công!" });
      void loadData();
    } catch (err) {
      setToast({ ok: false, text: `Lỗi tạo quy tắc: ${err instanceof Error ? err.message : String(err)}` });
    } finally {
      setCreatingRule(false);
    }
  };

  const handleRunEvaluation = async () => {
    setEvaluatingRules(true);
    try {
      const res = await postJson<{ success: boolean; message: string; summary: { rules_checked: number; triggered_count: number } }>(
        "/telegram/rules/run-check"
      );
      setToast({ ok: true, text: ` ${res.message}` });
      void loadData();
    } catch (err) {
      setToast({ ok: false, text: `Lỗi chạy quy tắc: ${err instanceof Error ? err.message : String(err)}` });
    } finally {
      setEvaluatingRules(false);
    }
  };

  const handleRunConsoleCommand = async () => {
    if (!consoleCmd.trim()) return;
    setRunningCmd(true);
    try {
      const res = await postJson<{ command: string; response_text: string }>("/telegram/dispatch", {
        command: consoleCmd.trim(),
        actor: "admin_web_console",
      });
      setConsoleOutput(res.response_text);
      void loadData();
    } catch (err) {
      setConsoleOutput(` Lỗi thực thi: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setRunningCmd(false);
    }
  };

  return (
    <div
      className="w-full space-y-6"
      style={{
        color: "#171717",
        fontFamily: 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif',
      }}
    >
      {/* Toast Notification */}
      {toast && (
        <div
          style={{
            position: "fixed",
            bottom: 24,
            right: 24,
            zIndex: 9999,
            background: toast.ok ? "#ffffff" : "#261318",
            color: toast.ok ? "#0070f3" : "#e5484d",
            border: `1px solid ${toast.ok ? "rgba(126,232,192,0.35)" : "rgba(255,125,140,0.35)"}`,
            padding: "12px 20px",
            borderRadius: 8,
            boxShadow: "0 10px 25px rgba(0,0,0,0.5)",
            fontSize: 13,
            fontWeight: 600,
            display: "flex",
            alignItems: "center",
            gap: 10,
          }}
        >
          <span>{toast.ok ? "" : ""}</span>
          <span>{toast.text}</span>
          <button
            onClick={() => setToast(null)}
            style={{ background: "none", border: 0, color: "inherit", cursor: "pointer", marginLeft: 8 }}
          >
            
          </button>
        </div>
      )}

      {/* Header */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", marginBottom: 24 }}>
        <div>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <h1 style={{ margin: 0, fontSize: 24, fontWeight: 700, letterSpacing: "-0.02em" }}>
               Trung tâm Điều khiển Telegram Bot &amp; Quy tắc Tự động hóa
            </h1>
            <span
              style={{
                background: status?.connection_ok ? "rgba(126,232,192,0.15)" : "rgba(255,178,107,0.15)",
                color: status?.connection_ok ? "#0070f3" : "#f5a623",
                border: `1px solid ${status?.connection_ok ? "rgba(126,232,192,0.3)" : "rgba(255,178,107,0.3)"}`,
                borderRadius: 999,
                padding: "2px 10px",
                fontSize: 11,
                fontWeight: 700,
              }}
            >
              {status?.connection_ok ? "Đang kết nối (Live)" : "Chế độ Mock (Kiểm thử)"}
            </span>
          </div>
          <p style={{ margin: "6px 0 0", color: "#666666", fontSize: 13 }}>
            Cấu hình Bot Telegram, bảo mật phân quyền Chat Whitelist và thiết lập các quy tắc cảnh báo, tự động tạm dừng campaign.
          </p>
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", marginTop: 12 }}>
            <button type="button" className={deliveryPaused ? "btn" : "btn danger"} disabled={updatingDelivery} onClick={() => void handleToggleDelivery()}>
              {updatingDelivery ? "Đang cập nhật…" : deliveryPaused ? "Bật lại gửi Telegram" : "Tạm ngưng gửi Telegram"}
            </button>
            <span role="status">{deliveryPaused === null ? "Chưa đọc được trạng thái gửi" : deliveryPaused ? "Đang tạm ngưng" : "Đang cho phép gửi"}</span>
            {deliveryPaused && <small>Lệnh nhắn trong lúc tạm ngưng sẽ được bỏ qua. Tin trong hàng đợi được giữ và gửi theo từng đợt khi bật lại.</small>}
          </div>
        </div>

        <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
          <button
            type="button"
            onClick={() => setPrivacyReveal((v) => !v)}
            style={{
              background: privacyReveal ? "#fef3c7" : "#f1f5f9",
              color: privacyReveal ? "#92400e" : "#334155",
              border: "1px solid rgba(0,0,0,0.12)",
              padding: "8px 14px",
              borderRadius: 6,
              fontSize: 13,
              fontWeight: 600,
              cursor: "pointer",
            }}
          >
            {privacyReveal ? "🙈 Ẩn thông tin nhạy cảm" : "👁 Hiện thông tin nhạy cảm"}
          </button>

          <button
            onClick={handleTestConnection}
            disabled={testingConnection}
            style={{
              background: "rgba(183,164,255,0.12)",
              color: "#0070f3",
              border: "1px solid rgba(183,164,255,0.3)",
              padding: "8px 16px",
              borderRadius: 6,
              fontSize: 13,
              fontWeight: 600,
              cursor: "pointer",
              display: "flex",
              alignItems: "center",
              gap: 6,
            }}
          >
            <span>{testingConnection ? "Đang thử…" : ""}</span>
            <span>Kiểm tra kết nối Bot</span>
          </button>

          <button
            onClick={() => void loadData(true)}
            style={{
              background: "#fafafa",
              color: "#171717",
              border: "1px solid rgba(0,0,0,0.12)",
              padding: "8px 14px",
              borderRadius: 6,
              fontSize: 13,
              cursor: "pointer",
            }}
          >
            Làm mới
          </button>
        </div>
      </div>

      {/* Thanh chọn 4 Tab giống /config */}
      <div className="mb-6 flex flex-wrap gap-2 border-b border-slate-200 pb-3">
        {(
          [
            { id: "connection", label: "1. Kết nối & Bảo mật" },
            { id: "permissions", label: "2. Phân quyền & Khách giao việc" },
            { id: "automation", label: "3. Báo cáo & Tự động hóa" },
            { id: "commands", label: "4. Menu Lệnh & Nhật ký" },
          ] as const
        ).map((tab) => (
          <button
            key={tab.id}
            type="button"
            onClick={() => setActiveTab(tab.id)}
            className={`btn ${activeTab === tab.id ? "primary" : ""}`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {/* TAB 1: KẾT NỐI & BẢO MẬT */}
      {activeTab === "connection" && (
        <>
          {/* KPI Cards Bar */}
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 220px), 1fr))", gap: 14, marginBottom: 24 }}>
        <div style={{ background: "#ffffff", border: "1px solid rgba(0,0,0,0.08)", borderRadius: 10, padding: 16 }}>
          <div style={{ fontSize: 12, color: "#666666" }}>Tên định danh Bot</div>
          <div style={{ fontSize: 18, fontWeight: 700, color: "#171717", marginTop: 4 }}>
            {status?.bot_info?.username ? `@${status.bot_info.username}` : "Chưa liên kết"}
          </div>
          <div style={{ fontSize: 11, color: "#0070f3", marginTop: 2 }}>{status?.bot_info?.first_name || "Bot Mock"}</div>
        </div>

        <div style={{ background: "#ffffff", border: "1px solid rgba(0,0,0,0.08)", borderRadius: 10, padding: 16 }}>
          <div style={{ fontSize: 12, color: "#666666" }}>Quy tắc tự động đang bật</div>
          <div style={{ fontSize: 24, fontWeight: 700, color: "#0070f3", marginTop: 4, fontFamily: "monospace" }}>
            {rules.filter((r) => r.is_enabled).length} / {rules.length}
          </div>
          <div style={{ fontSize: 11, color: "#666666", marginTop: 2 }}>Đang bảo vệ thời gian thực</div>
        </div>

        <div style={{ background: "#ffffff", border: "1px solid rgba(0,0,0,0.08)", borderRadius: 10, padding: 16 }}>
          <div style={{ fontSize: 12, color: "#666666" }}>Chat ID được phân quyền (Whitelist)</div>
          <div style={{ fontSize: 24, fontWeight: 700, color: "#0070f3", marginTop: 4, fontFamily: "monospace" }}>
            {status?.allowed_chat_ids_count ?? 0}
          </div>
          <div style={{ fontSize: 11, color: "#666666", marginTop: 2 }}>
            Admin Chat: {privacyReveal ? (status?.admin_chat_id || "Chưa gán") : "•••••• (Đang che)"}
          </div>
        </div>

        <div style={{ background: "#ffffff", border: "1px solid rgba(0,0,0,0.08)", borderRadius: 10, padding: 16 }}>
          <div style={{ fontSize: 12, color: "#666666" }}>Trạng thái Webhook</div>
          <div style={{ fontSize: 15, fontWeight: 700, color: "#171717", marginTop: 6 }}>
            {status?.webhook_info?.url ? "Đã bật Webhook" : "Chế độ Polling"}
          </div>
          <div style={{ fontSize: 11, color: "#666666", marginTop: 2, fontFamily: "monospace" }}>
            Pending updates: {status?.webhook_info?.pending_update_count ?? 0}
          </div>
        </div>
      </div>

      {/* Form Cấu hình kết nối Bot (Tab 1) */}
      <div style={{ background: "#ffffff", border: "1px solid rgba(0,0,0,0.08)", borderRadius: 12, padding: 20, marginBottom: 24 }}>
          <h2 style={{ fontSize: 16, fontWeight: 700, margin: "0 0 4px" }}> Cấu hình &amp; Bảo mật Telegram Bot</h2>
          <p style={{ margin: "0 0 16px", color: "#666666", fontSize: 12 }}>
            Token được mã hóa Fernet server-side an toàn. Các trường nhạy cảm mặc định được che; bấm <b>👁 Hiện thông tin nhạy cảm</b> ở trên để xem/chỉnh trực tiếp.
          </p>

          <form onSubmit={handleSaveConfig} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
            <div>
              <label style={{ display: "block", fontSize: 12, fontWeight: 600, color: "#666666", marginBottom: 4 }}>
                Telegram Bot Token
              </label>
              <input
                type={privacyReveal ? "text" : "password"}
                placeholder={config?.has_token ? "•••••••••••••••• (Đã lưu token an toàn)" : "Nhập bot token từ @BotFather..."}
                value={botTokenInput}
                onChange={(e) => setBotTokenInput(e.target.value)}
                style={{
                  width: "100%",
                  background: "#fafafa",
                  border: "1px solid rgba(0,0,0,0.12)",
                  borderRadius: 6,
                  padding: "8px 12px",
                  color: "#171717",
                  fontSize: 13,
                  fontFamily: "monospace",
                }}
              />
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div>
                <label style={{ display: "block", fontSize: 12, fontWeight: 600, color: "#666666", marginBottom: 4 }}>
                  Admin Chat ID <span style={{ color: "#0070f3" }}>(Toàn quyền hệ thống)</span>
                </label>
                <input
                  type={privacyReveal ? "text" : "password"}
                  placeholder="Ví dụ: 123456789"
                  value={adminChatIdInput}
                  onChange={(e) => setAdminChatIdInput(e.target.value)}
                  style={{
                    width: "100%",
                    background: "#fafafa",
                    border: "1px solid rgba(0,0,0,0.12)",
                    borderRadius: 6,
                    padding: "8px 12px",
                    color: "#171717",
                    fontSize: 13,
                    fontFamily: "monospace",
                  }}
                />
              </div>

              <div>
                <label style={{ display: "block", fontSize: 12, fontWeight: 600, color: "#666666", marginBottom: 4 }}>
                  Chat ID Nhân viên (Chỉ xem khách hàng được chỉ định)
                </label>
                <input
                  type={privacyReveal ? "text" : "password"}
                  placeholder="123456789, -100987654321"
                  value={allowedChatsInput}
                  onChange={(e) => setAllowedChatsInput(e.target.value)}
                  style={{
                    width: "100%",
                    background: "#fafafa",
                    border: "1px solid rgba(0,0,0,0.12)",
                    borderRadius: 6,
                    padding: "8px 12px",
                    color: "#171717",
                    fontSize: 13,
                    fontFamily: "monospace",
                  }}
                />
              </div>
            </div>

            <div>
              <label style={{ display: "block", fontSize: 12, fontWeight: 600, color: "#666666", marginBottom: 4 }}>
                Webhook URL (Tùy chọn)
              </label>
              {privacyReveal && config?.suggested_webhook_url && webhookUrlInput !== config.suggested_webhook_url && (
                <button
                  type="button"
                  onClick={() => setWebhookUrlInput(config.suggested_webhook_url || "")}
                  style={{ background: "none", border: 0, padding: 0, marginBottom: 6, color: "#0070f3", fontSize: 11, cursor: "pointer", textAlign: "left" }}
                >
                  Dùng URL của máy chủ này: {config.suggested_webhook_url}
                </button>
              )}
              <input
                type={privacyReveal ? "text" : "password"}
                placeholder="https://your-domain.com/api/v1/telegram/webhook"
                value={webhookUrlInput}
                onChange={(e) => setWebhookUrlInput(e.target.value)}
                style={{
                  width: "100%",
                  background: "#fafafa",
                  border: "1px solid rgba(0,0,0,0.12)",
                  borderRadius: 6,
                  padding: "8px 12px",
                  color: "#171717",
                  fontSize: 13,
                  fontFamily: "monospace",
                }}
              />
            </div>

            <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 4 }}>
              <button
                type="submit"
                disabled={savingConfig}
                style={{
                  background: "#0070f3",
                  color: "#fff",
                  border: 0,
                  borderRadius: 6,
                  padding: "8px 18px",
                  fontSize: 13,
                  fontWeight: 600,
                  cursor: "pointer",
                }}
              >
                {savingConfig ? "Đang lưu…" : "Lưu cấu hình an toàn"}
              </button>
            </div>
          </form>

          {/* Quick Guide */}
          <div style={{ marginTop: 18, background: "#fafafa", border: "1px solid rgba(0,0,0,0.06)", borderRadius: 8, padding: 12 }}>
            <div style={{ fontSize: 12, fontWeight: 700, color: "#f5a623", marginBottom: 6 }}> Hướng dẫn lấy Chat ID Telegram:</div>
            <ol style={{ margin: 0, paddingLeft: 18, fontSize: 11, color: "#666666", lineHeight: 1.6 }}>
              <li>Chat với bot <code>@userinfobot</code> hoặc <code>@getidsbot</code> trên Telegram để xem ID cá nhân.</li>
              <li>Nếu muốn bot gửi vào nhóm, thêm bot vào nhóm và lấy Chat ID dạng âm (ví dụ: <code>-100...</code>).</li>
              <li>Nhập Chat ID của <b>nhân viên</b> vào ô phía trên để cấp toàn quyền điều khiển.</li>
              <li><b>Khách hàng</b> nhắn riêng <code>/start</code> để lấy Chat ID nếu chưa liên kết. Vào Khách hàng → Chỉnh sửa, lưu Chat ID và @username hiện tại, rồi gán TKQC. Khách nhắn riêng <code>/tk</code> để xem các tài khoản được gán.</li>
              <li>Webhook Secret được hệ thống tự tạo và lưu mã hóa khi bạn lưu Webhook URL — không cần tự nghĩ ra.</li>
            </ol>
          </div>
      </div>
        </>
      )}

      {/* TAB 2: PHÂN QUYỀN & KHÁCH GIAO VIỆC */}
      {activeTab === "permissions" && (
        <div className="space-y-6">
          <PermissionsMatrixPanel />

          <div style={{ background: "#ffffff", border: "1px solid rgba(0,0,0,0.08)", borderRadius: 12, padding: 20, display: "flex", flexDirection: "column", gap: 16 }}>
            {/* Phân quyền Nhân viên ↔ Khách hàng (rút gọn, đồng bộ từ CRM Nhân viên) */}
            <div style={{ background: "#f8fafc", border: "1px solid rgba(0,0,0,0.08)", borderRadius: 8, padding: 12 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8, marginBottom: 10 }}>
                <div>
                  <strong style={{ fontSize: 13, color: "#171717" }}>Phân quyền Nhân viên ↔ Khách hàng (CRM)</strong>
                  <div style={{ fontSize: 11, color: "#666666" }}>
                    Admin (<code>{privacyReveal ? (adminChatIdInput || "chưa đặt") : "••••••"}</code>): <b>Toàn quyền</b> · Nhân viên được đồng bộ tự động từ{" "}
                    <Link href="/staff" style={{ color: "#0070f3", fontWeight: 600 }}>
                      CRM Nhân viên
                    </Link>{" "}
                    &amp;{" "}
                    <Link href="/teams" style={{ color: "#0070f3", fontWeight: 600 }}>
                      Team
                    </Link>
                    .
                  </div>
                </div>
                <Link href="/staff" className="btn" style={{ fontSize: 11, padding: "4px 10px" }}>
                  Mở CRM Nhân viên →
                </Link>
              </div>

              {crmStaff.length === 0 ? (
                <div style={{ fontSize: 12, color: "#666666" }}>
                  Chưa có nhân viên nào trong CRM Nhân viên.
                </div>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  {crmStaff.map((s) => {
                    const teamsList = s.full_team_names || [];
                    const scopeLabel =
                      teamsList.length > 0
                        ? `Phạm vi: Toàn bộ Team ${teamsList.join(", ")} (${s.customers_count} khách)`
                        : s.customers_count > 0
                        ? `Đang quản lý ${s.customers_count} khách`
                        : "Chưa gán khách (Bị khóa tra cứu)";
                    return (
                      <div
                        key={s.id}
                        style={{
                          background: "#fff",
                          border: "1px solid rgba(0,0,0,0.08)",
                          borderRadius: 6,
                          padding: "8px 10px",
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          flexWrap: "wrap",
                          gap: 8,
                          fontSize: 12,
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          <strong>{s.name}</strong>
                          {teamsList.length > 0 && (
                            <span className="pill good" style={{ fontSize: 11 }}>
                              Team {teamsList.join(", ")}
                            </span>
                          )}
                          <code style={{ fontSize: 11, color: "#475569" }}>
                            {s.telegram_chat_id ? (privacyReveal ? `Chat ID: ${s.telegram_chat_id}` : "Chat ID: ••••••") : "Chưa gắn Chat ID"}
                          </code>
                          <span
                            className={`pill ${s.customers_count > 0 ? "good" : "warn"}`}
                            style={{ fontSize: 11 }}
                          >
                            {scopeLabel}
                          </span>
                        </div>
                        <Link
                          href={`/staff/${s.id}`}
                          style={{ fontSize: 11, fontWeight: 600, color: "#0070f3", whiteSpace: "nowrap" }}
                        >
                          Quản lý tại CRM Nhân viên →
                        </Link>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            {/* Chỉ định Khách hàng được phép nhắn giao việc trực tiếp qua Bot (mặc định thu gọn để bảo mật) */}
            <div style={{ background: "#f8fafc", border: "1px solid rgba(0,0,0,0.08)", borderRadius: 8, padding: 12 }}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <strong style={{ fontSize: 13, color: "#171717" }}>
                    Khách hàng được chỉ định nhắn giao việc lên Dashboard
                  </strong>
                  <div style={{ fontSize: 11, color: "#666666" }}>
                    Đang bật {customers.filter((c) => Boolean(c.allow_bot_inbox)).length} / {customers.length} khách (mặc định thu gọn để tránh lộ danh sách khách).
                  </div>
                </div>
                <button
                  type="button"
                  className="btn"
                  style={{ fontSize: 12, padding: "5px 12px" }}
                  onClick={() => setInboxExpanded((v) => !v)}
                >
                  {inboxExpanded ? "Thu gọn danh sách ▲" : "Mở chỉnh sửa danh sách ▼"}
                </button>
              </div>
              {inboxExpanded && (() => {
                const enabledCount = customers.filter((c) => Boolean(c.allow_bot_inbox)).length;
                const q = botInboxSearch.trim().toLowerCase();
                const filtered = customers.filter((c) => {
                  if (botInboxFilter === "linked" && !(c.telegram_chat_id && c.telegram_username)) return false;
                  if (botInboxFilter === "enabled" && !c.allow_bot_inbox) return false;
                  if (!q) return true;
                  return (
                    c.name.toLowerCase().includes(q) ||
                    String(c.id).includes(q.replace(/^#/, "")) ||
                    (c.telegram_username || "").toLowerCase().includes(q.replace(/^@/, ""))
                  );
                });
                return (
                  <div className="mt-3 border-t border-slate-200 pt-3">
                    <div className="mb-2 flex flex-wrap items-center gap-2">
                      <input
                        type="search"
                        value={botInboxSearch}
                        onChange={(e) => setBotInboxSearch(e.target.value)}
                        placeholder="Tìm theo tên khách, #ID hoặc @username…"
                        className="min-w-0 flex-1 rounded border border-slate-200 bg-white px-2.5 py-1 text-xs"
                      />
                      <div className="flex flex-wrap gap-1">
                        {(
                          [
                            { key: "all", label: "Tất cả" },
                            { key: "linked", label: "Đã gắn Telegram" },
                            { key: "enabled", label: "Đang bật" },
                          ] as const
                        ).map((tab) => (
                          <button
                            key={tab.key}
                            type="button"
                            className={`btn ${botInboxFilter === tab.key ? "primary" : ""}`}
                            style={{ padding: "3px 8px", fontSize: 11 }}
                            onClick={() => setBotInboxFilter(tab.key)}
                          >
                            {tab.label}
                          </button>
                        ))}
                      </div>
                    </div>

                    <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap gap-1.5">
                        <button
                          type="button"
                          className="btn"
                          style={{ padding: "3px 8px", fontSize: 11 }}
                          onClick={() => {
                            const fSet = new Set(filtered.map((c) => c.id));
                            setCustomers((prev) =>
                              prev.map((item) => (fSet.has(item.id) ? { ...item, allow_bot_inbox: true } : item))
                            );
                          }}
                        >
                          Chọn tất cả đang lọc ({filtered.length})
                        </button>
                        <button
                          type="button"
                          className="btn"
                          style={{ padding: "3px 8px", fontSize: 11 }}
                          onClick={() => {
                            const fSet = new Set(filtered.map((c) => c.id));
                            setCustomers((prev) =>
                              prev.map((item) => (fSet.has(item.id) ? { ...item, allow_bot_inbox: false } : item))
                            );
                          }}
                        >
                          Bỏ chọn đang lọc
                        </button>
                      </div>
                      <button
                        type="button"
                        className="btn primary"
                        style={{ padding: "4px 12px", fontSize: 12 }}
                        disabled={savingBotInbox}
                        onClick={async () => {
                          setSavingBotInbox(true);
                          try {
                            const enabledIds = customers.filter((c) => Boolean(c.allow_bot_inbox)).map((c) => c.id);
                            const res = await putJson<{ ok: boolean; enabled_count: number }>("/customers/bot-inbox/bulk", {
                              enabled_customer_ids: enabledIds,
                            });
                            setToast({
                              ok: true,
                              text: `Đã lưu danh sách chỉ định (${res.enabled_count} khách được phép nhắn giao việc).`,
                            });
                          } catch (err) {
                            setToast({
                              ok: false,
                              text: err instanceof Error ? err.message : "Không lưu được danh sách khách hàng.",
                            });
                          } finally {
                            setSavingBotInbox(false);
                          }
                        }}
                      >
                        {savingBotInbox ? "Đang lưu…" : "Lưu danh sách"}
                      </button>
                    </div>

                    {filtered.length === 0 ? (
                      <div style={{ fontSize: 12, color: "#666666" }}>Không có khách hàng nào khớp bộ lọc.</div>
                    ) : (
                      <div className="grid max-h-60 grid-cols-1 gap-1.5 overflow-y-auto sm:grid-cols-2">
                        {filtered.map((c) => {
                          const hasTg = Boolean(c.telegram_chat_id && c.telegram_username);
                          return (
                            <label
                              key={c.id}
                              style={{
                                display: "flex",
                                alignItems: "center",
                                gap: 8,
                                background: "#fff",
                                border: "1px solid rgba(0,0,0,0.08)",
                                borderRadius: 6,
                                padding: "6px 8px",
                                fontSize: 12,
                                cursor: "pointer",
                              }}
                            >
                              <input
                                type="checkbox"
                                checked={Boolean(c.allow_bot_inbox)}
                                onChange={(e) => {
                                  const nextVal = e.target.checked;
                                  setCustomers((prev) =>
                                    prev.map((item) => (item.id === c.id ? { ...item, allow_bot_inbox: nextVal } : item))
                                  );
                                }}
                              />
                              <div className="min-w-0 flex-1">
                                <div className="truncate font-semibold">
                                  #{c.id} {c.name}
                                </div>
                                <div className="truncate text-[11px] text-slate-500">
                                  {hasTg ? `@${c.telegram_username}` : "Chưa gắn Telegram"}
                                </div>
                              </div>
                            </label>
                          );
                        })}
                      </div>
                    )}
                  </div>
                );
              })()}
            </div>
          </div>
        </div>
      )}

      {/* TAB 3: BÁO CÁO & TỰ ĐỘNG HÓA */}
      {activeTab === "automation" && (
        <div className="space-y-6">
      {/* Tự động gửi báo cáo chi tiêu hàng ngày cho Khách hàng */}
      <div style={{ background: "#ffffff", border: "1px solid rgba(0,0,0,0.08)", borderRadius: 12, padding: 20, marginBottom: 24 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 12, marginBottom: 14 }}>
          <div>
            <h2 style={{ fontSize: 16, fontWeight: 700, margin: "0 0 4px" }}>
              Tự động gửi báo cáo chi tiêu hàng ngày cho Khách hàng
            </h2>
            <p style={{ margin: 0, color: "#666666", fontSize: 12 }}>
              Tự động đọc số liệu từ Google Sheet và gửi mỗi ngày 1 lần cho khách đã có đủ Telegram Chat ID &amp; @username.
            </p>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 13, fontWeight: 600, cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={dailyEnabled}
                onChange={(e) => setDailyEnabled(e.target.checked)}
              />
              <span>{dailyEnabled ? `Đang BẬT (gửi lúc ${dailyTime} hàng ngày)` : "Đang TẮT"}</span>
            </label>
            <input
              type="time"
              step="60"
              aria-label="Giờ gửi báo cáo hàng ngày"
              value={dailyTime}
              onChange={(e) => setDailyTime(e.target.value)}
              style={{ border: "1px solid rgba(0,0,0,0.15)", borderRadius: 6, padding: "6px 10px", fontSize: 13, fontFamily: "monospace" }}
            />
            <button
              type="button"
              disabled={savingDaily}
              onClick={() => void handleSaveDailyConfig()}
              style={{ background: "#0070f3", color: "#fff", border: 0, borderRadius: 6, padding: "7px 14px", fontSize: 12, fontWeight: 600, cursor: "pointer" }}
            >
              {savingDaily ? "Đang lưu…" : "Lưu lịch gửi"}
            </button>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <div style={{ background: "#fafafa", border: "1px solid rgba(0,0,0,0.06)", borderRadius: 8, padding: 12 }}>
            <div style={{ fontSize: 12, fontWeight: 700, marginBottom: 8 }}>
              Khách hàng đủ điều kiện nhận báo cáo ({eligibleCustomers.length})
              {eligibleCustomers.some((c) => c.missing_sheet_link) && (
                <span style={{ marginLeft: 8, color: "#dc2626", fontWeight: 700 }}>
                  ⚠️ Có khách thiếu link bảng sheet!
                </span>
              )}
            </div>
            {eligibleCustomers.length === 0 ? (
              <div style={{ fontSize: 12, color: "#666666" }}>
                Chưa có khách hàng nào có đủ cả Telegram Chat ID và @username.
              </div>
            ) : (
              <div style={{ maxHeight: 160, overflowY: "auto", display: "flex", flexDirection: "column", gap: 6 }}>
                {eligibleCustomers.map((c) => (
                  <div
                    key={c.id}
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      flexWrap: "wrap",
                      gap: 6,
                      fontSize: 12,
                      background: c.missing_sheet_link ? "#fef2f2" : "#fff",
                      padding: "6px 8px",
                      borderRadius: 6,
                      border: c.missing_sheet_link ? "1px solid #fca5a5" : "1px solid rgba(0,0,0,0.06)",
                    }}
                  >
                    <strong>
                      #{c.id} {c.name}{" "}
                      {c.missing_sheet_link && (
                        <span style={{ color: "#dc2626", fontSize: 11 }}>(⚠️ Thiếu link sheet)</span>
                      )}
                    </strong>
                    <span style={{ fontFamily: "monospace", color: "#555" }}>
                      @{c.telegram_username} · {c.telegram_chat_id}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div style={{ background: "#fafafa", border: "1px solid rgba(0,0,0,0.06)", borderRadius: 8, padding: 12 }}>
            <div style={{ fontSize: 12, fontWeight: 700, marginBottom: 8 }}>
              Xem trước &amp; Gửi test ngay
            </div>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 10 }}>
              <select
                value={selectedTestCustomerId}
                onChange={(e) => setSelectedTestCustomerId(Number(e.target.value))}
                style={{ flex: 1, minWidth: 160, background: "#fff", border: "1px solid rgba(0,0,0,0.12)", borderRadius: 6, padding: "6px 8px", fontSize: 12 }}
              >
                <option value={0}>-- Chọn khách hàng --</option>
                {eligibleCustomers.map((c) => (
                  <option key={c.id} value={c.id}>
                    #{c.id} {c.name} (@{c.telegram_username})
                  </option>
                ))}
              </select>
              <button
                type="button"
                disabled={testingDaily || !selectedTestCustomerId}
                onClick={() => void handlePreviewDailyReport()}
                style={{ background: "#fff", border: "1px solid rgba(0,0,0,0.15)", borderRadius: 6, padding: "6px 10px", fontSize: 12, fontWeight: 600, cursor: "pointer" }}
              >
                Xem trước (Preview)
              </button>
              <button
                type="button"
                disabled={testingDaily || !selectedTestCustomerId}
                onClick={() => void handleSendTestDailyReport()}
                style={{ background: "#10b981", color: "#fff", border: 0, borderRadius: 6, padding: "6px 12px", fontSize: 12, fontWeight: 600, cursor: "pointer" }}
              >
                Gửi test cho 1 khách
              </button>
            </div>
            {dailyPreviewHtml && (
              <div
                style={{ background: "#fff", border: "1px solid rgba(0,0,0,0.1)", borderRadius: 6, padding: 10, fontSize: 12, whiteSpace: "pre-wrap", lineHeight: 1.5 }}
                dangerouslySetInnerHTML={{ __html: dailyPreviewHtml }}
              />
            )}
          </div>
        </div>
      </div>


      <DailyBroadcastPanel />

          {/* PHẦN 1: BẢNG QUY TẮC TỰ ĐỘNG HÓA (Automation Rules Builder) */}
          <div className="min-w-0" style={{ background: "#ffffff", border: "1px solid rgba(0,0,0,0.08)", borderRadius: 12, padding: 20 }}>
          <div className="flex flex-wrap items-center justify-between gap-2" style={{ marginBottom: 16 }}>
            <div>
              <h2 style={{ fontSize: 16, fontWeight: 700, margin: 0 }}> Quy tắc Tự động hóa (Automation Rules)</h2>
              <div style={{ fontSize: 12, color: "#666666", marginTop: 2 }}>
                Tự động kiểm tra chi tiêu, tạm dừng chiến dịch và gửi thông báo khẩn cấp tới Telegram.
              </div>
            </div>

            <div style={{ display: "flex", gap: 8 }}>
              <button
                onClick={handleRunEvaluation}
                disabled={evaluatingRules}
                style={{
                  background: "rgba(126,232,192,0.12)",
                  color: "#0070f3",
                  border: "1px solid rgba(126,232,192,0.3)",
                  padding: "6px 12px",
                  borderRadius: 6,
                  fontSize: 12,
                  fontWeight: 600,
                  cursor: "pointer",
                }}
              >
                {evaluatingRules ? "Đang quét…" : " Quét quy tắc ngay"}
              </button>

              <button
                onClick={() => setShowAddRuleModal(true)}
                style={{
                  background: "#0070f3",
                  color: "#fff",
                  border: 0,
                  padding: "6px 12px",
                  borderRadius: 6,
                  fontSize: 12,
                  fontWeight: 700,
                  cursor: "pointer",
                }}
              >
                + Thêm quy tắc
              </button>
            </div>
          </div>

          <div style={{ overflowX: "auto" }}>
            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13, background: "transparent" }}>
              <thead>
                <tr style={{ borderBottom: "1px solid rgba(0,0,0,0.08)", color: "#666666", textAlign: "left" }}>
                  <th style={{ padding: "8px 10px", fontWeight: 600 }}>Tên quy tắc</th>
                  <th style={{ padding: "8px 10px", fontWeight: 600 }}>Ngưỡng kích hoạt</th>
                  <th style={{ padding: "8px 10px", fontWeight: 600 }}>Hành động</th>
                  <th style={{ padding: "8px 10px", fontWeight: 600 }}>Lần chạy gần nhất</th>
                  <th style={{ padding: "8px 10px", fontWeight: 600, textAlign: "center" }}>Trạng thái</th>
                  <th style={{ padding: "8px 10px", fontWeight: 600, textAlign: "right" }}>Xoá</th>
                </tr>
              </thead>
              <tbody>
                {rules.map((rule) => {
                  const isAutoPause = rule.action_type === "AUTO_PAUSE";

                  return (
                    <tr
                      key={rule.id}
                      style={{
                        borderBottom: "1px solid rgba(0,0,0,0.04)",
                        transition: "background 0.15s",
                      }}
                    >
                      <td style={{ padding: "12px 10px" }}>
                        <div style={{ fontWeight: 600, color: rule.is_enabled ? "#fff" : "#666666" }}>
                          {rule.name}
                        </div>
                        <div style={{ fontSize: 11, color: "#666666", marginTop: 2 }}>
                          Mã: <code style={{ fontFamily: "monospace" }}>{rule.rule_type}</code>
                        </div>
                      </td>

                      <td style={{ padding: "12px 10px", fontFamily: "monospace", fontSize: 13, fontWeight: 600, color: "#f5a623" }}>
                        {rule.threshold > 0 ? `${fmtVnd(rule.threshold)} ${rule.currency}` : "Định kỳ"}
                      </td>

                      <td style={{ padding: "12px 10px" }}>
                        <span
                          style={{
                            display: "inline-block",
                            padding: "2px 8px",
                            borderRadius: 4,
                            fontSize: 11,
                            fontWeight: 700,
                            background: isAutoPause ? "rgba(255,125,140,0.15)" : "rgba(183,164,255,0.15)",
                            color: isAutoPause ? "#e5484d" : "#0070f3",
                            border: `1px solid ${isAutoPause ? "rgba(255,125,140,0.3)" : "rgba(183,164,255,0.3)"}`,
                          }}
                        >
                          {isAutoPause ? " Tự động dừng" : " Báo Telegram"}
                        </span>
                      </td>

                      <td style={{ padding: "12px 10px", fontSize: 11, color: "#666666" }}>
                        {rule.last_triggered_at ? fmtTime(rule.last_triggered_at) : "Chưa kích hoạt"}
                        <div style={{ fontFamily: "monospace", color: "#666666", marginTop: 1 }}>
                          Trigger: {rule.trigger_count} lần
                        </div>
                      </td>

                      <td style={{ padding: "12px 10px", textAlign: "center" }}>
                        {/* Lucian-UXUI Stretchy Switch Toggle Inspired */}
                        <button
                          type="button"
                          role="switch"
                          aria-checked={rule.is_enabled}
                          onClick={() => void handleToggleRule(rule.id, rule.is_enabled)}
                          style={{
                            width: 44,
                            height: 24,
                            borderRadius: 999,
                            background: rule.is_enabled ? "#0070f3" : "#252632",
                            border: "1px solid rgba(0,0,0,0.15)",
                            padding: 2,
                            position: "relative",
                            cursor: "pointer",
                            transition: "background 0.25s ease",
                            display: "inline-block",
                          }}
                        >
                          <span
                            style={{
                              display: "block",
                              width: 18,
                              height: 18,
                              borderRadius: 999,
                              background: "#fff",
                              position: "absolute",
                              top: 2,
                              left: rule.is_enabled ? 22 : 2,
                              transition: "left 0.25s cubic-bezier(0.34, 1.45, 0.64, 1)",
                              boxShadow: "0 2px 4px rgba(0,0,0,0.3)",
                            }}
                          />
                        </button>
                      </td>

                      <td style={{ padding: "12px 10px", textAlign: "right" }}>
                        <button
                          onClick={() => void handleDeleteRule(rule.id, rule.name)}
                          style={{
                            background: "none",
                            border: 0,
                            color: "rgba(255,125,140,0.7)",
                            cursor: "pointer",
                            fontSize: 14,
                          }}
                          title="Xoá quy tắc"
                        >
                          
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
        </div>
      )}

      {/* TAB 4: MENU LỆNH & NHẬT KÝ */}
      {activeTab === "commands" && (
        <div className="space-y-6">
          <div style={{ background: "#ffffff", border: "1px solid rgba(0,0,0,0.08)", borderRadius: 12, padding: 16, display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            <button type="button" className="btn" onClick={() => void handleUpdateCommands()} disabled={updatingCommands || !config?.has_token}>
              {updatingCommands ? "Đang cập nhật…" : "Cập nhật menu lệnh Telegram"}
            </button>
            <small>Khách hàng: /start, /myid, /balance, /accounts · Nhân viên/Admin: /menu, /myid (dùng bảng nút bấm).</small>
          </div>
          <CommandMenuPanel />

      {/* Grid: Console Runner & Live Activity Logs */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        {/* Console Trực tiếp */}
        <div className="min-w-0" style={{ background: "#ffffff", border: "1px solid rgba(0,0,0,0.08)", borderRadius: 12, padding: 20 }}>
          <h2 style={{ fontSize: 16, fontWeight: 700, margin: "0 0 4px" }}> Bảng điều khiển thử nghiệm (Web Console)</h2>
          <p style={{ margin: "0 0 14px", color: "#666666", fontSize: 12 }}>
            Mô phỏng gửi lệnh bot như trên Telegram để kiểm tra phản hồi tức thì.
          </p>

          <div style={{ display: "flex", gap: 8, marginBottom: 12 }}>
            <input
              type="text"
              value={consoleCmd}
              onChange={(e) => setConsoleCmd(e.target.value)}
              placeholder="Nhập lệnh: /tk, /baocao today, /status, /batcamp cmp_1001..."
              style={{
                flex: 1,
                background: "#ffffff",
                border: "1px solid rgba(0,0,0,0.15)",
                borderRadius: 6,
                padding: "8px 12px",
                color: "#0070f3",
                fontSize: 13,
                fontFamily: "monospace",
              }}
            />
            <button
              onClick={handleRunConsoleCommand}
              disabled={runningCmd}
              style={{
                background: "#0070f3",
                color: "#fff",
                border: 0,
                borderRadius: 6,
                padding: "8px 16px",
                fontSize: 13,
                fontWeight: 700,
                cursor: "pointer",
              }}
            >
              {runningCmd ? "Đang chạy…" : "Gửi lệnh"}
            </button>
          </div>

          <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 14 }}>
            {["/tk", "/baocao today", "/status", "/help"].map((cmd) => (
              <button
                key={cmd}
                onClick={() => setConsoleCmd(cmd)}
                style={{
                  background: "#fafafa",
                  color: "#0070f3",
                  border: "1px solid rgba(183,164,255,0.2)",
                  borderRadius: 4,
                  padding: "3px 8px",
                  fontSize: 11,
                  fontFamily: "monospace",
                  cursor: "pointer",
                }}
              >
                {cmd}
              </button>
            ))}
          </div>

          <div
            style={{
              background: "#ffffff",
              border: "1px solid rgba(0,0,0,0.06)",
              borderRadius: 8,
              padding: 14,
              minHeight: 180,
              maxHeight: 280,
              overflowY: "auto",
              fontFamily: "monospace",
              fontSize: 12,
              lineHeight: 1.6,
              color: "#171717",
              whiteSpace: "pre-wrap",
            }}
          >
            {consoleOutput ? (
              <div dangerouslySetInnerHTML={{ __html: consoleOutput }} />
            ) : (
              <span style={{ color: "#666666" }}>
                Nhấn [Gửi lệnh] để kiểm tra kết quả phản hồi của Bot Agent tại đây…
              </span>
            )}
          </div>
        </div>

        {/* Nhật ký tương tác (Activity Logs) */}
        <div className="min-w-0" style={{ background: "#ffffff", border: "1px solid rgba(0,0,0,0.08)", borderRadius: 12, padding: 20 }}>
          <div className="flex flex-wrap items-center justify-between gap-2" style={{ marginBottom: 12 }}>
            <h2 style={{ fontSize: 16, fontWeight: 700, margin: 0 }}> Nhật ký hoạt động Bot gần đây</h2>
            <span style={{ fontSize: 12, color: "#666666" }}>{logs.length} sự kiện · Tự cập nhật mỗi 3 giây</span>
          </div>
          {logsError && <p role="status" style={{ fontSize: 12 }}>Chưa tải được nhật ký mới. Hệ thống sẽ tự thử lại.</p>}

          <div className="w-full overflow-x-auto" style={{ maxHeight: 310, overflowY: "auto" }}>
            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12, background: "transparent" }}>
              <thead>
                <tr style={{ borderBottom: "1px solid rgba(0,0,0,0.08)", color: "#666666", textAlign: "left" }}>
                  <th style={{ padding: "6px 8px" }}>Thời gian</th>
                  <th style={{ padding: "6px 8px" }}>Người gửi</th>
                  <th style={{ padding: "6px 8px" }}>Lệnh</th>
                  <th style={{ padding: "6px 8px" }}>Kết quả</th>
                </tr>
              </thead>
              <tbody>
                {logs.map((log) => {
                  const isOk = log.status === "SUCCESS";
                  const isReject = log.status === "REJECTED";
                  const isProcessing = log.status === "PROCESSING";
                  const isPaused = log.status === "PAUSED";

                  return (
                    <tr key={log.id} style={{ borderBottom: "1px solid rgba(0,0,0,0.04)" }}>
                      <td style={{ padding: "8px 8px", color: "#666666", fontSize: 11, fontFamily: "monospace" }}>
                        {log.created_at ? fmtTime(log.created_at) : "—"}
                      </td>
                      <td style={{ padding: "8px 8px" }}>
                        <b>{log.username}</b>
                        <div style={{ fontSize: 10, color: "#666666", fontFamily: "monospace" }}>
                          ID: {log.chat_id}
                        </div>
                      </td>
                      <td style={{ padding: "8px 8px", fontFamily: "monospace", color: "#0070f3" }}>{log.command}</td>
                      <td style={{ padding: "8px 8px" }}>
                        <span
                          style={{
                            padding: "2px 6px",
                            borderRadius: 4,
                            fontSize: 10,
                            fontWeight: 700,
                            background: isOk ? "rgba(126,232,192,0.15)" : isReject || isProcessing || isPaused ? "rgba(255,178,107,0.15)" : "rgba(255,125,140,0.15)",
                            color: isOk ? "#0070f3" : isReject || isProcessing || isPaused ? "#f5a623" : "#e5484d",
                          }}
                        >
                          {isOk ? "Thành công" : isReject ? "Từ chối" : isProcessing ? "Đang gửi" : isPaused ? "Tạm ngưng" : "Lỗi"}
                        </span>
                      </td>
                    </tr>
                  );
                })}
                {logs.length === 0 && (
                  <tr>
                    <td colSpan={4} style={{ padding: "20px 8px", textAlign: "center", color: "#666666" }}>
                      Chưa có nhật ký hoạt động nào.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>
        </div>
      )}

      {/* MODAL: Thêm quy tắc tự động hóa */}
      {showAddRuleModal && (
        <div
          style={{
            position: "fixed",
            inset: 0,
            background: "rgba(0,0,0,0.75)",
            backdropFilter: "blur(4px)",
            display: "grid",
            placeItems: "center",
            zIndex: 9999,
            padding: 16,
          }}
        >
          <div
            style={{
              background: "#ffffff",
              border: "1px solid rgba(0,0,0,0.15)",
              borderRadius: 12,
              padding: 24,
              maxWidth: 500,
              width: "100%",
              boxShadow: "0 20px 50px rgba(0,0,0,0.8)",
            }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 16 }}>
              <h3 style={{ margin: 0, fontSize: 17, fontWeight: 700, color: "#171717" }}>
                 Thêm Quy tắc Tự động hóa mới
              </h3>
              <button
                onClick={() => setShowAddRuleModal(false)}
                style={{ background: "none", border: 0, color: "#666666", fontSize: 18, cursor: "pointer" }}
              >
                
              </button>
            </div>

            <form onSubmit={handleCreateRule} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <div>
                <label style={{ display: "block", fontSize: 12, fontWeight: 600, color: "#666666", marginBottom: 4 }}>
                  Tên quy tắc *
                </label>
                <input
                  type="text"
                  required
                  placeholder="Ví dụ: Tự động dừng camp khi chi tiêu vượt 8 triệu..."
                  value={ruleName}
                  onChange={(e) => setRuleName(e.target.value)}
                  style={{
                    width: "100%",
                    background: "#fafafa",
                    border: "1px solid rgba(0,0,0,0.12)",
                    borderRadius: 6,
                    padding: "8px 12px",
                    color: "#171717",
                    fontSize: 13,
                  }}
                />
              </div>

              <div>
                <label style={{ display: "block", fontSize: 12, fontWeight: 600, color: "#666666", marginBottom: 4 }}>
                  Loại quy tắc
                </label>
                <select
                  value={ruleType}
                  onChange={(e) => {
                    const val = e.target.value;
                    setRuleType(val);
                    if (val === "ALERT_LOW_VCC_BALANCE") {
                      setRuleCurrency("USD");
                      setRuleThreshold("50");
                      setRuleAction("TELEGRAM_ALERT");
                    } else if (val === "AUTO_PAUSE_SPEND_LIMIT") {
                      setRuleCurrency("VND");
                      setRuleThreshold("10000000");
                      setRuleAction("AUTO_PAUSE");
                    }
                  }}
                  style={{
                    width: "100%",
                    background: "#fafafa",
                    border: "1px solid rgba(0,0,0,0.12)",
                    borderRadius: 6,
                    padding: "8px 12px",
                    color: "#171717",
                    fontSize: 13,
                  }}
                >
                  <option value="AUTO_PAUSE_SPEND_LIMIT">Tự động tạm dừng chiến dịch khi chi tiêu vượt hạn mức</option>
                  <option value="ALERT_LOW_VCC_BALANCE">Cảnh báo số dư thẻ ảo VCC PingPong thấp</option>
                  <option value="ALERT_HIGH_DRIFT_SPEND">Cảnh báo tiền trôi bất thường vượt mức</option>
                  <option value="DAILY_REPORT_SCHEDULE">Báo cáo tóm tắt hiệu suất hàng ngày</option>
                </select>
              </div>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label style={{ display: "block", fontSize: 12, fontWeight: 600, color: "#666666", marginBottom: 4 }}>
                    Ngưỡng kích hoạt
                  </label>
                  <input
                    type="text"
                    required
                    value={ruleThreshold}
                    onChange={(e) => setRuleThreshold(e.target.value)}
                    style={{
                      width: "100%",
                      background: "#fafafa",
                      border: "1px solid rgba(0,0,0,0.12)",
                      borderRadius: 6,
                      padding: "8px 12px",
                      color: "#171717",
                      fontSize: 13,
                      fontFamily: "monospace",
                    }}
                  />
                </div>

                <div>
                  <label style={{ display: "block", fontSize: 12, fontWeight: 600, color: "#666666", marginBottom: 4 }}>
                    Đơn vị tiền tệ
                  </label>
                  <select
                    value={ruleCurrency}
                    onChange={(e) => setRuleCurrency(e.target.value)}
                    style={{
                      width: "100%",
                      background: "#fafafa",
                      border: "1px solid rgba(0,0,0,0.12)",
                      borderRadius: 6,
                      padding: "8px 12px",
                      color: "#171717",
                      fontSize: 13,
                    }}
                  >
                    <option value="VND">VND (Việt Nam Đồng)</option>
                    <option value="USD">USD (Đô la Mỹ)</option>
                  </select>
                </div>
              </div>

              <div>
                <label style={{ display: "block", fontSize: 12, fontWeight: 600, color: "#666666", marginBottom: 4 }}>
                  Hành động thực thi
                </label>
                <select
                  value={ruleAction}
                  onChange={(e) => setRuleAction(e.target.value)}
                  style={{
                    width: "100%",
                    background: "#fafafa",
                    border: "1px solid rgba(0,0,0,0.12)",
                    borderRadius: 6,
                    padding: "8px 12px",
                    color: "#171717",
                    fontSize: 13,
                  }}
                >
                  <option value="AUTO_PAUSE">Tự động chuyển chiến dịch sang PAUSED và báo Telegram</option>
                  <option value="TELEGRAM_ALERT">Chỉ gửi tin nhắn cảnh báo tới Telegram Admin</option>
                  <option value="DAILY_DIGEST">Gửi báo cáo tóm tắt định kỳ</option>
                </select>
              </div>

              <div style={{ display: "flex", justifyContent: "flex-end", gap: 10, marginTop: 8 }}>
                <button
                  type="button"
                  onClick={() => setShowAddRuleModal(false)}
                  style={{
                    background: "#fafafa",
                    color: "#666666",
                    border: "1px solid rgba(0,0,0,0.12)",
                    borderRadius: 6,
                    padding: "8px 16px",
                    fontSize: 13,
                    cursor: "pointer",
                  }}
                >
                  Hủy
                </button>
                <button
                  type="submit"
                  disabled={creatingRule}
                  style={{
                    background: "#0070f3",
                    color: "#fff",
                    border: 0,
                    borderRadius: 6,
                    padding: "8px 18px",
                    fontSize: 13,
                    fontWeight: 700,
                    cursor: "pointer",
                  }}
                >
                  {creatingRule ? "Đang tạo…" : "Tạo quy tắc ngay"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
