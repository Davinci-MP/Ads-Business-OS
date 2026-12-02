"use client";

import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Modal } from "../admin-ui";
import { MetaBillingLink } from "../MetaBillingLink";
import { MonoIcon } from "../mono-icon";
import { deleteJson, fetchJson, getVias, postJson, type ViaProfile } from "../../lib/api";
import { moneyText } from "../../lib/admin-utils.mjs";
import { WorkspaceShell } from "./WorkspaceShell";
import type { WorkspaceIdentity, WorkspaceView } from "./types";

type Row = {
  id: string; name?: string; account_id?: string; account_status?: number | string; currency?: string;
  user_tasks?: string[]; business?: { id: string; name: string }; status?: string; daily_budget?: string;
  objective?: string; campaign_id?: string; date_start?: string; account_currency?: string; spend?: string;
  impressions?: string; clicks?: string; email?: string; role?: string; retailer_id?: string;
  message?: string; created_time?: string; permalink_url?: string; reactions?: { summary?: { total_count?: number } };
  comments?: { summary?: { total_count?: number } }; tasks?: string[]; username?: string; followers_count?: number;
  picture?: { data?: { url?: string } };
};
type Page = { items: Row[]; next: string | null };
type Counts = { total: number; successful: number; success_rate: string | null };
type Health = Counts & { window_days: number; version: string; marketing: Counts & { target_met: boolean; recent: Counts };
  writes_enabled: boolean; last_error: { operation: string; http_status: number | null; meta_code: number | null; at: string } | null };
type Column = { title: string; render: (row: Row) => ReactNode };

const subjects = {
  accounts: "Tài khoản quảng cáo", campaigns: "Chiến dịch", adsets: "Nhóm quảng cáo", insights: "Insights hôm qua",
  "assigned-users": "Người dùng được cấp quyền", businesses: "Business Manager", "owned-accounts": "TKQC thuộc BM",
  members: "Thành viên BM", catalogs: "Danh mục sản phẩm", products: "Sản phẩm", pages: "Trang Facebook", posts: "Bài viết và tương tác",
} as const;
type Subject = keyof typeof subjects;
const statusText = (row: Row) => String(row.account_status) === "1" ? "Hoạt động" : row.account_status ? `Trạng thái ${row.account_status}` : "Chưa rõ";
const columns: Record<Subject, Column[]> = {
  accounts: [{ title: "Trạng thái", render: statusText }, { title: "Tiền tệ", render: (row) => row.currency }],
  "owned-accounts": [{ title: "Trạng thái", render: statusText }, { title: "Tiền tệ", render: (row) => row.currency }],
  businesses: [], catalogs: [], pages: [],
  campaigns: [{ title: "Trạng thái", render: (row) => row.status }, { title: "Mục tiêu", render: (row) => row.objective }],
  adsets: [{ title: "Chiến dịch", render: (row) => row.campaign_id }, { title: "Trạng thái", render: (row) => row.status }],
  insights: [
    { title: "Chi tiêu", render: (row) => row.spend != null && row.account_currency ? moneyText(row.spend, row.account_currency) : "—" },
    { title: "Hiển thị", render: (row) => row.impressions }, { title: "Lượt nhấp", render: (row) => row.clicks },
  ],
  "assigned-users": [{ title: "Quyền", render: (row) => row.tasks?.join(", ") }],
  members: [{ title: "Email", render: (row) => row.email }, { title: "Vai trò", render: (row) => row.role }],
  products: [{ title: "Mã sản phẩm", render: (row) => row.retailer_id }],
  posts: [
    { title: "Nội dung", render: (row) => <span className="ws-review-post">{row.message || "Bài viết không có văn bản"}</span> },
    { title: "Ngày đăng", render: (row) => row.created_time?.slice(0, 10) },
    { title: "Cảm xúc", render: (row) => row.reactions?.summary?.total_count },
    { title: "Bình luận", render: (row) => row.comments?.summary?.total_count },
  ],
};

function reviewError(error: unknown) {
  return error instanceof Error ? error.message : "Không tải được dữ liệu Meta.";
}

function useReviewData<T>(path: string | null, revision = 0) {
  const key = path && `${revision}:${path}`;
  const [result, setResult] = useState<{ key: string; data?: T; error?: string } | null>(null);
  useEffect(() => {
    if (!path || !key) return;
    const controller = new AbortController();
    void fetchJson<T>(path, { signal: controller.signal }).then(
      (data) => { if (!controller.signal.aborted) setResult({ key, data }); },
      (error: unknown) => { if (!controller.signal.aborted) setResult({ key, error: reviewError(error) }); },
    );
    return () => controller.abort();
  }, [key, path]);
  return { data: result?.key === key ? result?.data : undefined, error: result?.key === key ? result?.error : undefined,
    busy: !!path && result?.key !== key };
}

function ReviewList({ subject, path, revision, onSelect, selected, additionalColumn }: {
  subject: Subject; path: string; revision: number; onSelect?: (row: Row) => void; selected?: string; additionalColumn?: Column;
}) {
  const [stack, setStack] = useState<string[]>([]);
  const [attempt, setAttempt] = useState(0);
  const cursor = stack.at(-1);
  const data = useReviewData<Page>(path + (cursor ? `&after=${encodeURIComponent(cursor)}` : ""), revision + attempt);
  const fields = additionalColumn ? [...columns[subject], additionalColumn] : columns[subject];
  return <section className="ws-review-card" aria-busy={data.busy}>
    <header><h2>{subjects[subject]}</h2><button className="ws-button" type="button" onClick={() => setAttempt((value) => value + 1)}><MonoIcon name="refresh" /> Tải lại</button></header>
    {data.error && <p className="ws-banner" role="alert">{data.error}</p>}
    {data.busy && <p role="status">Đang tải dữ liệu từ Meta…</p>}
    {data.data && (data.data.items.length ? <div className="ws-review-table"><table>
      <thead><tr><th scope="col">{subject === "insights" ? "Ngày" : "Tên / ID"}</th>{fields.map((field) => <th key={field.title} scope="col">{field.title}</th>)}</tr></thead>
      <tbody>{data.data.items.map((row, index) => <tr key={row.id ?? row.date_start ?? index} data-selected={selected === row.id}>
        <td>{onSelect ? <button type="button" className="ws-review-select" aria-pressed={selected === row.id} onClick={() => onSelect(row)}>{row.name || row.id?.replace(/^act_/, "")}</button>
          : <strong>{row.name || row.date_start || row.id?.replace(/^act_/, "")}</strong>}
          {!!row.name && <small>{row.id?.replace(/^act_/, "")}</small>}
        </td>
        {fields.map((field) => <td key={field.title}>{field.render(row) ?? "—"}</td>)}
      </tr>)}</tbody>
    </table></div> : <p>Meta chưa trả dữ liệu cho mục này.</p>)}
    {(data.data?.next || stack.length > 0) && <footer>
      <button className="ws-button" type="button" disabled={data.busy || !stack.length} onClick={() => setStack((value) => value.slice(0, -1))}>Trang trước</button>
      <button className="ws-button" type="button" disabled={data.busy || !data.data?.next} onClick={() => { if (data.data?.next) setStack([...stack, data.data.next]); }}>Trang sau</button>
    </footer>}
  </section>;
}

const objectiveOptions = {
  OUTCOME_AWARENESS: "Nhận biết", OUTCOME_TRAFFIC: "Lưu lượng truy cập", OUTCOME_ENGAGEMENT: "Tương tác",
  OUTCOME_LEADS: "Khách hàng tiềm năng", OUTCOME_APP_PROMOTION: "Quảng bá ứng dụng", OUTCOME_SALES: "Doanh số",
};
const categoryOptions = {
  CREDIT: "Tín dụng", EMPLOYMENT: "Việc làm", HOUSING: "Nhà ở",
  ISSUES_ELECTIONS_POLITICS: "Vấn đề xã hội, bầu cử, chính trị", FINANCIAL_PRODUCTS_SERVICES: "Sản phẩm và dịch vụ tài chính",
};

function WriteForm({ title, disabled, children, onSave }: {
  title: string; disabled: boolean; children: ReactNode; onSave: (values: FormData) => Promise<unknown>;
}) {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ error: boolean; text: string } | null>(null);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || disabled) return;
    setBusy(true);
    const values = new FormData(event.currentTarget);
    setResult(null);
    try {
      await onSave(values);
      setResult({ error: false, text: "Meta đã xác nhận thao tác." });
    } catch (error) { setResult({ error: true, text: reviewError(error) }); }
    finally { setBusy(false); }
  }
  return <form onSubmit={(event) => void submit(event)}>
    <h3>{title}</h3>
    <fieldset disabled={disabled || busy}>
      {children}
      <label className="ws-check-label"><input type="checkbox" name="confirm" required /> Tôi xác nhận gửi thay đổi tới Meta.</label>
      <button className="ws-button ws-primary" type="submit">{busy ? "Đang gửi…" : "Xác nhận"}</button>
    </fieldset>
    {result && <p className="ws-banner" role={result.error ? "alert" : "status"}>{result.text}</p>}
  </form>;
}

const base = "/meta-review";
const withVia = (path: string, via: string) => `${base}${path}?via_id=${encodeURIComponent(via)}`;
const amountInput = (name: string, label: string, required = false) => <label>{label}
  <input type="number" name={name} min="0" step="any" required={required} inputMode="decimal" />
</label>;

function reviewBudget(value: string | undefined, currency: string | undefined) {
  if (!value || !/^\d+$/.test(value)) return undefined;
  if (currency === "VND") return value;
  if (currency === "USD") {
    const cents = value.padStart(3, "0");
    return `${cents.slice(0, -2)}.${cents.slice(-2)}`;
  }
  return undefined;
}

function AccountModules({ via, account, writes, onWrite }: { via: string; account: Row; writes: boolean; onWrite: () => void }) {
  const [mode, setMode] = useState<"insights" | "campaigns" | "adsets" | "assigned-users" | "account" | null>(null);
  const [campaign, setCampaign] = useState<Row | null>(null);
  const [assigned, setAssigned] = useState<Row | null>(null);
  const [member, setMember] = useState<Row | null>(null);
  const [revision, setRevision] = useState(0);
  const accountId = account.account_id || account.id.replace(/^act_/, "");
  const edge = `/accounts/${accountId}`;
  const currency = account.currency ?? "tiền tệ TKQC";
  const manage = account.user_tasks?.includes("MANAGE");
  const advertise = manage || account.user_tasks?.includes("ADVERTISE");
  const makesBudgetChanges = writes && !!advertise && ["VND", "USD"].includes(currency);
  const valid = String(account.account_status) === "1" && !!account.user_tasks?.some((task) => ["MANAGE", "ADVERTISE", "ANALYZE", "AA_ANALYZE"].includes(task));
  async function send(suffix: string, payload: object) {
    const result = await postJson(withVia(edge + suffix, via), { ...payload, confirm: true });
    setRevision((value) => value + 1);
    return result;
  }
  return <>
    <section className="ws-review-card">
      <h2>{account.name || account.id.replace(/^act_/, "")} · {currency}</h2>
      <MetaBillingLink accountId={account.account_id || account.id} />
      <a className="ws-button" href="/ads/create">Bản nháp / Đối tượng chiến dịch ↗</a>
      {!valid && <p role="status">TKQC không hoạt động hoặc chưa xác nhận quyền. Đã bỏ qua các truy vấn chi tiết.</p>}
      <div className="ws-review-actions">
        {(["insights", "campaigns", "adsets", "account", "assigned-users"] as const).map((name) =>
          <button className="ws-button" key={name} type="button" disabled={!valid} aria-pressed={mode === name}
            onClick={() => setMode(name)}>{name === "account" ? "Đổi tên / Spend Cap" : subjects[name]}</button>)}
      </div>
      {!writes && <small>Máy chủ chạy ở chế độ chỉ đọc Meta.</small>}
    </section>
    {valid && mode && mode !== "account" && <ReviewList key={mode} subject={mode} path={withVia(`${edge}/${mode}`, via)} revision={revision}
      selected={mode === "campaigns" ? campaign?.id : mode === "assigned-users" ? assigned?.id : undefined}
      additionalColumn={mode === "campaigns" || mode === "adsets" ? { title: "Ngân sách ngày", render: (row) => {
        const amount = reviewBudget(row.daily_budget, account.currency);
        return amount && account.currency ? moneyText(amount, account.currency) : "—";
      } } : undefined}
      onSelect={mode === "campaigns" ? setCampaign : mode === "assigned-users" ? setAssigned : undefined} />}
    {valid && mode === "campaigns" && <section className="ws-review-card ws-review-forms">
      <WriteForm title="Tạo chiến dịch ở trạng thái PAUSED" disabled={!makesBudgetChanges} onSave={(values) => send("/campaigns", {
        name: values.get("name"), objective: values.get("objective"), daily_budget: values.get("daily_budget"),
        special_ad_categories: values.getAll("special_ad_categories").filter(Boolean),
        special_ad_category_country: String(values.get("special_ad_category_country") || "").split(",").map((country) => country.trim().toUpperCase()).filter(Boolean),
      })}>
        <label>Tên chiến dịch<input name="name" required maxLength={255} /></label>
        <label>Mục tiêu<select name="objective">{Object.entries(objectiveOptions).map(([key, label]) => <option value={key} key={key}>{label}</option>)}</select></label>
        {amountInput("daily_budget", `Ngân sách ngày (${currency})`, true)}
        <label>Danh mục quảng cáo đặc biệt<select name="special_ad_categories" multiple size={4}>{Object.entries(categoryOptions).map(([key, label]) => <option value={key} key={key}>{label}</option>)}</select></label>
        <label>Quốc gia cho danh mục đặc biệt<input name="special_ad_category_country" placeholder="VD: VN, US" maxLength={200} /></label>
      </WriteForm>
      {campaign && <WriteForm key={campaign.id} title={`Chỉnh chiến dịch · ${campaign.name || campaign.id}`} disabled={!writes || !advertise}
        onSave={(values) => send(`/campaigns/${campaign.id}`, {
          status: values.get("status") || undefined, daily_budget: values.get("daily_budget") || undefined,
        })}>
        <label>Trạng thái<select name="status"><option value="">Giữ nguyên</option><option value="ACTIVE">Bật</option><option value="PAUSED">Tạm dừng</option></select></label>
        {amountInput("daily_budget", `Ngân sách ngày mới (${currency})`)}
        {reviewBudget(campaign.daily_budget, account.currency) && <small>Ngân sách hiện tại: {reviewBudget(campaign.daily_budget, account.currency)} {currency}</small>}
      </WriteForm>}
    </section>}
    {valid && mode === "account" && <section className="ws-review-card ws-review-forms">
      <WriteForm title="Đổi tên TKQC" disabled={!writes || !manage} onSave={async (values) => { await send("", { name: values.get("name") }); onWrite(); }}>
        <label>Tên mới<input name="name" maxLength={255} required defaultValue={account.name} /></label>
      </WriteForm>
      <WriteForm title="Đặt Spend Cap" disabled={!writes || !manage} onSave={(values) => send("", { spend_cap: values.get("spend_cap") })}>
        {amountInput("spend_cap", `Spend Cap (${currency})`, true)}<small>Nhập 0 để bỏ giới hạn chi tiêu.</small>
      </WriteForm>
    </section>}
    {valid && mode === "assigned-users" && account.business && <>
      <ReviewList subject="members" path={withVia(`/businesses/${account.business.id}/members`, via)} revision={0} onSelect={setMember} selected={member?.id} />
      <section className="ws-review-card ws-review-forms">
        <WriteForm key={member?.id} title={member ? `Cấp quyền cho ${member.name || member.id}` : "Chọn thành viên BM để cấp quyền"} disabled={!writes || !manage || !member}
          onSave={(values) => send("/assigned-users", { user_id: member?.id, tasks: values.getAll("tasks") })}>
          {["ANALYZE", "ADVERTISE", "MANAGE"].map((task) => <label className="ws-check-label" key={task}><input name="tasks" type="checkbox" value={task} /> {task}</label>)}
        </WriteForm>
        <WriteForm key={assigned?.id} title={assigned ? `Gỡ quyền của ${assigned.name || assigned.id}` : "Chọn người dùng đã được cấp quyền"} disabled={!writes || !manage || !assigned}
          onSave={async () => {
            await deleteJson(`${withVia(`${edge}/assigned-users/${assigned?.id}`, via)}&confirm=true`);
            setRevision((value) => value + 1);
          }}><p>Gỡ quyền của người dùng trên TKQC này.</p></WriteForm>
      </section>
    </>}
  </>;
}

function BusinessModules({ via, business }: { via: string; business: Row }) {
  const [mode, setMode] = useState<"owned-accounts" | "members" | "catalogs" | null>(null);
  const [catalog, setCatalog] = useState<Row | null>(null);
  return <>
    <section className="ws-review-card">
      <h2>{business.name || business.id}</h2><div className="ws-review-actions">
        {(["owned-accounts", "members", "catalogs"] as const).map((name) => <button key={name} className="ws-button" type="button"
          aria-pressed={mode === name} onClick={() => { setMode(name); setCatalog(null); }}>{subjects[name]}</button>)}
      </div>
    </section>
    {mode && <ReviewList key={mode} subject={mode} path={withVia(`/businesses/${business.id}/${mode}`, via)} revision={0}
      onSelect={mode === "catalogs" ? setCatalog : undefined} selected={catalog?.id} />}
    {catalog && <ReviewList key={catalog.id} subject="products" path={withVia(`/catalogs/${catalog.id}/products`, via)} revision={0} />}
  </>;
}

function PageModules({ via }: { via: string }) {
  const [page, setPage] = useState<Row | null>(null);
  const [instagramPage, setInstagramPage] = useState<string | null>(null);
  const [posts, setPosts] = useState(false);
  const [revision, setRevision] = useState(0);
  const instagram = useReviewData<{ account: Row | null }>(instagramPage ? withVia(`/pages/${instagramPage}/instagram`, via) : null, revision);
  return <>
    <ReviewList subject="pages" path={withVia("/assets/pages", via)} revision={0} selected={page?.id}
      onSelect={(row) => { setPage(row); setPosts(false); }}
      additionalColumn={{ title: "Instagram liên kết", render: (row) => <>
        {instagramPage === row.id && instagram.data ? (instagram.data.account ? `@${instagram.data.account.username} · ${instagram.data.account.followers_count ?? "—"} người theo dõi` : "Chưa liên kết") :
          <button className="ws-button" type="button" disabled={instagramPage === row.id && instagram.busy}
            onClick={() => { setInstagramPage(row.id); setPage(row); setPosts(false); setRevision((value) => value + 1); }}>Xem Instagram</button>}
      </> }} />
    {instagram.error && <p className="ws-banner" role="alert">{instagram.error}</p>}
    {page && <section className="ws-review-card"><h2>{page.name || page.id}</h2>
      <button className="ws-button" type="button" onClick={() => setPosts(true)}>Xem bài viết và tương tác</button>
    </section>}
    {page && posts && <ReviewList key={page.id} subject="posts" path={withVia(`/pages/${page.id}/posts`, via)} revision={0} />}
  </>;
}

export function MetaReviewWorkspace({ staff, initialVia, onExit, oauthResult }: {
  staff: WorkspaceIdentity; initialVia: string; onExit?: () => void; oauthResult?: string;
}) {
  const [view, setView] = useState<WorkspaceView>("home");
  const [via, setVia] = useState(initialVia);
  const [vias, setVias] = useState<ViaProfile[]>([]);
  const [selected, setSelected] = useState<Row | null>(null);
  const [revision, setRevision] = useState(0);
  const [profileOpen, setProfileOpen] = useState(false);
  const [profileRevision, setProfileRevision] = useState(0);
  const [healthOpen, setHealthOpen] = useState(false);
  const [healthRevision, setHealthRevision] = useState(0);
  const [notice, setNotice] = useState(oauthResult || "");
  const health = useReviewData<Health>(`${base}/health`, healthRevision);
  const connection = useReviewData<{ connected: boolean }>(via ? withVia("/connection", via) : null);
  const profile = useReviewData<Row>(profileOpen && via && connection.data?.connected ? withVia("/profile", via) : null, profileRevision);
  const activeVia = vias.find((row) => String(row.id) === via);

  useEffect(() => {
    let active = true;
    void getVias().then((result) => { if (active) setVias(result.vias); },
      (error: unknown) => { if (active) setNotice(reviewError(error)); });
    return () => { active = false; };
  }, []);

  async function login() {
    setNotice("");
    try {
      const result = await fetchJson<{ authorization_url: string }>(`/oauth/facebook/review-login?via_id=${encodeURIComponent(via)}`);
      window.location.assign(result.authorization_url);
    } catch (error) { setNotice(reviewError(error)); }
  }

  function changeView(next: WorkspaceView) {
    if (view === next) return;
    setView(next);
    setSelected(null);
    setProfileOpen(false);
  }

  function showHealth() {
    setHealthOpen(true);
    setHealthRevision((value) => value + 1);
  }

  return <WorkspaceShell audience="staff" officialReview view={view} onNavigate={changeView} onSettings={showHealth} onReview={onExit}
    staff={staff} profile={{ name: activeVia?.profile_name || "Meta OAuth", detail: activeVia?.uid || "Chọn hồ sơ", active: connection.data?.connected }}>
    <div className="ws-review">
      <section className="ws-review-card">
        <header><div><h1>Meta App Review · Graph API v26.0</h1><small>Hồ sơ và tài sản do người dùng cấp quyền qua Meta OAuth.</small></div>
          <button className="ws-button ws-primary" type="button" onClick={showHealth}><MonoIcon name="analytics" /> Meta API Health</button>
        </header>
        <div className="ws-review-actions">
          <select value={via} aria-label="Hồ sơ Meta OAuth" onChange={(event) => { setVia(event.target.value); setSelected(null); setProfileOpen(false); }}>
            <option value="">Chọn hồ sơ</option>{vias.map((row) => <option key={row.id} value={row.id}>{row.profile_name || row.uid}</option>)}
          </select>
          <button className="ws-button" type="button" disabled={!via} onClick={() => void login()}>{connection.data?.connected ? "Cấp quyền lại với Meta" : "Kết nối Meta OAuth"}</button>
        </div>
        {(notice || connection.error || health.error) && <p className="ws-banner" role="alert">{notice || connection.error || health.error}</p>}
      </section>
      {view === "home" && connection.data?.connected && <section className="ws-review-card">
        <header><h2>Hồ sơ Meta</h2><button className="ws-button" type="button" disabled={profile.busy}
          onClick={() => { setProfileOpen(true); setProfileRevision((value) => value + 1); }}>Xem hồ sơ</button></header>
        {profile.busy && <p role="status">Đang tải hồ sơ…</p>}
        {profile.error && <p className="ws-banner" role="alert">{profile.error}</p>}
        {profile.data && <dl><dt>Tên</dt><dd>{profile.data.name || "—"}</dd><dt>App-scoped ID</dt><dd>{profile.data.id}</dd>
          <dt>Email</dt><dd>{profile.data.email || "Meta chưa trả email"}</dd>
          <dt>Ảnh đại diện</dt><dd>{profile.data.picture?.data?.url ? "Có ảnh đại diện" : "Meta chưa trả ảnh"}</dd></dl>}
      </section>}
      {!connection.data?.connected && !connection.busy && <p>Chọn hồ sơ và kết nối Meta OAuth để thử các quyền.</p>}
      {via && connection.data?.connected && view === "accounts" && <>
        <ReviewList key={via} subject="accounts" path={withVia("/assets/accounts", via)} revision={revision} onSelect={setSelected} selected={selected?.id} />
        {selected && <AccountModules key={`${via}:${selected.id}`} via={via} account={selected} writes={health.data?.writes_enabled === true}
          onWrite={() => setRevision((value) => value + 1)} />}
      </>}
      {via && connection.data?.connected && view === "bm" && <>
        <ReviewList key={via} subject="businesses" path={withVia("/assets/businesses", via)} revision={0} onSelect={setSelected} selected={selected?.id} />
        {selected && <BusinessModules key={`${via}:${selected.id}`} via={via} business={selected} />}
      </>}
      {via && connection.data?.connected && view === "pages" && <PageModules key={via} via={via} />}
    </div>
    {healthOpen && <Modal title="Meta API Health" onClose={() => setHealthOpen(false)}>
      {health.busy && <p role="status">Đang tải bộ đếm…</p>}
      {health.error && <p role="alert">{health.error}</p>}
      {health.data && <div className="ws-review-health">
        <p>Thống kê từ các yêu cầu của Workspace Review trong {health.data.window_days} ngày.</p>
        <dl><dt>Graph API</dt><dd>{health.data.successful}/{health.data.total} · {health.data.success_rate === null ? "—" : `${health.data.success_rate}%`}</dd>
          <dt>Marketing API trong {health.data.window_days} ngày</dt><dd>{health.data.marketing.successful}/{health.data.marketing.total} · {health.data.marketing.success_rate === null ? "—" : `${health.data.marketing.success_rate}%`}</dd>
          <dt>500 lượt Marketing API gần nhất</dt><dd>{health.data.marketing.recent.successful}/{health.data.marketing.recent.total} · {health.data.marketing.recent.success_rate === null ? "—" : `${health.data.marketing.recent.success_rate}%`}</dd>
          <dt>Mục tiêu · 500 lượt và tỷ lệ lỗi dưới 15%</dt><dd>{health.data.marketing.target_met ? "Đạt theo bộ đếm nội bộ" : "Chưa đạt theo bộ đếm nội bộ"}</dd>
          <dt>Lỗi gần nhất</dt><dd>{health.data.last_error ? `${health.data.last_error.operation} · HTTP ${health.data.last_error.http_status ?? "—"} · mã Meta ${health.data.last_error.meta_code ?? "—"}` : "—"}</dd>
        </dl>
        <p>Đối chiếu kết quả xét duyệt trong Meta App Dashboard.</p>
      </div>}
    </Modal>}
  </WorkspaceShell>;
}
