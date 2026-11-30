"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { WorkspaceShell } from "../../components/workspace/WorkspaceShell";
import { AssetTable } from "../../components/workspace/AssetTable";
import { ActionDrawer, type WorkspaceAction } from "../../components/workspace/ActionDrawer";
import { SettingsModal } from "../../components/workspace/SettingsModal";
import { defaultWorkspaceSettings, type CurrencyFilter, type WorkspaceSettings, type WorkspaceView } from "../../components/workspace/types";
import { MonoIcon } from "../../components/mono-icon";
import { csvCell, moneyText } from "../../lib/admin-utils.mjs";
import { getAdsCheckData, getAdsCheckPixels, getVias, scanVia, type AdsCheckResponse, type PixelItem, type ScanResult,
  type SyncedBM, type SyncedPageItem, type ViaProfile } from "../../lib/api";
import { AccountFeeAction, ImportViaAction, ShareAccountsAction } from "./AdsCheckActions";
import { accountColumns, accountRow, accountStatus, bmColumns, bmRow, fmtDate, pageColumns, pageRow, pixelColumns,
  pixelRow, roleNames, scanLabel, viaColumns, viaRow, type Account, type CheckSummary, type ScanRow } from "./assets";

const titles: Record<WorkspaceView, string> = {
  home: "Tổng quan tài sản", vias: "Hồ sơ VIA", accounts: "Tài khoản quảng cáo", pixels: "Pixel",
  bm: "Business Manager", pages: "Danh sách Fanpage", "page-content": "Bài viết Fanpage",
  groups: "Danh sách nhóm", "group-content": "Bài viết nhóm",
};

const apiTabs = { home: "accounts", accounts: "accounts", bm: "group", pages: "page" } as const;
const number = new Intl.NumberFormat("vi-VN");
const errorText = (exception: unknown, fallback: string) => exception instanceof Error ? exception.message : fallback;

function userStorageKey() {
  try {
    const user = JSON.parse(localStorage.getItem("adsos_auth_user") || "null");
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

export default function AdsCheckPage() {
  const [view, setView] = useState<WorkspaceView>("accounts");
  const [storageKey] = useState(userStorageKey);
  const [settings, setSettings] = useState(() => initialSettings(storageKey));
  const [notes, setNotes] = useState(() => initialNotes(storageKey));
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [list, setList] = useState<AssetResponse | null>(null);
  const [viaList, setViaList] = useState<{ items: ViaProfile[]; error?: string } | null>(null);
  const [viaId, setViaId] = useState(incomingVia);
  const [status, setStatus] = useState("");
  const [accountType, setAccountType] = useState("");
  const [currency, setCurrency] = useState<CurrencyFilter>("Mix");
  const [search, setSearch] = useState("");
  const [debounced, setDebounced] = useState("");
  const [page, setPage] = useState(1);
  const [revision, setRevision] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [notice, setNotice] = useState<{ message: string; success: boolean } | null>(null);
  const [scanTarget, setScanTarget] = useState("current");
  const [scanRows, setScanRows] = useState<ScanRow[]>([]);
  const [scanning, setScanning] = useState(false);
  const [exporting, setExporting] = useState(false);

  const hasAccountFilters = view === "accounts";
  const viaItems = viaList?.items || [];
  const authorizedVias = viaItems.filter((via) => via.token_status === "ACTIVE");
  const apiTab = view in apiTabs ? apiTabs[view as keyof typeof apiTabs] : null;
  const hasList = Boolean(apiTab || view === "pixels" || view === "vias");
  const unavailable = !hasList;
  const requestKey = JSON.stringify([view, viaId, debounced, status, accountType, currency, page, settings.pageSize]);
  const current = list?.key === requestKey ? list : null;
  const busy = view === "vias" ? viaList === null : hasList && current === null;

  useEffect(() => {
    let active = true;
    getVias()
      .then((response) => { if (active) setViaList({ items: response.vias || [] }); })
      .catch((exception) => {
        if (active) setViaList((previous) => ({ items: previous?.items || [], error: errorText(exception, "Không tải được danh sách VIA.") }));
      });
    return () => { active = false; };
  }, [revision]);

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
  const accounts = view === "accounts" ? items as Account[] : [];
  const selectedAccounts = accounts.filter((item) => selected.has(`account:${item.id}`));
  const scopedVias = viaItems.filter((via) => (!viaId || String(via.id) === viaId) &&
    `${via.profile_name || ""} ${via.uid} ${via.meta_user_name || ""}`.toLocaleLowerCase("vi").includes(debounced.toLocaleLowerCase("vi")),
  );
  const scansByVia = new Map(scanRows.map((row) => [row.via.id, row]));
  const rows = view === "vias" ? scopedVias.map((via) => viaRow(via, scansByVia.get(via.id)))
    : view === "accounts" ? accounts.map(accountRow)
      : view === "bm" ? (items as SyncedBM[]).map(bmRow)
        : view === "pages" ? (items as SyncedPageItem[]).map(pageRow) : (current?.pixels || []).map(pixelRow);
  const columns = view === "vias" ? viaColumns : view === "accounts" ? accountColumns
    : view === "bm" ? bmColumns : view === "pages" ? pageColumns : pixelColumns;
  const pickedRows = rows.filter((row) => selected.has(row.key));
  const selectedBm = view === "bm" && pickedRows.length === 1 ? pickedRows[0].id : undefined;
  const sameBm = selectedAccounts.length && selectedAccounts.every((account) => account.bm_id === selectedAccounts[0].bm_id) ? selectedAccounts[0].bm_id : null;
  const spendByCurrency = summary ? Object.fromEntries(Object.entries(summary.currency_breakdown ?? {}).map(([key, amount]) => [key, amount.total_spend])) : undefined;
  const totals = {
    count: current?.data?.total_count ?? rows.length,
    live: (view === "accounts" ? summary?.live_count : undefined) ?? rows.filter((row) => row.status.tone === "live").length,
    die: (view === "accounts" ? summary?.die_count : undefined) ?? rows.filter((row) => row.status.tone === "die").length,
    spendByCurrency: view === "accounts" ? spendByCurrency : undefined,
  };

  const scanTargets = scanTarget === "all" ? authorizedVias : scanTarget === "current"
    ? authorizedVias.filter((via) => view === "vias" && pickedRows.length ? selected.has(`via:${via.id}`) : !viaId || String(via.id) === viaId)
    : authorizedVias.filter((via) => String(via.id) === scanTarget);

  async function runScan() {
    if (!scanTargets.length || scanning) return;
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
    setNotice({ message: `Đã quét ${results.length - failed}/${results.length} VIA${failed ? `. Có ${failed} VIA lỗi. Xem tiến trình trong Tiện ích.` : "."}`, success: failed === 0 });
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
    ...(view === "vias" ? [{ id: "import", label: "Nhập hồ sơ VIA", description: "Thêm hồ sơ theo UID để cấp quyền Meta.", icon: "upload" as const,
      staffOnly: true, content: <ImportViaAction report={reportAction} /> }] : []),
    ...(view === "accounts" ? [{ id: "fee", label: "Phí dịch vụ", description: "Cập nhật phí riêng của tài khoản được chọn.", icon: "settings" as const,
      staffOnly: true, content: <AccountFeeAction account={selectedAccounts.length === 1 ? selectedAccounts[0] : undefined} report={reportAction} /> }] : []),
    ...(view === "accounts" || view === "bm" ? [{ id: "share", label: "Chia sẻ BM và TKQC", description: "Xếp lệnh cấp quyền cho người nhận.", icon: "business" as const,
      staffOnly: true, content: <ShareAccountsAction bmId={selectedBm || sameBm || undefined} selectedAccounts={view === "accounts" ? pickedRows : []} report={reportAction} /> }] : []),
    { id: "export", label: "Xuất CSV", description: "Tải danh sách tài khoản quảng cáo.", icon: "export", staffOnly: true,
      content: <div className="ws-action-form">
        <button type="button" className="ws-button" onClick={() => void exportCsv(false)} disabled={exporting}>{exporting ? "Đang xuất…" : "Xuất theo bộ lọc"}</button>
        {view === "accounts" && <button type="button" className="ws-button" onClick={() => void exportCsv(true)} disabled={exporting || !selectedAccounts.length}>Xuất {selectedAccounts.length} TKQC đã chọn</button>}
      </div> },
  ];

  const displayError = current?.error || viaList?.error;
  return (
    <WorkspaceShell audience="staff" view={view} onNavigate={navigate} onSettings={() => setSettingsOpen(true)}
      drawer={<ActionDrawer audience="staff" actions={actions} />}>
      <div className="ws-title"><div><h1>{titles[view]}</h1>{view === "home" && <p>Tài sản Meta đã đồng bộ và hồ sơ đã cấp quyền.</p>}</div>
        {!unavailable && <button type="button" className="ws-button" onClick={refresh}><MonoIcon name="refresh" /> Làm mới</button>}
      </div>

      {!unavailable && <div className="ws-toolbar">
        <select value={viaId} onChange={(event) => { setViaId(event.target.value); changePage(1); }} aria-label="Lọc theo VIA">
          <option value="">Tất cả VIA</option>
          {viaId && !viaItems.some((via) => String(via.id) === viaId) && <option value={viaId}>VIA #{viaId}</option>}
          {viaItems.map((via) => <option key={via.id} value={via.id}>{via.profile_name || via.uid}</option>)}
        </select>
        {hasAccountFilters && <>
          <select value={status} onChange={(event) => { setStatus(event.target.value); changePage(1); }} aria-label="Lọc trạng thái">
            <option value="">Mọi trạng thái</option><option value="LIVE">Hoạt động</option><option value="DIE">Vô hiệu hóa</option>
            <option value="UNSETTLED">Nợ / Chưa thanh toán</option><option value="IN_REVIEW">Đang xét duyệt</option>
          </select>
          <select value={accountType} onChange={(event) => { setAccountType(event.target.value); changePage(1); }} aria-label="Lọc loại tài khoản">
            <option value="">Cá nhân &amp; BM</option><option value="PERSONAL">Cá nhân</option><option value="BM">Thuộc BM</option>
          </select>
        </>}
        {view !== "home" && <label className="ws-search"><MonoIcon name="search" />
          <input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Tìm theo tên hoặc ID…" aria-label="Tìm tài sản" />
        </label>}
      </div>}

      {(displayError || (notice && (!notice.success || settings.notifications))) && <div className="ws-banners">
        {displayError && <p className="ws-banner" role="alert">{displayError}</p>}
        {notice && (!notice.success || settings.notifications) && <p className="ws-banner" role={notice.success ? "status" : "alert"}>{notice.message}</p>}
      </div>}

      {view === "home" ? <div className="ws-home-grid" aria-busy={busy}>
        <button type="button" className="ws-home-card" onClick={() => navigate("accounts")}><span>Tài khoản quảng cáo</span>
          <strong className="ws-numeric">{summary ? number.format(summary.total_accounts_count) : "—"}</strong>
          <small>{summary?.label || "Dữ liệu Meta"}</small>
        </button>
        <button type="button" className="ws-home-card" onClick={() => navigate("vias")}><span>VIA đã cấp quyền</span>
          <strong className="ws-numeric">{number.format(authorizedVias.length)}</strong><small>Hồ sơ kết nối Meta</small></button>
        <button type="button" className="ws-home-card" onClick={() => navigate("accounts")}><span>Chi tiêu đã đồng bộ</span>
          <strong className="ws-numeric">{settings.hideCurrency ? "••••" : summary ? moneyText(summary.total_spend, summary.primary_currency) : "—"}</strong>
          <small>{summary?.primary_currency || "Theo loại tiền của tài khoản"}</small></button>
        <button type="button" className="ws-home-card" onClick={() => navigate("accounts")}><span>Tổng số dư</span>
          <strong className="ws-numeric">{settings.hideCurrency ? "••••" : summary ? moneyText(summary.total_balance, summary.primary_currency) : "—"}</strong>
          <small>{summary?.primary_currency || "Theo loại tiền của tài khoản"}</small></button>
        <button type="button" className="ws-home-card" onClick={() => navigate("accounts")}><span>Tổng limit/ngày</span>
          <strong className="ws-numeric">{settings.hideCurrency ? "••••" : summary ? moneyText(summary.total_limit, summary.primary_currency) : "—"}</strong>
          <small>{summary?.primary_currency || "Theo loại tiền của tài khoản"}</small></button>
      </div> : unavailable ? (
        <section className="ws-table-panel"><div className="ws-table-message"><MonoIcon name="link" /><strong>Chưa có kết nối dữ liệu</strong>
          <span>Mục {titles[view]} chưa có API trong Workspace.</span></div></section>
      ) : (
        <AssetTable key={view} audience="staff" rows={rows} columns={columns} settings={settings} totals={totals}
          notes={notes} onSaveNote={saveNote} selected={selected} onSelect={setSelected}
          currency={hasAccountFilters ? currency : undefined} onCurrency={(next) => { setCurrency(next); changePage(1); }}
          onHideCurrency={() => updateSettings({ ...settings, hideCurrency: !settings.hideCurrency })}
          page={page} pages={Math.max(1, current?.data?.total_pages || 1)} onPage={changePage} busy={busy}
          emptyMessage={authorizedVias.length ? "Thử bỏ bớt bộ lọc hoặc làm mới dữ liệu." : "Cấp quyền Meta trong Dàn VIA rồi quét tài sản."} />
      )}
      {settingsOpen && <SettingsModal audience="staff" settings={settings} onChange={updateSettings} onClose={() => setSettingsOpen(false)} />}
    </WorkspaceShell>
  );
}
