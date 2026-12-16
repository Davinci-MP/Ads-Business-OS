"use client";

import Link from "next/link";
import { useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Modal } from "../../components/admin-ui";
import { BridgeTokenModal } from "../../components/BridgeTokenModal";
import { WorkspaceShell } from "../../components/workspace/WorkspaceShell";
import { AssetTable } from "../../components/workspace/AssetTable";
import { ActionDrawer, adsDrawerActions, type WorkspaceAction } from "../../components/workspace/ActionDrawer";
import { SettingsModal, type SecurityTokensState } from "../../components/workspace/SettingsModal";
import { WorkspaceHome } from "../../components/workspace/WorkspaceHome";
import { MetaReviewWorkspace } from "../../components/workspace/MetaReviewWorkspace";
import { defaultWorkspaceSettings, type CurrencyFilter, type WorkspaceIdentity, type WorkspaceSettings, type WorkspaceView } from "../../components/workspace/types";
import { MonoIcon } from "../../components/mono-icon";
import { csvCell } from "../../lib/admin-utils.mjs";
import { getSessionToken, getSessionUser } from "../../lib/session.mjs";
import { SmitBridgeDownload } from "../../components/SmitBridgeDownload";
import { API_BASE, apiFetch, getAdsCheckData, getAdsCheckPixels, getVias, postJson, scanVia, type AdsCheckResponse, type PixelItem, type ScanResult,
  type SyncedBM, type SyncedPageItem, type ViaProfile } from "../../lib/api";
import { AccountFeeAction, ImportViaAction } from "./AdsCheckActions";
import { SharedAccountAction } from "./SharedAccountAction";
import { OfficialAccountAction } from "./OfficialAccountAction";
import { MetaBillingLink } from "../../components/MetaBillingLink";
import {
  STATUS_GROUP_OPTIONS, applyCombinedFilters, countByStatus, missingAccountIds, parseAccountIdList, type StatusGroup,
} from "../../lib/account-filters";
import { accountColumns, accountRow, accountStatus, bmColumns, bmRow, filterAdAccounts, fmtDate, pageColumns, pageRow, pixelColumns,
  pixelRow, roleNames, scanLabel, viaColumns, viaRow, type Account, type CheckSummary, type ScanRow } from "./assets";

const titles: Record<WorkspaceView, string> = {
  home: "Tổng quan tài sản", vias: "Hồ sơ VIA", accounts: "Tài khoản quảng cáo", pixels: "Pixel", campaigns: "Quản lý Camp",
  bm: "Business Manager", pages: "Danh sách Fanpage", "page-content": "Bài viết Fanpage",
  groups: "Danh sách nhóm", "group-content": "Bài viết nhóm",
};

const apiTabs = { home: "accounts", accounts: "accounts", bm: "group", pages: "page" } as const;
const dataTimeOptions = { timeZone: "Asia/Ho_Chi_Minh", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false } as const;
const dataDateOptions = { timeZone: "Asia/Ho_Chi_Minh", day: "2-digit", month: "2-digit", year: "numeric" } as const;
const errorText = (exception: unknown, fallback: string) => exception instanceof Error ? exception.message : fallback;

function userStorageKey() {
  try {
    const user = getSessionUser();
    return user?.id != null ? `adsos.workspace.staff.${user.id}` : null;
  } catch { return null; }
}

function savedObject(key: string | null): Record<string, unknown> {
  try {
    const value: unknown = key ? JSON.parse(localStorage.getItem(key) || "{}") : null;
    return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
  }
  catch { return {}; }
}

function signedInStaff(): WorkspaceIdentity {
  const user: Record<string, unknown> = getSessionUser() || {};
  const { full_name, username, email, role } = user;
  const name = [full_name, username, email].find((value): value is string => typeof value === "string" && !!value.trim());
  return { name: name || "Nhân sự", detail: typeof role === "string" && role ? `Đã đăng nhập · ${role}` : "Đã đăng nhập" };
}

function initialSettings(key: string | null): WorkspaceSettings {
  const saved = savedObject(key && `${key}.settings`);
  const booleanSetting = (name: Exclude<keyof WorkspaceSettings, "refreshSeconds" | "pageSize">) =>
    typeof saved[name] === "boolean" ? saved[name] : defaultWorkspaceSettings[name];
  return {
    compactRows: booleanSetting("compactRows"), verticalBorders: booleanSetting("verticalBorders"), hideCurrency: booleanSetting("hideCurrency"),
    hideBilling: booleanSetting("hideBilling"), expandedLog: booleanSetting("expandedLog"), notifications: booleanSetting("notifications"),
    showSource: booleanSetting("showSource"), refreshSeconds: typeof saved.refreshSeconds === "number" && [0, 30, 60, 120].includes(saved.refreshSeconds) ? saved.refreshSeconds : 0,
    pageSize: typeof saved.pageSize === "number" && [25, 50, 100].includes(saved.pageSize) ? saved.pageSize : 50,
  };
}

function initialNotes(key: string | null) {
  return Object.fromEntries(Object.entries(savedObject(key && `${key}.notes`))
    .filter((entry): entry is [string, string] => typeof entry[1] === "string"));
}

function incomingVia() {
  if (typeof window === "undefined") return "";
  const id = new URLSearchParams(window.location.search).get("via_id") ?? "";
  return /^\d+$/.test(id) ? id : "";
}

type AssetResponse = { key: string; data?: AdsCheckResponse; pixels?: PixelItem[]; error?: string };

const officialReviewMode = process.env.NEXT_PUBLIC_META_REVIEW_MODE === "true";

export default function AdsCheckPage() {
  const [review, setReview] = useState(() => officialReviewMode ||
    (typeof window !== "undefined" && new URLSearchParams(window.location.search).get("review") === "1"));
  const [staff] = useState(signedInStaff);
  const [oauthResult] = useState(() => {
    if (typeof window === "undefined") return undefined;
    const query = new URLSearchParams(window.location.search);
    if (query.get("review") !== "1") return undefined;
    return query.get("success") === "true" ? "Đã kết nối Meta OAuth cho App Review." :
      query.get("success") === "false" ? "Meta OAuth chưa kết nối. Hãy kiểm tra hồ sơ và quyền trong Meta App Dashboard." : undefined;
  });
  if (review) return <MetaReviewWorkspace staff={staff} initialVia={incomingVia()} oauthResult={oauthResult}
    onExit={officialReviewMode ? undefined : () => {
      const url = new URL(window.location.href);
      ["review", "success", "oauth_error"].forEach((key) => url.searchParams.delete(key));
      window.history.replaceState(window.history.state, "", url);
      setReview(false);
    }} />;
  return <StandardWorkspace onReview={staff.detail.endsWith("· OWNER") ? () => setReview(true) : undefined} />;
}

type CustomerQuickFilter = "ALL" | "ASSIGNED" | "UNASSIGNED";
type CardQuickFilter = "ALL" | "HAS_CARD" | "NO_CARD";
type MetricQuickFilter = "ALL" | "HAS_SPEND" | "HAS_BALANCE" | "NOLIMIT";

const FILTER_STORAGE_KEY = "adsos.adscheck.filters.v1";
const EXT_KEY_STORAGE = "adsos.ext.access_key";

type ExtKeyInfo = {
  valid: boolean;
  role: string;
  owner_name: string;
  customer_id: number | null;
  staff_id: number | null;
};

type AdsosBridgeHandle = {
  version?: string;
  getSession: (forceRefresh?: boolean) => Promise<{
    ok: boolean;
    uid: string;
    profile_name: string;
    cookie: string;
    eaab_token?: string;
    eaag_token?: string;
    eaai_token?: string;
    eaah_token?: string;
    access_token?: string;
    fb_dtsg?: string;
  }>;
  getSecurityTokens?: (forceRefresh?: boolean) => Promise<{
    ok: boolean;
    uid: string;
    profile_name: string;
    cookie: string;
    eaab_token?: string;
    eaag_token?: string;
    eaai_token?: string;
    eaah_token?: string;
    access_token?: string;
    error?: string;
  }>;
  scanAccounts: (manualToken?: string) => Promise<{
    ok: boolean;
    session?: any;
    items: Account[];
    businesses?: any[];
    pages?: any[];
    error?: string;
  }>;
  updateSpendCap: (actId: string, spendCap: number, currency?: string, manualToken?: string) => Promise<{ ok: boolean; error?: string }>;
};

function getBridgeHandle(): AdsosBridgeHandle | null {
  if (typeof window === "undefined") return null;
  return ((window as unknown as { AdsosExtensionBridge?: AdsosBridgeHandle }).AdsosExtensionBridge) || null;
}

function compareSemver(a: string, b: string): number {
  const pa = a.split(".").map((x) => parseInt(x, 10) || 0);
  const pb = b.split(".").map((x) => parseInt(x, 10) || 0);
  for (let i = 0; i < Math.max(pa.length, pb.length); i += 1) {
    const va = pa[i] || 0;
    const vb = pb[i] || 0;
    if (va < vb) return -1;
    if (va > vb) return 1;
  }
  return 0;
}

function loadSavedFilters() {
  try {
    const raw = window.localStorage.getItem(FILTER_STORAGE_KEY);
    if (!raw) return null;
    return JSON.parse(raw) as Partial<{
      viaId: string;
      status: string;
      accountType: string;
      currency: CurrencyFilter;
      search: string;
      customerFilter: CustomerQuickFilter;
      cardFilter: CardQuickFilter;
      metricFilter: MetricQuickFilter;
    }>;
  } catch {
    return null;
  }
}

function StandardWorkspace({ onReview }: { onReview?: () => void }) {
  const [view, setView] = useState<WorkspaceView>("accounts");
  const [storageKey] = useState(userStorageKey);
  const [staff] = useState(signedInStaff);
  const [settings, setSettings] = useState(() => initialSettings(storageKey));
  const [notes, setNotes] = useState(() => initialNotes(storageKey));
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [bridgeTokenOpen, setBridgeTokenOpen] = useState(false);
  const [list, setList] = useState<AssetResponse | null>(null);
  const [viaList, setViaList] = useState<{ items: ViaProfile[]; error?: string } | null>(null);
  const [viaId, setViaId] = useState(() => incomingVia() || loadSavedFilters()?.viaId || "");
  const [status, setStatus] = useState(() => loadSavedFilters()?.status || "");
  const [accountType, setAccountType] = useState(() => loadSavedFilters()?.accountType || "");
  const [currency, setCurrency] = useState<CurrencyFilter>(() => loadSavedFilters()?.currency || "Mix");
  const [customerFilter, setCustomerFilter] = useState<CustomerQuickFilter>(
    () => loadSavedFilters()?.customerFilter || "ALL"
  );
  const [cardFilter, setCardFilter] = useState<CardQuickFilter>(
    () => loadSavedFilters()?.cardFilter || "ALL"
  );
  const [metricFilter, setMetricFilter] = useState<MetricQuickFilter>(
    () => loadSavedFilters()?.metricFilter || "ALL"
  );
  // 3 bộ lọc kết hợp (AND): ID BM, List ID tài khoản (kèm Loại trừ / Tự động tích chọn), gộp nhiều trạng thái.
  const [bmFilter, setBmFilter] = useState("");
  const [idListText, setIdListText] = useState("");
  const [idListApplied, setIdListApplied] = useState<string[]>([]);
  const [idExclude, setIdExclude] = useState(false);
  const [idAutoSelect, setIdAutoSelect] = useState(false);
  const [multiStatuses, setMultiStatuses] = useState<StatusGroup[]>([]);
  const [search, setSearch] = useState(() => loadSavedFilters()?.search || "");
  const [debounced, setDebounced] = useState(() => (loadSavedFilters()?.search || "").trim());
  const [page, setPage] = useState(1);
  const [revision, setRevision] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [notice, setNotice] = useState<{ message: string; success: boolean } | null>(null);
  const [scanTarget, setScanTarget] = useState("current");
  const [scanRows, setScanRows] = useState<ScanRow[]>([]);
  const [scanning, setScanning] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [spendCapTarget, setSpendCapTarget] = useState<Account | null>(null);
  const [spendCapInput, setSpendCapInput] = useState("");
  const [savingSpendCap, setSavingSpendCap] = useState(false);

  // Chế độ Extension (?ext=1) + Thin Bridge (window.AdsosExtensionBridge)
  const [extMode] = useState(() =>
    typeof window !== "undefined" &&
    (new URLSearchParams(window.location.search).get("ext") === "1" ||
      window.location.hostname === "app.vextech.vn")
  );
  const [popupMode] = useState(() =>
    typeof window !== "undefined" && new URLSearchParams(window.location.search).get("popup") === "1"
  );
  const isExt = extMode || popupMode;
  const [focusActId] = useState(() => {
    if (typeof window === "undefined") return "";
    const qs = new URLSearchParams(window.location.search);
    return (qs.get("act") || qs.get("id") || "").replace(/^act_/, "").trim();
  });
  const [syncProgress, setSyncProgress] = useState<string | null>(null);
  const [hasAdminToken] = useState(() =>
    typeof window !== "undefined" && Boolean(getSessionToken())
  );
  const [extKey, setExtKey] = useState(() => {
    if (typeof window === "undefined") return "";
    return window.localStorage.getItem(EXT_KEY_STORAGE) || "";
  });
  const [extKeyInput, setExtKeyInput] = useState("");
  const [extKeyInfo, setExtKeyInfo] = useState<ExtKeyInfo | null>(null);
  const [verifyingKey, setVerifyingKey] = useState(false);
  const [keyError, setKeyError] = useState<string | null>(null);
  const [hasBridge, setHasBridge] = useState(() => Boolean(getBridgeHandle()));
  const [engineMode, setEngineMode] = useState<"api" | "token">(() => {
    if (typeof window !== "undefined") {
      const qs = new URLSearchParams(window.location.search);
      if (qs.get("ext") === "1" || qs.get("popup") === "1") return "token";
      const saved = window.localStorage.getItem("adsos.adscheck.engine_mode");
      if (saved === "api" || saved === "token") return saved;
    }
    return getBridgeHandle() ? "token" : "api";
  });
  const [suggestTokenFallback, setSuggestTokenFallback] = useState(false);
  const [extScannedAccounts, setExtScannedAccounts] = useState<Account[] | null>(null);
  const [extScannedBms, setExtScannedBms] = useState<any[] | null>(null);
  const [extScannedPages, setExtScannedPages] = useState<any[] | null>(null);
  const [extSession, setExtSession] = useState<any | null>(null);
  const [syncingCrm, setSyncingCrm] = useState(false);
  const [securityTokens, setSecurityTokens] = useState<SecurityTokensState>({
    eaag: "",
    eaab: "",
    eaai: "",
    eaah: "",
    cookie: "",
  });
  const [reloadingSecurity, setReloadingSecurity] = useState(false);
  const [bridgeUpdateVersion, setBridgeUpdateVersion] = useState<string | null>(null);
  const autoScannedRef = useRef(false);
  const manualFbToken = (
    securityTokens.eaag ||
    securityTokens.eaab ||
    securityTokens.eaai ||
    securityTokens.eaah ||
    ""
  ).trim();

  function switchEngineMode(next: "api" | "token") {
    setEngineMode(next);
    setSuggestTokenFallback(false);
    try {
      window.localStorage.setItem("adsos.adscheck.engine_mode", next);
    } catch { /* ignore */ }
  }

  const openSpendCapModal = (acc: Account) => {
    setSpendCapTarget(acc);
    setSpendCapInput(acc.spend_cap && acc.spend_cap > 0 ? String(acc.spend_cap) : "");
  };

  const hasAccountFilters = view === "accounts";
  const adsArea = view === "accounts" || view === "pixels" || view === "campaigns";
  const viaItems = viaList?.items || [];
  const authorizedVias = viaItems.filter((via) => via.token_status === "ACTIVE");
  const apiTab = view in apiTabs ? apiTabs[view as keyof typeof apiTabs] : null;
  const hasList = Boolean(apiTab || view === "pixels" || view === "vias");
  const unavailable = !hasList;
  const requestKey = JSON.stringify([view, viaId, debounced, status, accountType, currency, page, settings.pageSize]);
  const current = list?.key === requestKey ? list : null;
  const busy = view === "vias" ? viaList === null : hasList && current === null;

  useEffect(() => {
    const syncBridge = () => {
      const present = Boolean(getBridgeHandle());
      setHasBridge(present);
      if (present) {
        const saved = window.localStorage.getItem("adsos.adscheck.engine_mode");
        if (!saved) setEngineMode("token");
      }
    };
    syncBridge();
    window.addEventListener("adsos-bridge-ready", syncBridge);
    return () => window.removeEventListener("adsos-bridge-ready", syncBridge);
  }, []);

  useEffect(() => {
    if (!hasBridge) {
      setBridgeUpdateVersion(null);
      return;
    }
    let alive = true;
    const localVer = getBridgeHandle()?.version || "0.0.0";
    fetch(`${API_BASE}/api/v1/ext/version`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data: { latest_bridge_version?: string } | null) => {
        if (!alive || !data?.latest_bridge_version) return;
        if (compareSemver(localVer, data.latest_bridge_version) < 0) {
          setBridgeUpdateVersion(data.latest_bridge_version);
        } else {
          setBridgeUpdateVersion(null);
        }
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [hasBridge]);

  useEffect(() => {
    if (!(extMode || popupMode) || !hasBridge || autoScannedRef.current) return;
    if (!extKey && !hasAdminToken) return;
    const bridge = getBridgeHandle();
    if (!bridge) return;

    autoScannedRef.current = true;
    setEngineMode("token");
    setScanning(true);
    setNotice(null);

    const secFn = bridge.getSecurityTokens || bridge.getSession;
    Promise.all([
      secFn(false).catch(() => null),
      bridge.scanAccounts().catch((err) => ({ ok: false, error: err instanceof Error ? err.message : "Lỗi tự động quét." })),
    ])
      .then(([secRes, scanRes]) => {
        if (secRes) {
          setExtSession(secRes);
          setSecurityTokens({
            eaag: secRes.eaag_token || "",
            eaab: secRes.eaab_token || "",
            eaai: secRes.eaai_token || "",
            eaah: secRes.eaah_token || "",
            cookie: secRes.cookie || "",
          });
        }
        if (scanRes && scanRes.ok && "items" in scanRes) {
          const listItems = Array.isArray(scanRes.items) ? scanRes.items : [];
          const bmItems = Array.isArray(scanRes.businesses) ? scanRes.businesses : [];
          const pageItems = Array.isArray(scanRes.pages) ? scanRes.pages : [];
          if (scanRes.session) setExtSession(scanRes.session);
          setExtScannedAccounts(listItems);
          setExtScannedBms(bmItems);
          setExtScannedPages(pageItems);
          setNotice({
            message: `Đã tự động quét ${listItems.length} TKQC · ${bmItems.length} BM · ${pageItems.length} Page từ Chrome hiện tại.`,
            success: true,
          });
        } else if (scanRes && "error" in scanRes && scanRes.error) {
          setNotice({ message: String(scanRes.error), success: false });
        }
      })
      .finally(() => {
        setScanning(false);
      });
  }, [extMode, popupMode, hasBridge, extKey, hasAdminToken]);

  useEffect(() => {
    if (!extKey) {
      setExtKeyInfo(null);
      return;
    }
    let alive = true;
    fetch(`${API_BASE}/api/v1/ext/verify-key`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Extension-Key": extKey },
      body: JSON.stringify({ key: extKey }),
    })
      .then(async (res) => {
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || "Key Extension không hợp lệ hoặc đã bị thu hồi.");
        return data as ExtKeyInfo;
      })
      .then((info) => {
        if (alive) {
          setExtKeyInfo(info);
          setKeyError(null);
        }
      })
      .catch((err) => {
        if (alive) {
          setExtKeyInfo(null);
          setKeyError(err instanceof Error ? err.message : "Key Extension không hợp lệ.");
          if (isExt && !hasAdminToken) {
            window.localStorage.removeItem(EXT_KEY_STORAGE);
            setExtKey("");
          }
        }
      });
    return () => {
      alive = false;
    };
  }, [extKey, isExt, hasAdminToken]);

  useEffect(() => {
    if (extMode || popupMode) {
      setViaList({ items: [] });
      return;
    }
    let active = true;
    getVias()
      .then((response) => { if (active) setViaList({ items: response.vias || [] }); })
      .catch((exception) => {
        if (active) setViaList((previous) => ({ items: previous?.items || [], error: errorText(exception, "Không tải được danh sách VIA.") }));
      });
    return () => { active = false; };
  }, [revision, extMode, popupMode]);

  useEffect(() => {
    try {
      window.localStorage.setItem(
        FILTER_STORAGE_KEY,
        JSON.stringify({
          viaId,
          status,
          accountType,
          currency,
          search,
          customerFilter,
          cardFilter,
          metricFilter,
        })
      );
    } catch {
      /* bỏ qua nếu trình duyệt chặn localStorage */
    }
  }, [viaId, status, accountType, currency, search, customerFilter, cardFilter, metricFilter]);

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebounced(search.trim());
      setPage(1);
      setSelected(new Set());
    }, 320);
    return () => clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    let active = true;
    if (extMode || popupMode) {
      // Chế độ Extension (?ext=1 / ?popup=1): không tải 2.985 TKQC nội bộ từ DB CRM
      setList({
        key: requestKey,
        data: {
          items: [],
          total_count: 0,
          total_pages: 1,
          page: 1,
          page_size: settings.pageSize,
        } as unknown as AdsCheckResponse,
      });
      return () => { active = false; };
    }
    if (view === "pixels") {
      getAdsCheckPixels({ via_id: viaId ? Number(viaId) : undefined, search: debounced || undefined })
        .then((response) => { if (active) setList({ key: requestKey, pixels: response.items }); })
        .catch((exception) => { if (active) setList({ key: requestKey, error: errorText(exception, "Không tải được Pixel.") }); });
    } else if (apiTab) {
      getAdsCheckData({
        tab: apiTab, via_id: viaId ? Number(viaId) : undefined,
        search: view === "home" ? undefined : debounced || undefined,
        status: hasAccountFilters ? status || undefined : undefined,
        account_type: hasAccountFilters ? accountType || undefined : undefined,
        currency: hasAccountFilters && currency !== "Mix" ? currency : undefined,
        page: view === "home" ? 1 : page, page_size: view === "home" ? 1 : settings.pageSize,
      })
        .then((response) => {
          if (!active) return;
          if (view !== "home" && page > Math.max(1, response.total_pages)) setPage(Math.max(1, response.total_pages));
          setList({ key: requestKey, data: response });
        })
        .catch((exception) => {
          if (active) setList((previous) => ({ key: requestKey, data: previous?.key === requestKey ? previous.data : undefined,
            error: errorText(exception, "Không tải được dữ liệu ADS CHECK.") }));
        });
    }
    return () => { active = false; };
  }, [apiTab, view, viaId, hasAccountFilters, debounced, status, accountType, currency, page, settings.pageSize, requestKey, revision]);

  useEffect(() => {
    if (!settings.refreshSeconds || scanning) return;
    const timer = setInterval(() => { if (!document.hidden) setRevision((value) => value + 1); }, settings.refreshSeconds * 1000);
    return () => clearInterval(timer);
  }, [settings.refreshSeconds, scanning]);

  function updateSettings(next: WorkspaceSettings) {
    if (next.pageSize !== settings.pageSize) changePage(1);
    setSettings(next);
    if (!storageKey) return;
    try { localStorage.setItem(`${storageKey}.settings`, JSON.stringify(next)); }
    catch { setNotice({ message: "Chỉ lưu được cài đặt trong phiên này.", success: false }); }
  }

  function saveNote(key: string, text: string) {
    const next = { ...notes, [key]: text };
    setNotes(next);
    if (!storageKey) return;
    try { localStorage.setItem(`${storageKey}.notes`, JSON.stringify(next)); }
    catch { setNotice({ message: "Chỉ lưu được ghi chú trong phiên này.", success: false }); }
  }

  function changePage(next: number) {
    setPage(next);
    setSelected(new Set());
  }

  function navigate(next: WorkspaceView) {
    if (next === view) return;
    setView(next);
    setNotice(null);
    changePage(1);
  }

  function refresh() {
    setRevision((value) => value + 1);
  }

  function reportAction(message: string, success: boolean) {
    setNotice({ message, success });
    if (success) refresh();
  }

  const summary: CheckSummary | undefined = current?.data?.summary;
  const items = current?.data?.items ?? [];
  const accounts = view === "accounts" ? (extScannedAccounts ?? (items as Account[])) : [];
  const activeVia = viaItems.find((via) => String(via.id) === viaId);
  const profile = activeVia
    ? { name: activeVia.profile_name || activeVia.meta_user_name || activeVia.uid, detail: `UID ${activeVia.uid}`, active: activeVia.token_status === "ACTIVE" }
    : { name: viaId ? `VIA #${viaId}` : "Tất cả VIA", detail: viaId ? "UID —" : `${authorizedVias.length} VIA đã kết nối`, active: !viaId && authorizedVias.length > 0 };
  const selectedVias = activeVia ? [activeVia] : viaId ? [] : viaItems;
  const bmCount = viaList && (!viaId || activeVia) ? selectedVias.reduce((count, via) => count + via.bm_count, 0) : undefined;
  const syncTimestamps = [...selectedVias.map((via) => via.last_synced_at), ...accounts.map((account) => account.last_scanned_at || account.updated_at)];
  const lastSync = syncTimestamps.reduce((latest, value) => Math.max(latest, value ? Date.parse(value) || 0 : 0), 0);
  const lastUpdated = lastSync > 0 ? new Date(lastSync) : null;
  const selectedAccounts = accounts.filter((item) => selected.has(`account:${item.id}`));
  const scopedVias = viaItems.filter((via) => (!viaId || String(via.id) === viaId) &&
    `${via.profile_name || ""} ${via.uid} ${via.meta_user_name || ""}`.toLocaleLowerCase("vi").includes(debounced.toLocaleLowerCase("vi")),
  );
  const scansByVia = new Map(scanRows.map((row) => [row.via.id, row]));
  const rows = view === "vias" ? scopedVias.map((via) => viaRow(via, scansByVia.get(via.id)))
    : view === "accounts" ? accounts.map((acc) => accountRow(acc, openSpendCapModal))
      : view === "bm" ? (items as SyncedBM[]).map(bmRow)
        : view === "pages" ? (items as SyncedPageItem[]).map(pageRow) : (current?.pixels || []).map(pixelRow);
  const columns = view === "vias" ? viaColumns : view === "accounts" ? accountColumns
    : view === "bm" ? bmColumns : view === "pages" ? pageColumns : pixelColumns;
  const pickedRows = rows.filter((row) => selected.has(row.key));
  const selectedBm = view === "bm" && pickedRows.length === 1 ? pickedRows[0].id : undefined;
  const sameBm = selectedAccounts.length && selectedAccounts.every((account) => account.bm_id === selectedAccounts[0].bm_id) ? selectedAccounts[0].bm_id : null;
  const baseFilteredAccounts = useMemo(
    () =>
      hasAccountFilters
        ? filterAdAccounts(accounts, {
            viaId,
            status,
            search,
            accountType,
            currency,
            customerFilter,
            cardFilter,
            metricFilter,
          })
        : accounts,
    [hasAccountFilters, accounts, viaId, status, search, accountType, currency, customerFilter, cardFilter, metricFilter]
  );
  const combinedIdFilter = useMemo(() => ({ ids: idListApplied, exclude: idExclude }), [idListApplied, idExclude]);
  const filteredAccounts = useMemo(
    () => (hasAccountFilters
      ? applyCombinedFilters(baseFilteredAccounts, { bmId: bmFilter, idList: combinedIdFilter, statuses: multiStatuses })
      : baseFilteredAccounts),
    [hasAccountFilters, baseFilteredAccounts, bmFilter, combinedIdFilter, multiStatuses]
  );
  const statusCounts = useMemo(
    () => countByStatus(baseFilteredAccounts, { bmId: bmFilter, idList: combinedIdFilter }),
    [baseFilteredAccounts, bmFilter, combinedIdFilter]
  );
  const missingListIds = useMemo(() => missingAccountIds(accounts, idListApplied), [accounts, idListApplied]);
  function applyIdListFilter() {
    const ids = parseAccountIdList(idListText);
    setIdListApplied(ids);
    changePage(1);
    if (idAutoSelect && ids.length) {
      const matched = applyCombinedFilters(baseFilteredAccounts, { bmId: bmFilter, idList: { ids, exclude: idExclude }, statuses: multiStatuses });
      setSelected(new Set(matched.map((acc) => `account:${acc.id}`)));
    }
  }
  function clearIdListFilter() {
    setIdListText("");
    setIdListApplied([]);
    setIdExclude(false);
  }

  const clientFilteredMode = extScannedAccounts !== null || (isExt && !hasAdminToken);
  const spendByCurrency = summary ? Object.fromEntries(Object.entries(summary.currency_breakdown ?? {}).map(([key, amount]) => [key, amount.total_spend])) : undefined;
  const totals = {
    count: clientFilteredMode && hasAccountFilters ? filteredAccounts.length : (current?.data?.total_count ?? rows.length),
    live: clientFilteredMode && hasAccountFilters
      ? filteredAccounts.filter((a) => Number(a.account_status ?? 1) === 1).length
      : ((view === "accounts" ? summary?.live_count : undefined) ?? rows.filter((row) => row.status.tone === "live").length),
    die: clientFilteredMode && hasAccountFilters
      ? filteredAccounts.filter((a) => Number(a.account_status ?? 1) !== 1 && Number(a.account_status ?? 1) !== 3 && Number(a.account_status ?? 1) !== 7).length
      : ((view === "accounts" ? summary?.die_count : undefined) ?? rows.filter((row) => row.status.tone === "die").length),
    spendByCurrency: view === "accounts" ? spendByCurrency : undefined,
  };

  const scanTargets = scanTarget === "all" ? authorizedVias : scanTarget === "current"
    ? authorizedVias.filter((via) => view === "vias" && pickedRows.length ? selected.has(`via:${via.id}`) : !viaId || String(via.id) === viaId)
    : authorizedVias.filter((via) => String(via.id) === scanTarget);

  async function reloadSecurityTokens() {
    const bridge = getBridgeHandle();
    if (!bridge) {
      setNotice({ message: "Chưa phát hiện Extension Bridge để quét Token/Cookie từ trình duyệt.", success: false });
      return;
    }
    setReloadingSecurity(true);
    try {
      const fn = bridge.getSecurityTokens || bridge.getSession;
      const res = await fn(true);
      if (res) {
        setExtSession(res);
        setSecurityTokens({
          eaag: res.eaag_token || "",
          eaab: res.eaab_token || "",
          eaai: res.eaai_token || "",
          eaah: res.eaah_token || "",
          cookie: res.cookie || "",
        });
        setNotice({
          message: res.ok
            ? `Đã tải lại Token & Cookie cho UID ${res.uid || "FB"}.`
            : "Chưa phát hiện phiên Facebook đang đăng nhập trên trình duyệt.",
          success: Boolean(res.ok),
        });
      }
    } catch (err) {
      setNotice({ message: errorText(err, "Không tải lại được thông tin bảo mật."), success: false });
    } finally {
      setReloadingSecurity(false);
    }
  }

  async function saveExtKeyFromSettings(nextKey: string) {
    if (!nextKey) {
      window.localStorage.removeItem(EXT_KEY_STORAGE);
      setExtKey("");
      setExtKeyInfo(null);
      return;
    }
    const res = await fetch(`${API_BASE}/api/v1/ext/verify-key`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Extension-Key": nextKey },
      body: JSON.stringify({ key: nextKey }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Key Extension không hợp lệ.");
    window.localStorage.setItem(EXT_KEY_STORAGE, nextKey);
    setExtKey(nextKey);
    setExtKeyInfo(data as ExtKeyInfo);
  }

  async function handleVerifyExtKey(e: FormEvent) {
    e.preventDefault();
    const candidate = extKeyInput.trim();
    if (!candidate || verifyingKey) return;
    setVerifyingKey(true);
    setKeyError(null);
    try {
      const res = await fetch(`${API_BASE}/api/v1/ext/verify-key`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Extension-Key": candidate },
        body: JSON.stringify({ key: candidate }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Key Extension không hợp lệ.");
      window.localStorage.setItem(EXT_KEY_STORAGE, candidate);
      setExtKey(candidate);
      setExtKeyInfo(data as ExtKeyInfo);
      setExtKeyInput("");
    } catch (err) {
      setKeyError(err instanceof Error ? err.message : "Không xác thực được Key.");
    } finally {
      setVerifyingKey(false);
    }
  }

  async function syncExtToCrm() {
    if (syncingCrm) return;
    const bridge = getBridgeHandle();
    let sess = extSession;
    if (!sess && bridge) {
      sess = await bridge.getSession(false).catch(() => null);
      if (sess) setExtSession(sess);
    }
    if (!sess?.uid) {
      setNotice({ message: "Chưa nhận diện được UID Facebook đang mở trên trình duyệt.", success: false });
      return;
    }
    const authHeaders: Record<string, string> = { "Content-Type": "application/json" };
    if (extKey) {
      authHeaders["X-Extension-Key"] = extKey;
    } else {
      const jwt = getSessionToken();
      if (jwt) authHeaders.Authorization = `Bearer ${jwt}`;
    }

    setSyncingCrm(true);
    setNotice(null);
    const allAccs = extScannedAccounts || accounts;
    const allBms = extScannedBms || [];
    const allPages = extScannedPages || [];
    const CHUNK_SIZE = 50;
    const chunks: Account[][] = [];
    for (let i = 0; i < allAccs.length; i += CHUNK_SIZE) {
      chunks.push(allAccs.slice(i, i + CHUNK_SIZE));
    }
    if (chunks.length === 0) chunks.push([]);

    try {
      let syncedCount = 0;
      let totalAutoAssigned = 0;
      let totalC4Found = 0;
      let c4ErrorsCount = 0;
      for (let idx = 0; idx < chunks.length; idx += 1) {
        const batch = chunks[idx];
        const isLastBatch = idx === chunks.length - 1;
        setSyncProgress(`Đang đồng bộ ${Math.min(syncedCount + batch.length, allAccs.length)}/${allAccs.length} TKQC...`);
        const res = await apiFetch(`${API_BASE}/api/v1/vias/bridge-sync`, {
          method: "POST",
          headers: authHeaders,
          body: JSON.stringify({
            fb_uid: sess.uid,
            profile_name: sess.profile_name || `VIA ${sess.uid}`,
            cookie: idx === 0 ? (sess.cookie || undefined) : undefined,
            access_token: idx === 0 ? (sess.access_token || sess.eaag_token || sess.eaab_token || undefined) : undefined,
            eaag_token: idx === 0 ? (sess.eaag_token || undefined) : undefined,
            eaab_token: idx === 0 ? (sess.eaab_token || undefined) : undefined,
            ad_accounts: batch,
            businesses: idx === 0 ? allBms : [],
            pages: idx === 0 ? allPages : [],
            run_c4_sync: isLastBatch,
          }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || data.ok === false) {
          throw new Error(data.detail || data.message || `Batch ${idx + 1}/${chunks.length} thất bại (HTTP ${res.status}).`);
        }
        if (typeof data.auto_assigned_to_customers === "number") {
          totalAutoAssigned += data.auto_assigned_to_customers;
        }
        if (typeof data.total_c4_ids_found === "number") {
          totalC4Found = Math.max(totalC4Found, data.total_c4_ids_found);
        }
        if (Array.isArray(data.c4_sync_errors)) {
          c4ErrorsCount += data.c4_sync_errors.length;
        }
        syncedCount += batch.length;
      }
      const c4Note = totalAutoAssigned > 0
        ? ` · Tự động gán ${totalAutoAssigned} TKQC vào Khách hàng (C4:C)`
        : c4ErrorsCount > 0
        ? ` · Cảnh báo: ${c4ErrorsCount} lỗi đọc Sheet C4:C`
        : totalC4Found > 0
        ? ` · Đã đối chiếu ${totalC4Found} ID từ C4:C`
        : "";
      setNotice({
        message: `Đã đồng bộ ${allAccs.length} TKQC · ${allBms.length} BM · ${allPages.length} Page lên CRM (VIA ${sess.uid})${c4Note}.`,
        success: true,
      });
      refresh();
    } catch (err) {
      const rawMsg = errorText(err, "Lỗi đồng bộ lên CRM.");
      const friendly = rawMsg.includes("Failed to fetch")
        ? "Lỗi kết nối mạng tới Server CRM (Failed to fetch). Vui lòng kiểm tra lại Proxy hoặc mạng."
        : rawMsg;
      setNotice({ message: friendly, success: false });
    } finally {
      setSyncProgress(null);
      setSyncingCrm(false);
    }
  }

  async function runScan() {
    if (scanning) return;
    setSuggestTokenFallback(false);
    const bridge = getBridgeHandle();

    // Luồng 2: TOKEN (Cookie · EAAG · EAAB) -> ưu tiên Extension Bridge, fallback Server/Token nhập tay
    if (engineMode === "token") {
      if (bridge && !manualFbToken.trim()) {
        setScanning(true);
        setNotice(null);
        try {
          const res = await bridge.scanAccounts();
          if (!res.ok) throw new Error(res.error || "Quét bằng Extension thất bại.");
          if (res.session) {
            setExtSession(res.session);
            setSecurityTokens({
              eaag: res.session.eaag_token || "",
              eaab: res.session.eaab_token || "",
              eaai: res.session.eaai_token || "",
              eaah: res.session.eaah_token || "",
              cookie: res.session.cookie || "",
            });
          }
          const listItems = Array.isArray(res.items) ? res.items : [];
          const bmItems = Array.isArray(res.businesses) ? res.businesses : [];
          const pageItems = Array.isArray(res.pages) ? res.pages : [];
          setExtScannedAccounts(listItems);
          setExtScannedBms(bmItems);
          setExtScannedPages(pageItems);
          setNotice({
            message: `Đã quét ${listItems.length} TKQC · ${bmItems.length} BM · ${pageItems.length} Page qua Extension. Bấm "Đồng bộ lên CRM" để lưu.`,
            success: true,
          });
        } catch (err) {
          const rawMsg = errorText(err, "Lỗi quét bằng Extension.");
          const msg = rawMsg.includes("Failed to fetch")
            ? "Lỗi quét từ trình duyệt (Failed to fetch). Vui lòng kiểm tra Proxy/mạng hoặc đăng nhập lại Facebook."
            : rawMsg;
          setNotice({ message: msg, success: false });
        } finally {
          setScanning(false);
        }
        return;
      }

      if (bridge && manualFbToken.trim()) {
        setScanning(true);
        setNotice(null);
        try {
          const res = await bridge.scanAccounts(manualFbToken.trim());
          if (!res.ok) throw new Error(res.error || "Quét bằng Token qua Extension thất bại.");
          if (res.session) {
            setExtSession(res.session);
            setSecurityTokens({
              eaag: res.session.eaag_token || "",
              eaab: res.session.eaab_token || "",
              eaai: res.session.eaai_token || "",
              eaah: res.session.eaah_token || "",
              cookie: res.session.cookie || "",
            });
          }
          const listItems = Array.isArray(res.items) ? res.items : [];
          const bmItems = Array.isArray(res.businesses) ? res.businesses : [];
          const pageItems = Array.isArray(res.pages) ? res.pages : [];
          setExtScannedAccounts(listItems);
          setExtScannedBms(bmItems);
          setExtScannedPages(pageItems);
          setNotice({
            message: `Đã quét ${listItems.length} TKQC · ${bmItems.length} BM · ${pageItems.length} Page bằng Token nhập tay qua Extension.`,
            success: true,
          });
        } catch (err) {
          setNotice({ message: errorText(err, "Lỗi quét bằng Token."), success: false });
        } finally {
          setScanning(false);
        }
        return;
      }

      setScanning(true);
      setNotice(null);
      try {
        const headers: Record<string, string> = { "Content-Type": "application/json" };
        if (extKey) headers["X-Extension-Key"] = extKey;
        else {
          const jwt = getSessionToken();
          if (jwt) headers.Authorization = `Bearer ${jwt}`;
        }
        const res = await apiFetch(`${API_BASE}/api/v1/adscheck/bridge-fallback-scan`, {
          method: "POST",
          headers,
          body: JSON.stringify({
            source_mode: "token",
            access_token: manualFbToken.trim() || null,
            via_uid: extSession?.uid || activeVia?.uid || null,
          }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || "Không quét được bằng luồng TOKEN.");
        const listItems = Array.isArray(data.items) ? data.items : [];
        if (listItems.length > 0) {
          setExtScannedAccounts(listItems);
          setNotice({ message: `Đã quét ${listItems.length} TKQC qua luồng TOKEN (${data.source || "token"}).`, success: true });
        } else {
          setNotice({ message: "Luồng TOKEN trả về 0 TKQC mới — giữ nguyên danh sách hiện tại.", success: false });
        }
      } catch (err) {
        setNotice({ message: errorText(err, "Lỗi quét luồng TOKEN (giữ nguyên danh sách hiện tại)."), success: false });
      } finally {
        setScanning(false);
      }
      return;
    }

    // Luồng 1: API (Meta Chính thức)
    if (isExt && !hasAdminToken) {
      setScanning(true);
      setNotice(null);
      try {
        const res = await apiFetch(`${API_BASE}/api/v1/adscheck/bridge-fallback-scan`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...(extKey ? { "X-Extension-Key": extKey } : {}),
          },
          body: JSON.stringify({
            source_mode: "api",
            via_uid: extSession?.uid || null,
          }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.detail || "Không quét được qua Meta API Chính thức.");
        const listItems = Array.isArray(data.items) ? data.items : [];
        setExtScannedAccounts(listItems);
        setNotice({ message: `Đã quét ${listItems.length} TKQC qua Meta API Chính thức.`, success: true });
      } catch (err) {
        setSuggestTokenFallback(true);
        setNotice({ message: errorText(err, "Lỗi quét Meta API Chính thức."), success: false });
      } finally {
        setScanning(false);
      }
      return;
    }

    if (!scanTargets.length) {
      setSuggestTokenFallback(true);
      setNotice({ message: "Chưa có VIA nào cấp quyền Official API. Bạn có thể chuyển sang luồng TOKEN.", success: false });
      return;
    }
    setScanning(true);
    setNotice(null);
    const results: ScanRow[] = scanTargets.map((via) => ({ via, state: "wait" }));
    setScanRows([...results]);
    for (let index = 0; index < results.length; index += 1) {
      const via = results[index].via;
      results[index] = { via, state: "run" };
      setScanRows([...results]);
      try {
        const result = await scanVia(via.id);
        results[index] = { via, state: result.ok ? "done" : "fail", result };
      } catch (exception) {
        const result: ScanResult = { ok: false, via_id: via.id, error: errorText(exception, "Lỗi quét tài sản.") };
        results[index] = { via, state: "fail", result };
      }
      setScanRows([...results]);
    }
    setScanning(false);
    const failed = results.filter((result) => result.state === "fail").length;
    if (failed > 0) setSuggestTokenFallback(true);
    setNotice({ message: `Đã quét ${results.length - failed}/${results.length} VIA qua Meta API${failed ? `. Có ${failed} VIA lỗi.` : "."}`, success: failed === 0 });
    refresh();
  }

  async function exportCsv(selectedOnly: boolean) {
    if (exporting) return;
    setExporting(true);
    try {
      const data = selectedOnly ? [...selectedAccounts] : [];
      let expected = data.length;
      if (!selectedOnly) {
        for (let part = 1; part <= 40; part += 1) {
          const response = await getAdsCheckData({ tab: "accounts", via_id: viaId ? Number(viaId) : undefined,
            search: hasAccountFilters ? debounced || undefined : undefined,
            status: hasAccountFilters ? status || undefined : undefined,
            account_type: hasAccountFilters ? accountType || undefined : undefined,
            currency: hasAccountFilters && currency !== "Mix" ? currency : undefined, page: part, page_size: 500 });
          data.push(...(response.items as Account[]));
          expected = response.total_count;
          if (data.length >= expected || !response.items.length) break;
        }
      }
      const header = ["ID TKQC", "Tên", "Trạng thái", "Lý do khóa", "Loại", "BM", "Tiền tệ", "Số dư", "Đã tiêu", "Limit/ngày",
        "Ngưỡng", "Spend cap", "Thẻ", "Quyền", "Múi giờ", "Ngày tạo", "Số Pixel", "VIA"];
      const records = data.map((account) => {
        const { label, detail } = accountStatus(account);
        return [account.act_id, account.name, label, detail, account.account_type, account.business_name || account.bm_id,
          account.currency, account.balance, account.amount_spent ?? account.total_spend,
          account.ad_trust_dsl < 0 ? "Không giới hạn" : account.ad_trust_dsl, account.threshold, account.spend_cap,
          account.funding_source_summary, (account.user_role && roleNames[account.user_role]) || account.user_role,
          account.timezone_name, fmtDate(account.created_time), account.pixel_count, account.via_profile_name];
      });
      const csv = [header, ...records].map((values) => values.map(csvCell).join(",")).join("\n");
      const url = URL.createObjectURL(new Blob(["\uFEFF", csv], { type: "text/csv;charset=utf-8" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = `ads-check-${new Date().toISOString().slice(0, 10)}.csv`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      setNotice({ message: `Đã xuất ${data.length}/${expected} tài khoản.`, success: data.length === expected });
    } catch (exception) {
      setNotice({ message: errorText(exception, "Không xuất được CSV."), success: false });
    } finally { setExporting(false); }
  }

  const actions: WorkspaceAction[] = [
    { id: "scan", label: "Quét tài sản", description: "Lấy TKQC, BM, Fanpage và Pixel từ Meta.", icon: "sync", staffOnly: true,
      content: <form onSubmit={(event) => { event.preventDefault(); void runScan(); }}>
        <label>Hồ sơ đã cấp quyền<select value={scanTarget} onChange={(event) => setScanTarget(event.target.value)} disabled={scanning}>
          <option value="current">Theo bộ lọc hoặc VIA đã chọn</option><option value="all">Tất cả VIA đã cấp quyền</option>
          {authorizedVias.map((via) => <option key={via.id} value={via.id}>{via.profile_name || via.uid}</option>)}
        </select></label>
        {authorizedVias.length === 0 && <p>Cấp quyền Facebook trong <Link href="/vias">Dàn VIA</Link> trước khi quét.</p>}
        <button type="submit" className="ws-button ws-primary" disabled={scanning || !scanTargets.length}>{scanning ? "Đang quét…" : `Quét ${scanTargets.length} VIA`}</button>
        {scanRows.length > 0 && <ul aria-live="polite">{scanRows.map((row) => <li key={row.via.id}>
          <strong>{row.via.profile_name || row.via.uid}</strong> · {scanLabel(row.state)}
          {row.result?.counts && <small> · {row.result.counts.accounts} TKQC ({row.result.counts.live} Live / {row.result.counts.die} Die) · {row.result.counts.bms} BM · {row.result.counts.pages} Page · {row.result.counts.pixels} Pixel</small>}
          {row.result?.error && <div>{row.result.error}</div>}
          {!!row.result?.warnings?.length && <details open={settings.expandedLog || undefined}><summary>{row.result.warnings.length} cảnh báo</summary><ul>{row.result.warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul></details>}
        </li>)}</ul>}
      </form> },
    { id: "reload", label: "Làm mới danh sách", description: "Tải dữ liệu đã đồng bộ từ hệ thống.", icon: "refresh",
      content: <button type="button" className="ws-button" onClick={refresh}>Tải lại dữ liệu</button> },
    ...(view === "vias" && !isExt ? [{ id: "import", label: "Nhập hồ sơ VIA", description: "Thêm hồ sơ theo UID để cấp quyền Meta.", icon: "upload" as const,
      staffOnly: true, content: <ImportViaAction report={reportAction} /> }] : []),
    ...(view === "accounts" && !isExt ? [{ id: "customers", label: "Khách hàng & Campaign", description: "Gắn khách chạy chung và phân bổ chi tiêu Campaign.", icon: "settings" as const,
      staffOnly: true, content: <SharedAccountAction account={selectedAccounts.length === 1 ? selectedAccounts[0] : undefined} report={reportAction} /> }, { id: "fee", label: "Phí dịch vụ", description: "Cập nhật phí riêng của tài khoản được chọn.", icon: "settings" as const,
      staffOnly: true, content: <AccountFeeAction account={selectedAccounts.length === 1 ? selectedAccounts[0] : undefined} report={reportAction} /> }] : []),
    ...(view === "accounts" || view === "bm" ? [{ id: "share", label: "Chia sẻ BM và TKQC", description: "Cấp quyền TKQC cho Partner BM qua Meta API.", icon: "business" as const,
      staffOnly: true, content: <OfficialAccountAction mode="share" account={selectedAccounts.length === 1 ? selectedAccounts[0] : undefined} report={reportAction} /> }] : []),
    ...(["add-user", "grant", "spend-cap"] as const).map(id => ({ id, label: id === "spend-cap" ? "Đặt Spend Cap" : "Cấp quyền TKQC", description: "Cập nhật bằng Official Meta API.", icon: "settings" as const, staffOnly: true,
      content: <OfficialAccountAction mode={id === "spend-cap" ? "cap" : "user"} account={selectedAccounts.length === 1 ? selectedAccounts[0] : undefined} report={reportAction} /> })),
    { id: "create-campaign", label: "Lên Camp", description: "Tạo chiến dịch PAUSED và lưu bản nháp CRM.", icon: "campaign", staffOnly: true,
      content: <a href="/ads/create" className="ws-button ws-primary">Mở trình tạo chiến dịch ↗</a> },
    { id: "export", label: "Xuất CSV", description: "Tải danh sách tài khoản quảng cáo.", icon: "export", staffOnly: true,
      content: <div className="ws-action-form">
        <button type="button" className="ws-button" onClick={() => void exportCsv(false)} disabled={exporting}>{exporting ? "Đang xuất…" : "Xuất theo bộ lọc"}</button>
        {view === "accounts" && <button type="button" className="ws-button" onClick={() => void exportCsv(true)} disabled={exporting || !selectedAccounts.length}>Xuất {selectedAccounts.length} TKQC đã chọn</button>}
      </div> },
  ];

  function renderToolbar(drawerButton: ReactNode) {
    return <>
      <div className="ws-toolbar rounded-xl">
        <div className="ws-toolbar-group ws-toolbar-filters">
          <button type="button" className="ws-button ws-primary bg-[#0754C3] text-white font-bold rounded-xl"
            disabled={scanning} onClick={() => void runScan()}>
            <span aria-hidden="true">▶</span> {scanning ? "Đang quét…" : engineMode === "token" ? "Quét TOKEN" : "Quét API"}
          </button>
          {!isExt && (
            <div className="inline-flex rounded-lg border border-slate-300 bg-slate-100 p-0.5 text-xs font-semibold" role="group" aria-label="Nguồn dữ liệu">
              <button
                type="button"
                onClick={() => switchEngineMode("api")}
                className={`rounded-md px-2.5 py-1 transition ${engineMode === "api" ? "bg-[#0754C3] text-white shadow-sm" : "text-slate-600 hover:text-slate-900"}`}
                title="Đọc và thao tác qua Meta Marketing API Chính thức"
              >
                API (Meta Chính thức)
              </button>
              <button
                type="button"
                onClick={() => switchEngineMode("token")}
                className={`rounded-md px-2.5 py-1 transition ${engineMode === "token" ? "bg-[#0754C3] text-white shadow-sm" : "text-slate-600 hover:text-slate-900"}`}
                title="Dùng Cookie, Token EAAG, Token EAAB (ưu tiên Extension Bridge nếu có)"
              >
                TOKEN (Cookie · EAAG · EAAB)
              </button>
            </div>
          )}
          {engineMode === "token" && (
            <span className={`rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${hasBridge ? "bg-emerald-50 text-emerald-700 border border-emerald-200" : "bg-amber-50 text-amber-800 border border-amber-200"}`}>
              {hasBridge ? "Extension (Cookie trình duyệt)" : "Token VIA / Nhập tay"}
            </span>
          )}
          {(extScannedAccounts !== null || extSession?.uid) && (
            <button
              type="button"
              className="ws-button bg-emerald-600 text-white font-semibold rounded-xl hover:bg-emerald-700"
              disabled={syncingCrm}
              onClick={() => void syncExtToCrm()}
            >
              {syncingCrm ? (syncProgress || "Đang đồng bộ…") : "Đồng bộ lên CRM"}
            </button>
          )}
          {!unavailable && <>
            {!isExt && (
              <select value={viaId} onChange={(event) => { setViaId(event.target.value); changePage(1); }} aria-label="Lọc theo VIA">
                <option value="">Tất cả VIA</option>
                {viaId && !viaItems.some((via) => String(via.id) === viaId) && <option value={viaId}>VIA #{viaId}</option>}
                {viaItems.map((via) => <option key={via.id} value={via.id}>{via.profile_name || via.uid}</option>)}
              </select>
            )}
            {hasAccountFilters && <select value={status} onChange={(event) => { setStatus(event.target.value); changePage(1); }} aria-label="Lọc trạng thái">
              <option value="">Tất cả trạng thái</option><option value="LIVE">Hoạt động (LIVE)</option><option value="DIE">Vô hiệu hóa / DIE</option>
              <option value="UNSETTLED">Nợ / Hạn chế</option><option value="IN_REVIEW">Đang xét duyệt</option>
            </select>}
            <label className="ws-search">
              <MonoIcon name="search" />
              <input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Tìm kiếm…" aria-label="Tìm tài sản" />
            </label>
            {hasAccountFilters && <select value={accountType} onChange={(event) => { setAccountType(event.target.value); changePage(1); }} aria-label="Lọc loại tài khoản">
              <option value="">Cá nhân &amp; BM</option><option value="PERSONAL">Cá nhân</option><option value="BM">Thuộc BM</option>
            </select>}
          </>}
        </div>
        <div className="ws-toolbar-group">
          <label className="ws-run-field" title="Giao diện mẫu. Luồng quét hiện chạy tuần tự theo cấu hình hệ thống.">
            Luồng <input type="number" value={3} readOnly aria-label="Luồng" />
          </label>
          <label className="ws-run-field" title="Giao diện mẫu. Quét tài sản hiện dùng thời gian chờ của hệ thống.">
            Delay <input type="number" value={0} readOnly aria-label="Delay" />
          </label>
          {isExt && extKey ? (
            <button
              type="button"
              className="ws-button ws-toolbar-icon"
              onClick={() => {
                window.localStorage.removeItem(EXT_KEY_STORAGE);
                setExtKey("");
                setExtKeyInfo(null);
              }}
              title="Đổi Key Extension cá nhân"
            >
              <span>Đổi Key</span>
            </button>
          ) : (
            <button type="button" className="ws-button ws-toolbar-icon" onClick={() => setBridgeTokenOpen(true)}
              aria-label="VIA Bridge Token" title="Lấy VIA Bridge Token cho Extension ADS">
              <MonoIcon name="link" /> <span>Bridge Token</span>
            </button>
          )}
          {!isExt && <SmitBridgeDownload />}
          <button type="button" className="ws-button ws-toolbar-icon" onClick={() => void exportCsv(false)} disabled={exporting}
            aria-label="Xuất CSV" title="Xuất CSV"><MonoIcon name="export" /> <span>{exporting ? "Đang xuất…" : "Xuất CSV"}</span></button>
          {adsArea && <Link href="/campaigns" className="ws-button ws-toolbar-icon" title="Quản lý Camp" aria-label="Quản lý Camp">
            <MonoIcon name="campaign" /> <span>Quản lý Camp</span>
          </Link>}
          {drawerButton}
        </div>
      </div>
      {!unavailable && <div className="ws-sync-banner bg-sky-50 border-sky-200">
        <div><MonoIcon name="sync" />
          <span>{lastUpdated ? <>Dữ liệu <strong>{adsArea ? "ADS" : titles[view]}</strong> cập nhật lúc{" "}
            <time className="ws-numeric" dateTime={lastUpdated.toISOString()}>{lastUpdated.toLocaleTimeString("vi-VN", dataTimeOptions)}{" "}
              {lastUpdated.toLocaleDateString("vi-VN", dataDateOptions)}</time>.</> : "Chưa có thời điểm cập nhật dữ liệu."}{" "}
            Tải lại để cập nhật dữ liệu mới nhất.</span>
        </div>
        <button type="button" className="ws-button ws-primary" onClick={refresh}><MonoIcon name="refresh" /> Tải lại</button>
      </div>}
    </>;
  }

  const displayError = current?.error || viaList?.error;
  const visibleNotice = notice && (!notice.success || settings.notifications) ? notice : null;

  if (isExt && !hasAdminToken && !extKey) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 p-4">
        <form onSubmit={handleVerifyExtKey} className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-6 shadow-lg space-y-4">
          <div>
            <h1 className="text-lg font-bold text-slate-900">ADSOS Extension — Nhập Key cá nhân</h1>
            <p className="mt-1 text-xs text-slate-500">
              Dùng 1 Key cá nhân do Admin cấp để quét và đồng bộ TKQC trên nhiều Chrome Profile mà không cần đăng nhập CRM.
            </p>
          </div>
          <label className="block text-xs font-semibold text-slate-700">
            Key Extension (X-Extension-Key)
            <input
              type="password"
              required
              autoFocus
              value={extKeyInput}
              onChange={(e) => setExtKeyInput(e.target.value)}
              placeholder="adsos_ext_..."
              className="mt-1.5 w-full rounded-xl border border-slate-300 px-3 py-2 text-sm font-mono"
            />
          </label>
          {keyError && <p className="rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-700">{keyError}</p>}
          <button
            type="submit"
            disabled={verifyingKey || !extKeyInput.trim()}
            className="w-full rounded-xl bg-[#0754C3] py-2.5 text-sm font-bold text-white hover:bg-[#0645a3] disabled:opacity-50"
          >
            {verifyingKey ? "Đang xác thực Key…" : "Kích hoạt Extension Workspace"}
          </button>
        </form>
      </div>
    );
  }

  const effectiveStaff: WorkspaceIdentity = isExt && extKeyInfo
    ? { name: extKeyInfo.owner_name, detail: extKeyInfo.role }
    : staff;

  if (popupMode) {
    const popupOrdered = [...filteredAccounts].sort((a, b) => {
      if (!focusActId) return 0;
      const aMatch = String(a.act_id || "").replace(/^act_/, "") === focusActId ? -1 : 0;
      const bMatch = String(b.act_id || "").replace(/^act_/, "") === focusActId ? -1 : 0;
      return aMatch - bMatch;
    });
    const popupViaLabel = extSession?.uid
      ? `${extSession.profile_name || "VIA"} (${extSession.uid})`
      : activeVia
        ? `${activeVia.profile_name || "VIA"} (${activeVia.uid})`
        : effectiveStaff.name;

    return (
      <div className="mx-auto min-h-screen w-full max-w-[400px] bg-slate-50 p-2.5 text-xs text-slate-900">
        <header className="flex items-center justify-between gap-2 rounded-xl border border-slate-200 bg-white px-3 py-2 shadow-sm">
          <div className="min-w-0">
            <div className="truncate font-bold text-slate-900">{popupViaLabel}</div>
            <div className="text-[11px] text-slate-500">{popupOrdered.length} / {accounts.length} TKQC</div>
          </div>
          <div className="flex shrink-0 items-center gap-1">
            <button
              type="button"
              disabled={scanning}
              onClick={() => void runScan()}
              className="rounded-lg bg-[#0754C3] px-2.5 py-1.5 text-[11px] font-bold text-white hover:bg-[#0645a3] disabled:opacity-50"
            >
              {scanning ? "Đang quét…" : "↻ Quét"}
            </button>
            <button
              type="button"
              disabled={syncingCrm}
              onClick={() => void syncExtToCrm()}
              className="rounded-lg bg-emerald-600 px-2.5 py-1.5 text-[11px] font-bold text-white hover:bg-emerald-700 disabled:opacity-50"
            >
              {syncingCrm ? (syncProgress || "Đang đồng bộ…") : "Đồng bộ CRM"}
            </button>
            <a
              href="/adscheck?ext=1"
              target="_blank"
              rel="noopener noreferrer"
              className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-[11px] font-semibold text-slate-700 hover:bg-slate-50"
              title="Mở rộng toàn màn hình"
            >
              ↗ Mở rộng
            </a>
          </div>
        </header>

        <div className="mt-2 flex items-center gap-1.5">
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Tìm tên / ID TKQC..."
            className="h-8 flex-1 rounded-lg border border-slate-300 bg-white px-2.5 text-xs"
          />
          <select
            value={status}
            onChange={(e) => setStatus(e.target.value)}
            className="h-8 rounded-lg border border-slate-300 bg-white px-2 text-xs font-semibold"
          >
            <option value="">Tất cả</option>
            <option value="LIVE">Hoạt động</option>
            <option value="DIE">DIE</option>
          </select>
        </div>

        {(visibleNotice || bridgeUpdateVersion) && (
          <div className={`mt-2 rounded-lg px-2.5 py-1.5 text-[11px] font-medium ${visibleNotice && !visibleNotice.success ? "bg-rose-50 text-rose-700" : "bg-sky-50 text-sky-800"}`}>
            {bridgeUpdateVersion ? `Có bản Extension mới v${bridgeUpdateVersion} (/ext trên Bot Telegram).` : visibleNotice?.message}
          </div>
        )}

        <div className="mt-2 space-y-2">
          {popupOrdered.slice(0, 80).map((acc) => {
            const st = accountStatus(acc);
            const isFocus = Boolean(focusActId && String(acc.act_id || "").replace(/^act_/, "") === focusActId);
            const ccy = acc.currency || "USD";
            return (
              <div
                key={acc.act_id}
                className={`rounded-xl border bg-white p-2.5 shadow-sm ${isFocus ? "border-[#0754C3] ring-1 ring-[#0754C3]" : "border-slate-200"}`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="truncate font-bold text-slate-900">{acc.name || acc.act_id}</div>
                    <div className="font-mono text-[11px] text-slate-500">{String(acc.act_id || "").replace(/^act_/, "")} · {ccy}</div>
                  </div>
                  <span className={`shrink-0 rounded-full px-2 py-0.5 text-[10px] font-bold ${st.tone === "live" ? "bg-emerald-50 text-emerald-700" : st.tone === "die" ? "bg-rose-50 text-rose-700" : "bg-amber-50 text-amber-800"}`}>
                    {st.label}
                  </span>
                </div>
                <div className="mt-1.5 flex flex-wrap items-center justify-between gap-1.5 border-t border-slate-100 pt-1.5 text-[11px] text-slate-600 tabular-nums">
                  <span>Quỹ: <strong>{Number(acc.balance || 0).toLocaleString("vi-VN")}</strong></span>
                  <span>Tiêu: <strong>{Number(acc.amount_spent ?? acc.total_spend ?? 0).toLocaleString("vi-VN")}</strong></span>
                  <span>Ngưỡng: <strong>{Number(acc.threshold_amount ?? acc.threshold ?? 0).toLocaleString("vi-VN")}</strong></span>
                  <span>Limit: <strong>{Number(acc.ad_trust_dsl ?? 0) < 0 ? "Không giới hạn" : Number(acc.ad_trust_dsl ?? 0).toLocaleString("vi-VN")}</strong></span>
                  <span className="truncate max-w-[140px]">{acc.funding_source_summary || "Chưa gắn thẻ"}</span>
                  <button
                    type="button"
                    onClick={() => openSpendCapModal(acc)}
                    className="rounded bg-slate-100 px-1.5 py-0.5 font-semibold text-[#0754C3] hover:bg-sky-50"
                  >
                    + Limit
                  </button>
                  <MetaBillingLink accountId={acc.act_id} />
                </div>
              </div>
            );
          })}
          {popupOrdered.length === 0 && (
            <div className="rounded-xl border border-dashed border-slate-300 bg-white p-4 text-center text-slate-500">
              Chưa có TKQC phù hợp. Bấm <strong>↻ Quét</strong> để tải dữ liệu.
            </div>
          )}
        </div>

        {spendCapTarget && (
          <Modal title={`Đặt giới hạn chi tiêu: ${spendCapTarget.name}`} onClose={() => { if (!savingSpendCap) setSpendCapTarget(null); }}>
            <MetaBillingLink accountId={spendCapTarget.act_id} />
            <form
              className="admin-form"
              onSubmit={async (e: FormEvent) => {
                e.preventDefault();
                if (!spendCapTarget || savingSpendCap) return;
                setSavingSpendCap(true);
                try {
                  const raw = spendCapInput.trim();
                  const val = raw === "" || Number(raw) <= 0 ? 0 : Number(raw);
                  const bridge = getBridgeHandle();
                  if (engineMode === "token" && bridge) {
                    const bRes = await bridge.updateSpendCap(spendCapTarget.act_id, val, spendCapTarget.currency || "USD", manualFbToken.trim() || undefined);
                    if (!bRes.ok) throw new Error(bRes.error || "Không cập nhật được Spend Cap.");
                  } else {
                    const res = await apiFetch(`${API_BASE}/api/v1/adscheck/accounts/${encodeURIComponent(spendCapTarget.act_id)}/spend-cap`, {
                      method: "POST",
                      headers: { "Content-Type": "application/json", ...(extKey ? { "X-Extension-Key": extKey } : {}) },
                      body: JSON.stringify({ spend_cap: val, source_mode: engineMode }),
                    });
                    if (!res.ok) throw new Error("Không cập nhật được Spend Cap.");
                  }
                  setSpendCapTarget(null);
                  setNotice({ message: "Đã cập nhật giới hạn chi tiêu.", success: true });
                  refresh();
                } catch (err) {
                  setNotice({ message: errorText(err, "Không cập nhật được giới hạn."), success: false });
                } finally {
                  setSavingSpendCap(false);
                }
              }}
            >
              <label>
                Số tiền giới hạn mới (0 để gỡ)
                <input type="number" min="0" step="any" value={spendCapInput} onChange={(e) => setSpendCapInput(e.target.value)} />
              </label>
              <div className="form-footer">
                <button type="button" className="btn" onClick={() => setSpendCapTarget(null)}>Hủy</button>
                <button type="submit" className="btn primary" disabled={savingSpendCap}>{savingSpendCap ? "Đang lưu…" : "Lưu"}</button>
              </div>
            </form>
          </Modal>
        )}
      </div>
    );
  }

  return (
    <WorkspaceShell audience="staff" view={view} onNavigate={navigate} onSettings={() => setSettingsOpen(true)} onReview={onReview}
      extensionMode={isExt}
      staff={effectiveStaff} profile={extSession?.uid ? { name: extSession.profile_name || extSession.uid, detail: `UID ${extSession.uid}`, active: true } : profile}
      notice={displayError || visibleNotice?.message} toolbar={renderToolbar}
      drawer={<ActionDrawer audience="staff" actions={adsArea ? adsDrawerActions(actions) : actions} />}>
      {(displayError || visibleNotice || suggestTokenFallback || bridgeUpdateVersion) && <div className="ws-banners">
        {bridgeUpdateVersion && (
          <p className="ws-banner" role="status">
            Đã có bản Extension nền mới (v{bridgeUpdateVersion}) — Vui lòng tải bản mới tại Bot Telegram (<code>/ext</code>) hoặc giải nén đè &amp; bấm Tải lại trong Tiện ích Chrome.
          </p>
        )}
        {displayError && <p className="ws-banner" role="alert">{displayError}</p>}
        {visibleNotice && (
          <div className="ws-banner flex flex-wrap items-center justify-between gap-2" role={visibleNotice.success ? "status" : "alert"}>
            <span>{visibleNotice.message}</span>
            {suggestTokenFallback && engineMode === "api" && (
              <button
                type="button"
                onClick={() => switchEngineMode("token")}
                className="rounded-lg bg-[#0754C3] px-3 py-1 text-xs font-bold text-white hover:bg-[#0645a3]"
              >
                Chuyển sang luồng TOKEN →
              </button>
            )}
          </div>
        )}
      </div>}

      {view === "home" ? (
        <WorkspaceHome audience="staff" user={staff} accountSummary={summary} bmCount={bmCount} busy={busy}
          hideCurrency={settings.hideCurrency} onNavigate={navigate} />
      ) : view === "campaigns" ? (
        <section className="ws-table-panel"><div className="ws-table-message"><MonoIcon name="campaign" />
          <strong>Quản lý Camp</strong><span>Xem và quản lý chiến dịch quảng cáo trong CRM.</span>
          <Link className="ws-button ws-primary" href="/campaigns">Mở Quản lý Camp ↗</Link>
        </div></section>
      ) : unavailable ? (
        <section className="ws-table-panel"><div className="ws-table-message"><MonoIcon name="link" /><strong>Chưa có kết nối dữ liệu</strong>
          <span>Mục {titles[view]} chưa có API trong Workspace.</span></div></section>
      ) : (() => {
        const displayedRows = hasAccountFilters ? filteredAccounts.map((acc) => accountRow(acc, openSpendCapModal)) : rows;
        const hasAnyFilter = Boolean(
          viaId || status || accountType || currency !== "Mix" || search ||
          customerFilter !== "ALL" || cardFilter !== "ALL" || metricFilter !== "ALL" ||
          bmFilter || idListApplied.length > 0 || multiStatuses.length > 0
        );
        const clearAllFilters = () => {
          setViaId("");
          setStatus("");
          setAccountType("");
          setCurrency("Mix");
          setSearch("");
          setDebounced("");
          setCustomerFilter("ALL");
          setCardFilter("ALL");
          setMetricFilter("ALL");
          setBmFilter("");
          clearIdListFilter();
          setMultiStatuses([]);
          changePage(1);
        };
        return (
          <>
            {hasAccountFilters && (
              <div
                className="sticky top-0 z-20 mb-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-300 bg-white/95 px-3.5 py-2.5 text-xs shadow-sm backdrop-blur dark:border-slate-700 dark:bg-slate-900/95"
              >
                <div className="flex flex-wrap items-center gap-2">
                  {!isExt && (
                    <select
                      aria-label="Lọc khách hàng"
                      value={customerFilter}
                      onChange={(e) => setCustomerFilter(e.target.value as CustomerQuickFilter)}
                      className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-semibold dark:border-slate-700 dark:bg-slate-800"
                    >
                      <option value="ALL">Khách: Tất cả</option>
                      <option value="ASSIGNED">Đã gán khách</option>
                      <option value="UNASSIGNED">Chưa gán khách</option>
                    </select>
                  )}
                  <select
                    aria-label="Lọc thẻ"
                    value={cardFilter}
                    onChange={(e) => setCardFilter(e.target.value as CardQuickFilter)}
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-semibold dark:border-slate-700 dark:bg-slate-800"
                  >
                    <option value="ALL">Thẻ: Tất cả</option>
                    <option value="HAS_CARD">Đã gắn thẻ</option>
                    <option value="NO_CARD">Chưa gắn thẻ</option>
                  </select>
                  <select
                    aria-label="Lọc chi tiêu và limit"
                    value={metricFilter}
                    onChange={(e) => setMetricFilter(e.target.value as MetricQuickFilter)}
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-semibold dark:border-slate-700 dark:bg-slate-800"
                  >
                    <option value="ALL">Chi tiêu / Limit: Tất cả</option>
                    <option value="HAS_SPEND">Có chi tiêu &gt; 0</option>
                    <option value="HAS_BALANCE">Có số dư &gt; 0</option>
                    <option value="NOLIMIT">Nolimit (-1)</option>
                  </select>
                  {hasAnyFilter && (
                    <button
                      type="button"
                      onClick={clearAllFilters}
                      className="rounded-lg border border-rose-300 bg-rose-50 px-2.5 py-1.5 font-bold text-rose-700 hover:bg-rose-100 dark:border-rose-800 dark:bg-rose-950/50 dark:text-rose-300"
                    >
                      Xóa bộ lọc
                    </button>
                  )}
                </div>
                <span className="font-bold text-slate-600 tabular-nums dark:text-slate-300">
                  Khớp {filteredAccounts.length} / {accounts.length} TKQC
                </span>
              <div className="w-full grid gap-3 border-t border-slate-200 pt-2.5 md:grid-cols-3 dark:border-slate-700" data-testid="combined-filters">
                <div className="flex flex-col gap-1.5">
                  <label className="font-bold text-slate-700 dark:text-slate-200" htmlFor="adscheck-bm-filter">Lọc theo ID BM</label>
                  <div className="flex gap-1.5">
                    <input id="adscheck-bm-filter" value={bmFilter} inputMode="numeric" placeholder="ID BM (sở hữu hoặc client)"
                      onChange={(e) => setBmFilter(e.target.value.trim())}
                      className="min-w-0 flex-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 dark:border-slate-700 dark:bg-slate-800" />
                    <button type="button" disabled={!bmFilter} onClick={() => setBmFilter("")}
                      className="rounded-lg border border-slate-300 px-2.5 py-1.5 font-semibold disabled:opacity-40">Bỏ lọc</button>
                  </div>
                </div>
                <div className="flex flex-col gap-1.5">
                  <label className="font-bold text-slate-700 dark:text-slate-200" htmlFor="adscheck-idlist-filter">Lọc theo List ID tài khoản</label>
                  <textarea id="adscheck-idlist-filter" rows={3} value={idListText} onChange={(e) => setIdListText(e.target.value)}
                    placeholder="Nhập mỗi ID tài khoản quảng cáo một dòng"
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-mono dark:border-slate-700 dark:bg-slate-800" />
                  <div className="flex flex-wrap items-center gap-3">
                    <label className="inline-flex items-center gap-1.5"><input type="checkbox" role="switch" checked={idExclude} onChange={(e) => setIdExclude(e.target.checked)} /> Loại trừ</label>
                    <label className="inline-flex items-center gap-1.5"><input type="checkbox" role="switch" checked={idAutoSelect} onChange={(e) => setIdAutoSelect(e.target.checked)} /> Tự động tích chọn</label>
                    <button type="button" onClick={applyIdListFilter} className="rounded-lg bg-[#0754C3] px-3 py-1.5 font-bold text-white">Lọc</button>
                    <button type="button" onClick={clearIdListFilter} disabled={!idListText && !idListApplied.length}
                      className="rounded-lg border border-slate-300 px-2.5 py-1.5 font-semibold disabled:opacity-40">Bỏ lọc</button>
                  </div>
                  {idListApplied.length > 0 && (
                    <span className="text-[11px] text-slate-500">
                      {idExclude ? "Loại trừ" : "Chỉ giữ"} {idListApplied.length} ID{missingListIds.length ? ` · ${missingListIds.length} ID không có trong dữ liệu đã tải` : ""}
                    </span>
                  )}
                </div>
                <div className="flex flex-col gap-1.5">
                  <span className="font-bold text-slate-700 dark:text-slate-200">Lọc gộp trạng thái</span>
                  <div className="flex flex-wrap gap-x-3 gap-y-1">
                    {STATUS_GROUP_OPTIONS.map((opt) => (
                      <label key={opt.value} className="inline-flex items-center gap-1.5">
                        <input type="checkbox" checked={multiStatuses.includes(opt.value)}
                          onChange={(e) => setMultiStatuses((prev) => e.target.checked ? [...prev, opt.value] : prev.filter((v) => v !== opt.value))} />
                        {opt.label} ({statusCounts[opt.value]})
                      </label>
                    ))}
                  </div>
                  <div><button type="button" disabled={!multiStatuses.length} onClick={() => setMultiStatuses([])}
                    className="rounded-lg border border-slate-300 px-2.5 py-1.5 font-semibold disabled:opacity-40">Bỏ lọc</button></div>
                </div>
              </div>
              </div>
            )}
            <AssetTable key={view} audience="staff" rows={displayedRows} columns={columns} settings={isExt ? { ...settings, showSource: false } : settings} totals={totals} accountTable={hasAccountFilters}
              columnOrderStorageKey={hasAccountFilters ? "adsos.adscheck.columns.v2" : undefined}
              notes={notes} onSaveNote={saveNote} selected={selected} onSelect={setSelected}
              currency={hasAccountFilters ? currency : undefined} onCurrency={(next) => { setCurrency(next); changePage(1); }}
              onHideCurrency={() => updateSettings({ ...settings, hideCurrency: !settings.hideCurrency })}
              page={page} pages={Math.max(1, current?.data?.total_pages || 1)} onPage={changePage} busy={busy}
              emptyMessage={authorizedVias.length ? "Thử bỏ bớt bộ lọc hoặc làm mới dữ liệu." : "Cấp quyền Meta trong Dàn VIA rồi quét tài sản."} />
          </>
        );
      })()}
      {settingsOpen && (
        <SettingsModal
          audience="staff"
          settings={settings}
          onChange={updateSettings}
          onClose={() => setSettingsOpen(false)}
          engineMode={engineMode}
          onChangeEngineMode={switchEngineMode}
          securityTokens={securityTokens}
          onChangeSecurityTokens={setSecurityTokens}
          onReloadSecurityTokens={reloadSecurityTokens}
          reloadingSecurity={reloadingSecurity}
          extKey={extKey}
          onSaveExtKey={saveExtKeyFromSettings}
          staff={effectiveStaff}
        />
      )}
      <BridgeTokenModal open={bridgeTokenOpen} onClose={() => setBridgeTokenOpen(false)} />
      {spendCapTarget && (
        <Modal title={`Đặt giới hạn chi tiêu: ${spendCapTarget.name}`} onClose={() => { if (!savingSpendCap) setSpendCapTarget(null); }}>
          <MetaBillingLink accountId={spendCapTarget.act_id} />
          <form
            className="admin-form"
            onSubmit={async (e: FormEvent) => {
              e.preventDefault();
              if (!spendCapTarget || savingSpendCap) return;
              setSavingSpendCap(true);
              try {
                const raw = spendCapInput.trim();
                const val = raw === "" || Number(raw) <= 0 ? 0 : Number(raw);
                const bridge = getBridgeHandle();
                let msg = "Đã cập nhật giới hạn chi tiêu.";
                if (engineMode === "token" && bridge) {
                  const bRes = await bridge.updateSpendCap(
                    spendCapTarget.act_id,
                    val,
                    spendCapTarget.currency || "USD",
                    manualFbToken.trim() || undefined
                  );
                  if (!bRes.ok) throw new Error(bRes.error || "Không cập nhật được Spend Cap trên Meta.");
                  if (extScannedAccounts) {
                    setExtScannedAccounts(
                      extScannedAccounts.map((a) =>
                        a.act_id === spendCapTarget.act_id
                          ? { ...a, spend_cap: val }
                          : a
                      )
                    );
                  }
                  const headers: Record<string, string> = { "Content-Type": "application/json" };
                  if (extKey) headers["X-Extension-Key"] = extKey;
                  else {
                    const jwt = getSessionToken();
                    if (jwt) headers.Authorization = `Bearer ${jwt}`;
                  }
                  await apiFetch(`${API_BASE}/api/v1/adscheck/bridge-spend-cap`, {
                    method: "POST",
                    headers,
                    body: JSON.stringify({
                      act_id: spendCapTarget.act_id,
                      spend_cap: val,
                      update_on_meta: false,
                      source_mode: "token",
                    }),
                  }).catch(() => {});
                } else if (isExt && extKey) {
                  const res = await apiFetch(`${API_BASE}/api/v1/adscheck/accounts/${encodeURIComponent(spendCapTarget.act_id)}/spend-cap`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json", "X-Extension-Key": extKey },
                    body: JSON.stringify({
                      spend_cap: val,
                      source_mode: engineMode,
                      access_token: engineMode === "token" ? manualFbToken.trim() || null : null,
                    }),
                  });
                  const data = await res.json().catch(() => ({}));
                  if (!res.ok) throw new Error(data.detail || "Không cập nhật được giới hạn chi tiêu.");
                  msg = data.message || msg;
                } else {
                  await postJson(
                    `/adscheck/accounts/${spendCapTarget.act_id.replace(/^act_/, "")}/settings?via_id=${spendCapTarget.via_profile_id}`,
                    { spend_cap: raw || "0", confirm: true }
                  );
                }
                setSpendCapTarget(null);
                reportAction(msg, true);
                refresh();
              } catch (err) {
                reportAction(err instanceof Error ? err.message : "Không cập nhật được giới hạn chi tiêu.", false);
              } finally {
                setSavingSpendCap(false);
              }
            }}
          >
            <p className="m-0 text-xs text-slate-600">
              TKQC: <code>{spendCapTarget.act_id}</code> · Tiền tệ: <strong>{spendCapTarget.currency || "USD"}</strong>
            </p>
            <label>
              Số tiền giới hạn mới (nhập 0 hoặc để trống để gỡ giới hạn)
              <input
                type="number"
                min="0"
                step="any"
                value={spendCapInput}
                onChange={(e) => setSpendCapInput(e.target.value)}
                placeholder={`VD: 1000 (${spendCapTarget.currency || "USD"})`}
              />
            </label>
            <div className="form-footer">
              <button type="button" className="btn" disabled={savingSpendCap} onClick={() => setSpendCapTarget(null)}>
                Hủy
              </button>
              <button type="submit" className="btn primary" disabled={savingSpendCap}>
                {savingSpendCap ? "Đang cập nhật…" : "Lưu giới hạn"}
              </button>
            </div>
          </form>
        </Modal>
      )}
    </WorkspaceShell>
  );
}
