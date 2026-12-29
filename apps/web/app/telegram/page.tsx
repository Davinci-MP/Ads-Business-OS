"use client";

import { Modal } from "../../components/ui/index";
import Link from "next/link";
import { CompactMultiSelectList } from "../../components/CompactMultiSelectList";
import { useCallback, useEffect, useRef, useState } from "react";
import CommandMenuPanel from "./command-menu-panel";
import { DailyBroadcastPanel } from "./daily-broadcast-panel";
import { DailyReportCustomerList, type PausedCustomer } from "./daily-report-customer-list";
import { DailyReportResendPanel } from "./daily-report-resend-panel";
import PermissionsMatrixPanel from "./permissions-matrix-panel";
import StaffSendPanel from "./staff-send-panel";
import GroupWatchPanel from "./group-watch-panel";
import GroupBillPanel from "./group-bill-panel";
import { isAdminUser, readStoredAuthUser } from "../../lib/rbac";
import { holdSettingsError, summaryTimeWarning } from "../../lib/daily-report";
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

/** Staff chỉ thấy khu vực gửi tin (Admin có cùng khu vực đó ở tab 7); trang quản trị (và các lệnh gọi API admin) không được mount. */
export default function TelegramPage() {
  const [isAdmin, setIsAdmin] = useState<boolean | null>(null);
  useEffect(() => setIsAdmin(isAdminUser(readStoredAuthUser())), []);
  if (isAdmin === null) return null;
  return isAdmin ? <TelegramManagementPage /> : <StaffSendPanel />;
}

function TelegramManagementPage() {
  const { getPageCache, setPageCache, invalidatePageCache } = useUiPreferences();
  const [activeTab, setActiveTab] = usePersistentState<"connection" | "permissions" | "automation" | "commands" | "groups" | "bills" | "send">(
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
  // D-127: giờ gửi tin tổng kết cho Admin; "" = mặc định (gửi khi hết khách chờ hoặc chốt 17:00)
  const [adminSummaryTime, setAdminSummaryTime] = useState("");
  // D-131: tạm hoãn khi quá ít khách có số liệu hôm qua; "0" = tắt
  const [minUpdatedRatio, setMinUpdatedRatio] = useState("20");
  const [staffChatId, setStaffChatId] = useState("");
  // D-132: nhắc nhóm nhân viên cập nhật Sheet mỗi sáng
  const [reminderOn, setReminderOn] = useState(false);
  const [reminderTime, setReminderTime] = useState("08:50");
  const [pausedCustomers, setPausedCustomers] = useState<PausedCustomer[]>([]);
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
        admin_summary_time?: string;
        min_updated_ratio_pct?: number;
        notify_staff_chat_id?: string;
        staff_reminder_enabled?: boolean;
        staff_reminder_time?: string;
        paused_customers?: PausedCustomer[];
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
        setAdminSummaryTime(dailyCfg.admin_summary_time ?? "");
        setMinUpdatedRatio(String(dailyCfg.min_updated_ratio_pct ?? 20));
        setStaffChatId(dailyCfg.notify_staff_chat_id ?? "");
        setReminderOn(dailyCfg.staff_reminder_enabled ?? false);
        setReminderTime(dailyCfg.staff_reminder_time ?? "08:50");
        setPausedCustomers(dailyCfg.paused_customers ?? []);
        const eligible = (dailyCfg.eligible_customers || []).filter((c) => !c.missing_sheet_link);
        setEligibleCustomers(eligible);
        setSelectedTestCustomerId((prev) => eligible.some((c) => c.id === prev) ? prev : (eligible[0]?.id ?? 0));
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
          admin_summary_time?: string;
          min_updated_ratio_pct?: number;
          notify_staff_chat_id?: string;
          staff_reminder_enabled?: boolean;
          staff_reminder_time?: string;
          paused_customers?: PausedCustomer[];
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
        setAdminSummaryTime(dailyCfg.admin_summary_time ?? "");
        setMinUpdatedRatio(String(dailyCfg.min_updated_ratio_pct ?? 20));
        setStaffChatId(dailyCfg.notify_staff_chat_id ?? "");
        setReminderOn(dailyCfg.staff_reminder_enabled ?? false);
        setReminderTime(dailyCfg.staff_reminder_time ?? "08:50");
        setPausedCustomers(dailyCfg.paused_customers ?? []);
        const eligible = (dailyCfg.eligible_customers || []).filter((c) => !c.missing_sheet_link);
        setEligibleCustomers(eligible);
        setSelectedTestCustomerId((prev) =>
          eligible.some((c) => c.id === prev) ? prev : (eligible[0]?.id ?? 0)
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

  // Sau khi tạm ngưng/bật lại: chỉ làm mới 2 danh sách, giữ nguyên ô cấu hình đang sửa dở.
  const refreshDailyCustomers = async () => {
    invalidatePageCache("telegram:main");
    const cfg = await fetchJson<{ eligible_customers: typeof eligibleCustomers; paused_customers?: PausedCustomer[] }>("/telegram/daily-report/config");
    const eligible = cfg.eligible_customers.filter((c) => !c.missing_sheet_link);
    setEligibleCustomers(eligible);
    setPausedCustomers(cfg.paused_customers ?? []);
    setSelectedTestCustomerId((prev) => eligible.some((c) => c.id === prev) ? prev : (eligible[0]?.id ?? 0));
  };

  const handleSaveDailyConfig = async () => {
    const invalid = holdSettingsError(minUpdatedRatio, staffChatId, reminderOn, reminderTime);
    if (invalid) {
      setToast({ ok: false, text: invalid });
      return;
    }
    setSavingDaily(true);
    try {
      const res = await putJson<{ enabled: boolean; send_time: string; admin_summary_time?: string }>(
        "/telegram/daily-report/config",
        { enabled: dailyEnabled, send_time: dailyTime, admin_summary_time: adminSummaryTime,
          min_updated_ratio_pct: Number(minUpdatedRatio), notify_staff_chat_id: staffChatId.trim(),
          staff_reminder_enabled: reminderOn, staff_reminder_time: reminderTime },
      );
      invalidatePageCache("telegram:main");
      const summaryNote = res.admin_summary_time
        ? `tin tổng kết Admin lúc ${res.admin_summary_time}`
        : "tin tổng kết Admin: mặc định (khi hết khách chờ hoặc chốt 17:00)";
      setToast({
        ok: true,
        text: `Đã lưu lịch báo cáo hàng ngày: ${res.enabled ? "BẬT" : "TẮT"} lúc ${res.send_time} (giờ VN); ${summaryNote}.`,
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
      className="w-full space-y-6 text-[var(--text)]"
    >
      {/* Toast Notification */}
      {toast && (
        <div
          className={`fixed bottom-6 right-6 z-[9999] flex items-center gap-[10px] rounded-[8px] border px-5 py-3 text-[13px] font-semibold shadow-lg ${toast.ok ? "border-[var(--success)] bg-[var(--success-soft)] text-[var(--success)]" : "border-[var(--danger)] bg-[var(--danger-soft)] text-[var(--danger)]"}`}
        >
          <span>{toast.ok ? "" : ""}</span>
          <span>{toast.text}</span>
          <button className="bg-transparent border-0 text-inherit cursor-pointer ml-[8px]"
            onClick={() => setToast(null)}
          >
            
          </button>
        </div>
      )}

      {/* Header */}
      <div className="flex justify-between items-start mb-[24px]">
        <div>
          <div className="flex items-center gap-[10px]">
            <h1 className="m-[0] text-[24px] font-bold tracking-[-0.02em]">
               Trung tâm Điều khiển Telegram Bot &amp; Quy tắc Tự động hóa
            </h1>
            <span
              className={`rounded-full border px-[10px] py-[2px] text-xs font-bold ${status?.connection_ok ? "border-[var(--success)] bg-[var(--success-soft)] text-[var(--success)]" : "border-[var(--warning)] bg-[var(--warning-soft)] text-[var(--warning)]"}`}
            >
              {status?.connection_ok ? "Đang kết nối (Live)" : "Chế độ Mock (Kiểm thử)"}
            </span>
          </div>
          <p className="m-[6px_0_0] text-[var(--text-muted)] text-[13px]">
            Cấu hình Bot Telegram, bảo mật phân quyền Chat Whitelist và thiết lập các quy tắc cảnh báo, tự động tạm dừng campaign.
          </p>
          <div className="flex items-center gap-[8px] flex-wrap mt-[12px]">
            <button type="button" className={deliveryPaused ? "btn" : "btn danger"} disabled={updatingDelivery} onClick={() => void handleToggleDelivery()}>
              {updatingDelivery ? "Đang cập nhật…" : deliveryPaused ? "Bật lại gửi Telegram" : "Tạm ngưng gửi Telegram"}
            </button>
            <span role="status">{deliveryPaused === null ? "Chưa đọc được trạng thái gửi" : deliveryPaused ? "Đang tạm ngưng" : "Đang cho phép gửi"}</span>
            {deliveryPaused && <small>Lệnh nhắn trong lúc tạm ngưng sẽ được bỏ qua. Tin trong hàng đợi được giữ và gửi theo từng đợt khi bật lại.</small>}
          </div>
        </div>

        <div className="flex gap-[10px] flex-wrap">
          <button
            type="button"
            onClick={() => setPrivacyReveal((v) => !v)}
            className={`cursor-pointer rounded-[6px] border border-[var(--border)] px-[14px] py-2 text-[13px] font-semibold ${privacyReveal ? "bg-[var(--warning-soft)] text-[var(--warning)]" : "bg-[var(--surface-2)] text-[var(--text-2)]"}`}
          >
            {privacyReveal ? "🙈 Ẩn thông tin nhạy cảm" : "👁 Hiện thông tin nhạy cảm"}
          </button>

          <button
            onClick={handleTestConnection}
            disabled={testingConnection}
            className="flex cursor-pointer items-center gap-[6px] rounded-[6px] border border-[var(--accent)] bg-[var(--accent-soft)] px-4 py-2 text-[13px] font-semibold text-[var(--accent)]"
          >
            <span>{testingConnection ? "Đang thử…" : ""}</span>
            <span>Kiểm tra kết nối Bot</span>
          </button>

          <button className="bg-[var(--surface-2)] text-[var(--text)] border border-[var(--border)] py-[8px] px-[14px] rounded-[6px] text-[13px] cursor-pointer"
            onClick={() => void loadData(true)}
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
            { id: "groups", label: "5. Nhóm công ty" },
            { id: "bills", label: "6. Bill nhóm (AI)" },
            { id: "send", label: "7. Gửi tin & Nhắc nạp" },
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

      {activeTab === "groups" && <GroupWatchPanel />}
      {activeTab === "bills" && <GroupBillPanel />}
      {activeTab === "send" && <StaffSendPanel admin />}

      {/* TAB 1: KẾT NỐI & BẢO MẬT */}
      {activeTab === "connection" && (
        <>
          {/* KPI Cards Bar */}
          <div className="grid grid-cols-[repeat(auto-fit,_minmax(min(100%,_220px),_1fr))] gap-[14px] mb-[24px]">
        <div className="bg-[var(--surface)] border border-[var(--border)] rounded-[10px] p-[16px]">
          <div className="text-[12px] text-[var(--text-muted)]">Tên định danh Bot</div>
          <div className="text-[18px] font-bold text-[var(--text)] mt-[4px]">
            {status?.bot_info?.username ? `@${status.bot_info.username}` : "Chưa liên kết"}
          </div>
          <div className="text-[12px] text-[var(--accent)] mt-[2px]">{status?.bot_info?.first_name || "Bot Mock"}</div>
        </div>

        <div className="bg-[var(--surface)] border border-[var(--border)] rounded-[10px] p-[16px]">
          <div className="text-[12px] text-[var(--text-muted)]">Quy tắc tự động đang bật</div>
          <div className="text-[24px] font-bold text-[var(--accent)] mt-[4px] font-mono">
            {rules.filter((r) => r.is_enabled).length} / {rules.length}
          </div>
          <div className="text-[12px] text-[var(--text-muted)] mt-[2px]">Đang bảo vệ thời gian thực</div>
        </div>

        <div className="bg-[var(--surface)] border border-[var(--border)] rounded-[10px] p-[16px]">
          <div className="text-[12px] text-[var(--text-muted)]">Chat ID được phân quyền (Whitelist)</div>
          <div className="text-[24px] font-bold text-[var(--accent)] mt-[4px] font-mono">
            {status?.allowed_chat_ids_count ?? 0}
          </div>
          <div className="text-[12px] text-[var(--text-muted)] mt-[2px]">
            Admin Chat: {privacyReveal ? (status?.admin_chat_id || "Chưa gán") : "•••••• (Đang che)"}
          </div>
        </div>

        <div className="bg-[var(--surface)] border border-[var(--border)] rounded-[10px] p-[16px]">
          <div className="text-[12px] text-[var(--text-muted)]">Trạng thái Webhook</div>
          <div className="text-[15px] font-bold text-[var(--text)] mt-[6px]">
            {status?.webhook_info?.url ? "Đã bật Webhook" : "Chế độ Polling"}
          </div>
          <div className="text-[12px] text-[var(--text-muted)] mt-[2px] font-mono">
            Pending updates: {status?.webhook_info?.pending_update_count ?? 0}
          </div>
        </div>
      </div>

      {/* Form Cấu hình kết nối Bot (Tab 1) */}
      <div className="bg-[var(--surface)] border border-[var(--border)] rounded-[12px] p-[20px] mb-[24px]">
          <h2 className="text-[16px] font-bold m-[0_0_4px]"> Cấu hình &amp; Bảo mật Telegram Bot</h2>
          <p className="m-[0_0_16px] text-[var(--text-muted)] text-[12px]">
            Token được mã hóa Fernet server-side an toàn. Các trường nhạy cảm mặc định được che; bấm <b>👁 Hiện thông tin nhạy cảm</b> ở trên để xem/chỉnh trực tiếp.
          </p>

          <form className="flex flex-col gap-[14px]" onSubmit={handleSaveConfig} >
            <div>
              <label className="block text-[12px] font-semibold text-[var(--text-muted)] mb-[4px]">
                Telegram Bot Token
              </label>
              <input className="w-[100%] bg-[var(--surface-2)] border border-[var(--border)] rounded-[6px] py-[8px] px-[12px] text-[var(--text)] text-[13px] font-mono"
                type={privacyReveal ? "text" : "password"}
                placeholder={config?.has_token ? "•••••••••••••••• (Đã lưu token an toàn)" : "Nhập bot token từ @BotFather..."}
                value={botTokenInput}
                onChange={(e) => setBotTokenInput(e.target.value)}
              />
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div>
                <label className="block text-[12px] font-semibold text-[var(--text-muted)] mb-[4px]">
                  Admin Chat ID <span className="text-[var(--accent)]">(Toàn quyền hệ thống)</span>
                </label>
                <input className="w-[100%] bg-[var(--surface-2)] border border-[var(--border)] rounded-[6px] py-[8px] px-[12px] text-[var(--text)] text-[13px] font-mono"
                  type={privacyReveal ? "text" : "password"}
                  placeholder="Ví dụ: 123456789"
                  value={adminChatIdInput}
                  onChange={(e) => setAdminChatIdInput(e.target.value)}
                />
              </div>

              <div>
                <label className="block text-[12px] font-semibold text-[var(--text-muted)] mb-[4px]">
                  Chat ID Nhân viên (Chỉ xem khách hàng được chỉ định)
                </label>
                <input className="w-[100%] bg-[var(--surface-2)] border border-[var(--border)] rounded-[6px] py-[8px] px-[12px] text-[var(--text)] text-[13px] font-mono"
                  type={privacyReveal ? "text" : "password"}
                  placeholder="123456789, -100987654321"
                  value={allowedChatsInput}
                  onChange={(e) => setAllowedChatsInput(e.target.value)}
                />
              </div>
            </div>

            <div>
              <label className="block text-[12px] font-semibold text-[var(--text-muted)] mb-[4px]">
                Webhook URL (Tùy chọn)
              </label>
              {privacyReveal && config?.suggested_webhook_url && webhookUrlInput !== config.suggested_webhook_url && (
                <button className="bg-transparent border-0 p-[0px] mb-[6px] text-[var(--accent)] text-[12px] cursor-pointer text-left"
                  type="button"
                  onClick={() => setWebhookUrlInput(config.suggested_webhook_url || "")}
                >
                  Dùng URL của máy chủ này: {config.suggested_webhook_url}
                </button>
              )}
              <input className="w-[100%] bg-[var(--surface-2)] border border-[var(--border)] rounded-[6px] py-[8px] px-[12px] text-[var(--text)] text-[13px] font-mono"
                type={privacyReveal ? "text" : "password"}
                placeholder="https://your-domain.com/api/v1/telegram/webhook"
                value={webhookUrlInput}
                onChange={(e) => setWebhookUrlInput(e.target.value)}
              />
            </div>

            <div className="flex justify-end mt-[4px]">
              <button className="bg-[var(--accent)] text-[var(--on-solid)] border-0 rounded-[6px] py-[8px] px-[18px] text-[13px] font-semibold cursor-pointer"
                type="submit"
                disabled={savingConfig}
              >
                {savingConfig ? "Đang lưu…" : "Lưu cấu hình an toàn"}
              </button>
            </div>
          </form>

          {/* Quick Guide */}
          <div className="mt-[18px] bg-[var(--surface-2)] border border-[var(--border)] rounded-[8px] p-[12px]">
            <div className="text-[12px] font-bold text-[var(--warning)] mb-[6px]"> Hướng dẫn lấy Chat ID Telegram:</div>
            <ol className="m-[0px] pl-[18px] text-[12px] text-[var(--text-muted)] leading-[1.6]">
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

          <div className="bg-[var(--surface)] border border-[var(--border)] rounded-[12px] p-[20px] flex flex-col gap-[16px]">
            {/* Phân quyền Nhân viên ↔ Khách hàng (rút gọn, đồng bộ từ CRM Nhân viên) */}
            <div className="bg-[var(--surface-2)] border border-[var(--border)] rounded-[8px] p-[12px]">
              <div className="flex justify-between items-center flex-wrap gap-[8px] mb-[10px]">
                <div>
                  <strong className="text-[13px] text-[var(--text)]">Phân quyền Nhân viên ↔ Khách hàng (CRM)</strong>
                  <div className="text-[12px] text-[var(--text-muted)]">
                    Admin (<code>{privacyReveal ? (adminChatIdInput || "chưa đặt") : "••••••"}</code>): <b>Toàn quyền</b> · Nhân viên được đồng bộ tự động từ{" "}
                    <Link className="text-[var(--accent)] font-semibold" href="/staff">
                      CRM Nhân viên
                    </Link>{" "}
                    &amp;{" "}
                    <Link className="text-[var(--accent)] font-semibold" href="/teams">
                      Team
                    </Link>
                    .
                  </div>
                </div>
                <Link href="/staff" className="btn text-[12px] py-[4px] px-[10px]">
                  Mở CRM Nhân viên →
                </Link>
              </div>

              {crmStaff.length === 0 ? (
                <div className="text-[12px] text-[var(--text-muted)]">
                  Chưa có nhân viên nào trong CRM Nhân viên.
                </div>
              ) : (
                <div className="flex flex-col gap-[8px]">
                  {crmStaff.map((s) => {
                    const teamsList = s.full_team_names || [];
                    const scopeLabel =
                      teamsList.length > 0
                        ? `Phạm vi: Toàn bộ Team ${teamsList.join(", ")} (${s.customers_count} khách)`
                        : s.customers_count > 0
                        ? `Đang quản lý ${s.customers_count} khách`
                        : "Chưa gán khách (Bị khóa tra cứu)";
                    return (
                      <div className="bg-[var(--surface)] border border-[var(--border)] rounded-[6px] py-[8px] px-[10px] flex justify-between items-center flex-wrap gap-[8px] text-[12px]"
                        key={s.id}
                      >
                        <div className="flex items-center gap-[8px] flex-wrap">
                          <strong>{s.name}</strong>
                          {teamsList.length > 0 && (
                            <span className="pill good text-[12px]">
                              Team {teamsList.join(", ")}
                            </span>
                          )}
                          <code className="text-[12px] text-[var(--text-muted)]">
                            {s.telegram_chat_id ? (privacyReveal ? `Chat ID: ${s.telegram_chat_id}` : "Chat ID: ••••••") : "Chưa gắn Chat ID"}
                          </code>
                          <span
                            className={`pill ${s.customers_count > 0 ? "good" : "warn"} text-[12px]`}
                          >
                            {scopeLabel}
                          </span>
                        </div>
                        <Link className="text-[12px] font-semibold text-[var(--accent)] whitespace-nowrap"
                          href={`/staff/${s.id}`}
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
            <div className="bg-[var(--surface-2)] border border-[var(--border)] rounded-[8px] p-[12px]">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <strong className="text-[13px] text-[var(--text)]">
                    Khách hàng được chỉ định nhắn giao việc lên Dashboard
                  </strong>
                  <div className="text-[12px] text-[var(--text-muted)]">
                    Đang bật {customers.filter((c) => Boolean(c.allow_bot_inbox)).length} / {customers.length} khách (mặc định thu gọn để tránh lộ danh sách khách).
                  </div>
                </div>
                <button
                  type="button"
                  className="btn text-[12px] py-[5px] px-[12px]"

                  onClick={() => setInboxExpanded((v) => !v)}
                >
                  {inboxExpanded ? "Thu gọn danh sách ▲" : "Mở chỉnh sửa danh sách ▼"}
                </button>
              </div>
              {inboxExpanded && (() => {
                const enabledCount = customers.filter((c) => Boolean(c.allow_bot_inbox)).length;
                const filtered = customers.filter((c) => {
                  if (botInboxFilter === "linked" && !(c.telegram_chat_id && c.telegram_username)) return false;
                  if (botInboxFilter === "enabled" && !c.allow_bot_inbox) return false;
                  return true;
                });
                return (
                  <div className="mt-3 border-t border-slate-200 pt-3">
                    <div className="mb-2 flex flex-wrap items-center gap-2">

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
                            className={`btn ${botInboxFilter === tab.key ? "primary" : ""} py-[3px] px-[8px] text-[12px]`}

                            onClick={() => setBotInboxFilter(tab.key)}
                          >
                            {tab.label}
                          </button>
                        ))}
                      </div>
                    </div>

                    <div className="mb-2 flex flex-wrap items-center justify-between gap-2">

                      <button
                        type="button"
                        className="btn primary py-[4px] px-[12px] text-[12px]"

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

                    <CompactMultiSelectList label="Khách hàng được giao việc qua Bot"
                      options={filtered.map((customer) => ({ ...customer, description: customer.telegram_username ? `@${customer.telegram_username}` : "Chưa gắn Telegram" }))}
                      selectedIds={filtered.filter((customer) => customer.allow_bot_inbox).map((customer) => customer.id)}
                      onChange={(ids) => {
                        const selected = new Set(ids);
                        const visible = new Set(filtered.map((customer) => customer.id));
                        setCustomers((current) => current.map((customer) => visible.has(customer.id)
                          ? { ...customer, allow_bot_inbox: selected.has(customer.id) } : customer));
                      }} />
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
      <div className="bg-[var(--surface)] border border-[var(--border)] rounded-[12px] p-[20px] mb-[24px]">
        <div className="flex justify-between items-center flex-wrap gap-[12px] mb-[14px]">
          <div>
            <h2 className="text-[16px] font-bold m-[0_0_4px]">
              Tự động gửi báo cáo chi tiêu hàng ngày cho Khách hàng
            </h2>
            <p className="m-[0px] text-[var(--text-muted)] text-[12px]">
              Tự động đọc số liệu từ Google Sheet và gửi mỗi ngày 1 lần cho khách đã có đủ Telegram Chat ID &amp; @username.
            </p>
          </div>
          <div className="flex items-center gap-[10px] flex-wrap">
            <label className="inline-flex items-center gap-[6px] text-[13px] font-semibold cursor-pointer">
              <input
                type="checkbox"
                checked={dailyEnabled}
                onChange={(e) => setDailyEnabled(e.target.checked)}
              />
              <span>{dailyEnabled ? `Đang BẬT (gửi lúc ${dailyTime} hàng ngày)` : "Đang TẮT"}</span>
            </label>
            <input className="border border-[var(--border)] rounded-[6px] py-[6px] px-[10px] text-[13px] font-mono"
              type="time"
              step="60"
              aria-label="Giờ gửi báo cáo hàng ngày"
              value={dailyTime}
              onChange={(e) => setDailyTime(e.target.value)}
            />
            <button className="bg-[var(--accent)] text-[var(--on-solid)] border-0 rounded-[6px] py-[7px] px-[14px] text-[12px] font-semibold cursor-pointer"
              type="button"
              disabled={savingDaily}
              onClick={() => void handleSaveDailyConfig()}
            >
              {savingDaily ? "Đang lưu…" : "Lưu lịch gửi"}
            </button>
          </div>
        </div>

        <div className="daily-summary-time flex items-center gap-[10px] flex-wrap mb-[12px]">
          <label className="inline-flex items-center gap-[6px] text-[13px] font-semibold flex-wrap" htmlFor="admin-summary-time">
            <span>Giờ gửi tin tổng kết Admin</span>
            <input className="border border-[var(--border)] rounded-[6px] py-[6px] px-[10px] text-[13px] font-mono"
              id="admin-summary-time"
              type="time"
              step="60"
              aria-label="Giờ gửi tin tổng kết Admin"
              value={adminSummaryTime}
              onChange={(e) => setAdminSummaryTime(e.target.value)}
            />
          </label>
          {adminSummaryTime ? (
            <button className="border border-[var(--border)] bg-[var(--surface)] rounded-[6px] py-[6px] px-[10px] text-[12px] cursor-pointer"
              type="button"
              onClick={() => setAdminSummaryTime("")}
            >
              Dùng mặc định
            </button>
          ) : null}
          <span className="text-[12px] text-[var(--text-muted)] flex-1 min-w-[220px]">
            {adminSummaryTime
              ? `Gửi đúng 1 lần/ngày khi chạm ${adminSummaryTime} (giờ VN), dùng số liệu đã lưu, không đọc lại Sheet.`
              : "Để trống: gửi ngay khi hết khách chờ gửi bù, hoặc chốt lúc 17:00. Nhớ bấm Lưu lịch gửi."}
          </span>
          {summaryTimeWarning(adminSummaryTime, dailyTime) && (
            <p role="alert" className="m-0 basis-full rounded-[8px] border border-[var(--warning)] bg-[var(--warning-soft)] text-[var(--warning)] py-[8px] px-[10px] text-[12px] font-semibold">
              {summaryTimeWarning(adminSummaryTime, dailyTime)}
            </p>
          )}
        </div>

        <div className="grid grid-cols-1 gap-[12px] mb-[14px] sm:grid-cols-2">
          <label className="block text-[13px] font-semibold" htmlFor="min-updated-ratio">
            Ngưỡng tạm hoãn (%)
            <input className="block w-full mt-[4px]" id="min-updated-ratio" type="number" inputMode="numeric" min="0" max="100" step="1"
              aria-describedby="min-updated-ratio-note" value={minUpdatedRatio} onChange={(e) => setMinUpdatedRatio(e.target.value)} />
            <span id="min-updated-ratio-note" className="block mt-[4px] text-[12px] font-normal text-[var(--text-muted)]">
              Đến giờ gửi mà dưới mức này khách có số liệu hôm qua thì bot chưa gửi cho khách và báo Admin. 0 = tắt.
            </span>
          </label>
          <label className="block text-[13px] font-semibold" htmlFor="notify-staff-chat">
            Chat ID nhóm nhân viên nhắc cập nhật
            <input className="block w-full mt-[4px]" id="notify-staff-chat" type="text" autoComplete="off" placeholder="-1001234567890"
              aria-describedby="notify-staff-chat-note" value={staffChatId} onChange={(e) => setStaffChatId(e.target.value)} />
            <span id="notify-staff-chat-note" className="block mt-[4px] text-[12px] font-normal text-[var(--text-muted)]">
              Không bắt buộc. Nhóm này nhận cùng cảnh báo, không kèm nút gửi. Bot phải ở trong nhóm. Nhớ bấm Lưu lịch gửi.
            </span>
          </label>
        </div>

        <div className="mb-[14px]">
          <div className="flex items-center gap-[10px] flex-wrap">
            <label className="inline-flex items-center gap-[8px] min-h-[44px] sm:min-h-0 text-[13px] font-semibold cursor-pointer">
              <input type="checkbox" checked={reminderOn} aria-describedby="staff-reminder-note" onChange={(e) => setReminderOn(e.target.checked)} />
              <span>Nhắc nhóm nhân viên cập nhật Sheet lúc</span>
            </label>
            <input type="time" step="60" aria-label="Giờ nhắc nhóm nhân viên" value={reminderTime} disabled={!reminderOn}
              className="font-mono disabled:opacity-60" onChange={(e) => setReminderTime(e.target.value)} />
          </div>
          <p id="staff-reminder-note" className="m-0 mt-[4px] text-[12px] text-[var(--text-muted)]">
            Mỗi ngày 1 tin kèm nút &quot;✅ Đã cập nhật xong&quot;. Khi nhân viên bấm hoặc gửi /done_sheet, bot kiểm tra Sheet; đủ ngưỡng thì gửi báo cáo cho khách ngay.
          </p>
          {reminderOn && (!staffChatId.trim() || !dailyEnabled) && (
            <p role="alert" className="m-0 mt-[4px] text-[12px] font-semibold text-[var(--warning)]">
              {!staffChatId.trim() ? "Cần nhập Chat ID nhóm nhân viên ở trên." : "Báo cáo ngày đang tắt nên bot sẽ không gửi tin nhắc."}
            </p>
          )}
        </div>

        <DailyReportResendPanel key={pausedCustomers.map((c) => c.id).join()} />

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <DailyReportCustomerList eligible={eligibleCustomers} paused={pausedCustomers} onChanged={refreshDailyCustomers} />

          <div className="bg-[var(--surface-2)] border border-[var(--border)] rounded-[8px] p-[12px]">
            <div className="text-[12px] font-bold mb-[8px]">
              Xem trước &amp; Gửi test ngay
            </div>
            <div className="flex gap-[8px] flex-wrap mb-[10px]">
              <select className="flex-1 min-w-[160px] bg-[var(--surface)] border border-[var(--border)] rounded-[6px] py-[6px] px-[8px] text-[12px]"
                value={selectedTestCustomerId}
                onChange={(e) => setSelectedTestCustomerId(Number(e.target.value))}
              >
                <option value={0}>-- Chọn khách hàng --</option>
                {eligibleCustomers.map((c) => (
                  <option key={c.id} value={c.id}>
                    #{c.id} {c.name} (@{c.telegram_username})
                  </option>
                ))}
              </select>
              <button className="bg-[var(--surface)] border border-[var(--border)] rounded-[6px] py-[6px] px-[10px] text-[12px] font-semibold cursor-pointer"
                type="button"
                disabled={testingDaily || !selectedTestCustomerId}
                onClick={() => void handlePreviewDailyReport()}
              >
                Xem trước (Preview)
              </button>
              <button className="bg-[var(--success)] text-[var(--on-solid)] border-0 rounded-[6px] py-[6px] px-[12px] text-[12px] font-semibold cursor-pointer"
                type="button"
                disabled={testingDaily || !selectedTestCustomerId}
                onClick={() => void handleSendTestDailyReport()}
              >
                Gửi test cho 1 khách
              </button>
            </div>
            {dailyPreviewHtml && (
              <div className="bg-[var(--surface)] border border-[var(--border)] rounded-[6px] p-[10px] text-[12px] whitespace-pre-wrap leading-[1.5]"

                dangerouslySetInnerHTML={{ __html: dailyPreviewHtml }}
              />
            )}
          </div>
        </div>
      </div>


      <DailyBroadcastPanel />

          {/* PHẦN 1: BẢNG QUY TẮC TỰ ĐỘNG HÓA (Automation Rules Builder) */}
          <div className="min-w-0 bg-[var(--surface)] border border-[var(--border)] rounded-[12px] p-[20px]">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-[16px]">
            <div>
              <h2 className="text-[16px] font-bold m-[0px]"> Quy tắc Tự động hóa (Automation Rules)</h2>
              <div className="text-[12px] text-[var(--text-muted)] mt-[2px]">
                Tự động kiểm tra chi tiêu, tạm dừng chiến dịch và gửi thông báo khẩn cấp tới Telegram.
              </div>
            </div>

            <div className="flex gap-[8px]">
              <button
                onClick={handleRunEvaluation}
                disabled={evaluatingRules}
                className="cursor-pointer rounded-[6px] border border-[var(--success)] bg-[var(--success-soft)] px-3 py-[6px] text-xs font-semibold text-[var(--success)]"
              >
                {evaluatingRules ? "Đang quét…" : " Quét quy tắc ngay"}
              </button>

              <button className="bg-[var(--accent)] text-[var(--on-solid)] border-0 py-[6px] px-[12px] rounded-[6px] text-[12px] font-bold cursor-pointer"
                onClick={() => setShowAddRuleModal(true)}
              >
                + Thêm quy tắc
              </button>
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-[100%] border-collapse text-[13px] bg-transparent">
              <thead>
                <tr className="border-b border-[var(--border)] text-[var(--text-muted)] text-left">
                  <th className="py-[8px] px-[10px] font-semibold">Tên quy tắc</th>
                  <th className="py-[8px] px-[10px] font-semibold">Ngưỡng kích hoạt</th>
                  <th className="py-[8px] px-[10px] font-semibold">Hành động</th>
                  <th className="py-[8px] px-[10px] font-semibold">Lần chạy gần nhất</th>
                  <th className="py-[8px] px-[10px] font-semibold text-center">Trạng thái</th>
                  <th className="py-[8px] px-[10px] font-semibold text-right">Xoá</th>
                </tr>
              </thead>
              <tbody>
                {rules.map((rule) => {
                  const isAutoPause = rule.action_type === "AUTO_PAUSE";

                  return (
                    <tr
                      key={rule.id}
                      className="border-b border-[var(--border)] transition-colors"
                    >
                      <td className="py-[12px] px-[10px]">
                        <div className={`font-semibold ${rule.is_enabled ? "text-[var(--text)]" : "text-[var(--text-muted)]"}`}>
                          {rule.name}
                        </div>
                        <div className="text-[12px] text-[var(--text-muted)] mt-[2px]">
                          Mã: <code className="font-mono">{rule.rule_type}</code>
                        </div>
                      </td>

                      <td className="py-[12px] px-[10px] font-mono text-[13px] font-semibold text-[var(--warning)]">
                        {rule.threshold > 0 ? `${fmtVnd(rule.threshold)} ${rule.currency}` : "Định kỳ"}
                      </td>

                      <td className="py-[12px] px-[10px]">
                        <span
                          className={`inline-block rounded-[4px] border px-2 py-[2px] text-xs font-bold ${isAutoPause ? "border-[var(--danger)] bg-[var(--danger-soft)] text-[var(--danger)]" : "border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)]"}`}
                        >
                          {isAutoPause ? " Tự động dừng" : " Báo Telegram"}
                        </span>
                      </td>

                      <td className="py-[12px] px-[10px] text-[12px] text-[var(--text-muted)]">
                        {rule.last_triggered_at ? fmtTime(rule.last_triggered_at) : "Chưa kích hoạt"}
                        <div className="font-mono text-[var(--text-muted)] mt-[1px]">
                          Trigger: {rule.trigger_count} lần
                        </div>
                      </td>

                      <td className="py-[12px] px-[10px] text-center">
                        {/* Lucian-UXUI Stretchy Switch Toggle Inspired */}
                        <button
                          type="button"
                          role="switch"
                          aria-checked={rule.is_enabled}
                          onClick={() => void handleToggleRule(rule.id, rule.is_enabled)}
                          className={`relative inline-block h-6 w-11 cursor-pointer rounded-full border border-[var(--border-strong)] p-[2px] transition-colors ${rule.is_enabled ? "bg-[var(--accent)]" : "bg-[var(--neutral)]"}`}
                        >
                          <span
                            className={`absolute top-[2px] block h-[18px] w-[18px] rounded-full bg-[var(--on-solid)] shadow transition-[left] duration-200 ${rule.is_enabled ? "left-[22px]" : "left-[2px]"}`}
                          />
                        </button>
                      </td>

                      <td className="py-[12px] px-[10px] text-right">
                        <button
                          onClick={() => void handleDeleteRule(rule.id, rule.name)}
                          className="cursor-pointer border-0 bg-transparent text-sm text-[var(--danger)]"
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
          <div className="bg-[var(--surface)] border border-[var(--border)] rounded-[12px] p-[16px] flex items-center gap-[10px] flex-wrap">
            <button type="button" className="btn" onClick={() => void handleUpdateCommands()} disabled={updatingCommands || !config?.has_token}>
              {updatingCommands ? "Đang cập nhật…" : "Cập nhật menu lệnh Telegram"}
            </button>
            <small>Khách hàng: /start, /myid, /balance, /accounts · Nhân viên/Admin: /menu, /myid (dùng bảng nút bấm).</small>
          </div>
          <CommandMenuPanel />

      {/* Grid: Console Runner & Live Activity Logs */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        {/* Console Trực tiếp */}
        <div className="min-w-0 bg-[var(--surface)] border border-[var(--border)] rounded-[12px] p-[20px]">
          <h2 className="text-[16px] font-bold m-[0_0_4px]"> Bảng điều khiển thử nghiệm (Web Console)</h2>
          <p className="m-[0_0_14px] text-[var(--text-muted)] text-[12px]">
            Mô phỏng gửi lệnh bot như trên Telegram để kiểm tra phản hồi tức thì.
          </p>

          <div className="flex gap-[8px] mb-[12px]">
            <input className="flex-1 bg-[var(--surface)] border border-[var(--border)] rounded-[6px] py-[8px] px-[12px] text-[var(--accent)] text-[13px] font-mono"
              type="text"
              value={consoleCmd}
              onChange={(e) => setConsoleCmd(e.target.value)}
              placeholder="Nhập lệnh: /tk, /baocao today, /status, /batcamp cmp_1001..."
            />
            <button className="bg-[var(--accent)] text-[var(--on-solid)] border-0 rounded-[6px] py-[8px] px-[16px] text-[13px] font-bold cursor-pointer"
              onClick={handleRunConsoleCommand}
              disabled={runningCmd}
            >
              {runningCmd ? "Đang chạy…" : "Gửi lệnh"}
            </button>
          </div>

          <div className="flex gap-[6px] flex-wrap mb-[14px]">
            {["/tk", "/baocao today", "/status", "/help"].map((cmd) => (
              <button
                key={cmd}
                onClick={() => setConsoleCmd(cmd)}
                className="cursor-pointer rounded-[4px] border border-[var(--border)] bg-[var(--surface-2)] px-2 py-[3px] font-mono text-xs text-[var(--accent)]"
              >
                {cmd}
              </button>
            ))}
          </div>

          <div className="bg-[var(--surface)] border border-[var(--border)] rounded-[8px] p-[14px] min-h-[180px] max-h-[280px] overflow-y-auto font-mono text-[12px] leading-[1.6] text-[var(--text)] whitespace-pre-wrap"
          >
            {consoleOutput ? (
              <div dangerouslySetInnerHTML={{ __html: consoleOutput }} />
            ) : (
              <span className="text-[var(--text-muted)]">
                Nhấn [Gửi lệnh] để kiểm tra kết quả phản hồi của Bot Agent tại đây…
              </span>
            )}
          </div>
        </div>

        {/* Nhật ký tương tác (Activity Logs) */}
        <div className="min-w-0 bg-[var(--surface)] border border-[var(--border)] rounded-[12px] p-[20px]">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-[12px]">
            <h2 className="text-[16px] font-bold m-[0px]"> Nhật ký hoạt động Bot gần đây</h2>
            <span className="text-[12px] text-[var(--text-muted)]">{logs.length} sự kiện · Tự cập nhật mỗi 3 giây</span>
          </div>
          {logsError && <p className="text-[12px]" role="status">Chưa tải được nhật ký mới. Hệ thống sẽ tự thử lại.</p>}

          <div className="w-full overflow-x-auto max-h-[310px] overflow-y-auto">
            <table className="w-[100%] border-collapse text-[12px] bg-transparent">
              <thead>
                <tr className="border-b border-[var(--border)] text-[var(--text-muted)] text-left">
                  <th className="py-[6px] px-[8px]">Thời gian</th>
                  <th className="py-[6px] px-[8px]">Người gửi</th>
                  <th className="py-[6px] px-[8px]">Lệnh</th>
                  <th className="py-[6px] px-[8px]">Kết quả</th>
                </tr>
              </thead>
              <tbody>
                {logs.map((log) => {
                  const isOk = log.status === "SUCCESS";
                  const isReject = log.status === "REJECTED";
                  const isProcessing = log.status === "PROCESSING";
                  const isPaused = log.status === "PAUSED";

                  return (
                    <tr className="border-b border-[var(--border)]" key={log.id} >
                      <td className="py-[8px] px-[8px] text-[var(--text-muted)] text-[12px] font-mono">
                        {log.created_at ? fmtTime(log.created_at) : "—"}
                      </td>
                      <td className="py-[8px] px-[8px]">
                        <b>{log.username}</b>
                        <div className="text-[12px] text-[var(--text-muted)] font-mono">
                          ID: {log.chat_id}
                        </div>
                      </td>
                      <td className="py-[8px] px-[8px] font-mono text-[var(--accent)]">{log.command}</td>
                      <td className="py-[8px] px-[8px]">
                        <span
                          className={`rounded-[4px] px-[6px] py-[2px] text-xs font-bold ${isOk ? "bg-[var(--success-soft)] text-[var(--success)]" : isReject || isProcessing || isPaused ? "bg-[var(--warning-soft)] text-[var(--warning)]" : "bg-[var(--danger-soft)] text-[var(--danger)]"}`}
                        >
                          {isOk ? "Thành công" : isReject ? "Từ chối" : isProcessing ? "Đang gửi" : isPaused ? "Tạm ngưng" : "Lỗi"}
                        </span>
                      </td>
                    </tr>
                  );
                })}
                {logs.length === 0 && (
                  <tr>
                    <td className="py-[20px] px-[8px] text-center text-[var(--text-muted)]" colSpan={4} >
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
        <Modal title="Thêm Quy tắc Tự động hóa mới" size="md" onClose={() => setShowAddRuleModal(false)}>
          <div className="p-4">
            <form className="flex flex-col gap-[14px]" onSubmit={handleCreateRule} >
              <div>
                <label className="block text-[12px] font-semibold text-[var(--text-muted)] mb-[4px]">
                  Tên quy tắc *
                </label>
                <input className="w-[100%] bg-[var(--surface-2)] border border-[var(--border)] rounded-[6px] py-[8px] px-[12px] text-[var(--text)] text-[13px]"
                  type="text"
                  required
                  placeholder="Ví dụ: Tự động dừng camp khi chi tiêu vượt 8 triệu..."
                  value={ruleName}
                  onChange={(e) => setRuleName(e.target.value)}
                />
              </div>

              <div>
                <label className="block text-[12px] font-semibold text-[var(--text-muted)] mb-[4px]">
                  Loại quy tắc
                </label>
                <select className="w-[100%] bg-[var(--surface-2)] border border-[var(--border)] rounded-[6px] py-[8px] px-[12px] text-[var(--text)] text-[13px]"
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
                >
                  <option value="AUTO_PAUSE_SPEND_LIMIT">Tự động tạm dừng chiến dịch khi chi tiêu vượt hạn mức</option>
                  <option value="ALERT_LOW_VCC_BALANCE">Cảnh báo số dư thẻ ảo VCC PingPong thấp</option>
                  <option value="ALERT_HIGH_DRIFT_SPEND">Cảnh báo tiền trôi bất thường vượt mức</option>
                  <option value="DAILY_REPORT_SCHEDULE">Báo cáo tóm tắt hiệu suất hàng ngày</option>
                </select>
              </div>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label className="block text-[12px] font-semibold text-[var(--text-muted)] mb-[4px]">
                    Ngưỡng kích hoạt
                  </label>
                  <input className="w-[100%] bg-[var(--surface-2)] border border-[var(--border)] rounded-[6px] py-[8px] px-[12px] text-[var(--text)] text-[13px] font-mono"
                    type="text"
                    required
                    value={ruleThreshold}
                    onChange={(e) => setRuleThreshold(e.target.value)}
                  />
                </div>

                <div>
                  <label className="block text-[12px] font-semibold text-[var(--text-muted)] mb-[4px]">
                    Đơn vị tiền tệ
                  </label>
                  <select className="w-[100%] bg-[var(--surface-2)] border border-[var(--border)] rounded-[6px] py-[8px] px-[12px] text-[var(--text)] text-[13px]"
                    value={ruleCurrency}
                    onChange={(e) => setRuleCurrency(e.target.value)}
                  >
                    <option value="VND">VND (Việt Nam Đồng)</option>
                    <option value="USD">USD (Đô la Mỹ)</option>
                  </select>
                </div>
              </div>

              <div>
                <label className="block text-[12px] font-semibold text-[var(--text-muted)] mb-[4px]">
                  Hành động thực thi
                </label>
                <select className="w-[100%] bg-[var(--surface-2)] border border-[var(--border)] rounded-[6px] py-[8px] px-[12px] text-[var(--text)] text-[13px]"
                  value={ruleAction}
                  onChange={(e) => setRuleAction(e.target.value)}
                >
                  <option value="AUTO_PAUSE">Tự động chuyển chiến dịch sang PAUSED và báo Telegram</option>
                  <option value="TELEGRAM_ALERT">Chỉ gửi tin nhắn cảnh báo tới Telegram Admin</option>
                  <option value="DAILY_DIGEST">Gửi báo cáo tóm tắt định kỳ</option>
                </select>
              </div>

              <div className="flex justify-end gap-[10px] mt-[8px]">
                <button className="bg-[var(--surface-2)] text-[var(--text-muted)] border border-[var(--border)] rounded-[6px] py-[8px] px-[16px] text-[13px] cursor-pointer"
                  type="button"
                  onClick={() => setShowAddRuleModal(false)}
                >
                  Hủy
                </button>
                <button className="bg-[var(--accent)] text-[var(--on-solid)] border-0 rounded-[6px] py-[8px] px-[18px] text-[13px] font-bold cursor-pointer"
                  type="submit"
                  disabled={creatingRule}
                >
                  {creatingRule ? "Đang tạo…" : "Tạo quy tắc ngay"}
                </button>
              </div>
            </form>
          </div>
        </Modal>
      )}
    </div>
  );
}
