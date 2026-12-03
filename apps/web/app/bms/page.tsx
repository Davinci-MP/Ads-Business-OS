"use client";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useRef, useState } from "react";
import { AdminDataProvider, useAdminData } from "../../components/admin-data";
import { isAdminUser, readStoredAuthUser } from "../../lib/rbac";
import { BmShareManager } from "../../components/BmShareManager";
import { Empty, ErrorNotice, Metric, PageHeading, Pagination, useToast } from "../../components/admin-ui";
import { togglePrimaryRentalBM } from "../../lib/api";

function BusinessManagersContent() {
  const { data, loading, errors, reload } = useAdminData();
  const searchParams = useSearchParams();
  const toast = useToast();
  const shareSectionRef = useRef<HTMLElement | null>(null);

  const queryCustomerId = searchParams.get("customerId") || "";
  const queryBmId = searchParams.get("bmId") || "";
  const queryAccountIds = useMemo(() => {
    const raw = searchParams.get("accountIds") || "";
    return raw
      .split(/[\s,;]+/)
      .map((id) => id.replace(/^act_/, "").trim())
      .filter(Boolean);
  }, [searchParams]);

  const [selectedBmId, setSelectedBmId] = useState(queryBmId);
  useEffect(() => {
    if (queryBmId) setSelectedBmId(queryBmId);
  }, [queryBmId]);

  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("all");
  const [page, setPage] = useState(1);
  const [size, setSize] = useState(20);
  const [busy, setBusy] = useState<string | null>(null);

  const rows = data.bms.filter(
    (b) =>
      (!search || `${b.name} ${b.bm_id} ${b.via_uid}`.toLowerCase().includes(search.toLowerCase())) &&
      (filter !== "primary" || b.is_primary_rental)
  );
  useEffect(() => setPage(1), [search, filter, size]);

  const toggle = async (id: string, current: boolean) => {
    setBusy(id);
    try {
      await togglePrimaryRentalBM(id, !current);
      toast("Đã cập nhật vai trò BM cho thuê.");
      await reload();
    } catch (e) {
      toast(e instanceof Error ? e.message : "Không thể cập nhật BM.", "error");
    } finally {
      setBusy(null);
    }
  };

  return (
    <>
      <PageHeading
        eyebrow="TÀI SẢN DOANH NGHIỆP"
        title="Business Manager & Chia sẻ TKQC"
        description="Chia sẻ quyền TKQC cho khách hàng qua Meta API hoặc Extension Bridge, và quản lý danh sách Business Manager."
        actions={
          <>
            <Link className="btn" href="/accounts">Tài khoản quảng cáo ↗</Link>
            <Link className="btn" href="/clients">Định tuyến khách hàng ↗</Link>
            <button className="btn primary" disabled={loading} onClick={() => void reload()}>
              ↻ Làm mới
            </button>
          </>
        }
      />

      <ErrorNotice message={errors.join(" · ") || null} />

      <div className="metric-grid">
        <Metric label="Tổng Business Manager" value={loading ? "—" : data.bms.length} note="BM đã đồng bộ về hệ thống" icon="" />
        <Metric label="BM cho thuê chính" value={data.bms.filter((b) => b.is_primary_rental).length} note="Được chọn cho luồng cho thuê" tone="emerald" />
        <Metric label="VIA quản lý" value={new Set(data.bms.map((b) => b.via_profile_id).filter(Boolean)).size} note="Hồ sơ đã liên kết với BM" icon="" />
        <Metric label="Tài khoản thuộc BM" value={data.accounts.filter((a) => a.bm_id).length} note="Tài khoản đã đồng bộ, không gộp số tiền" icon="" />
      </div>

      {/* Khu vực làm việc chính: Chia sẻ TKQC cho khách hàng */}
      <section ref={shareSectionRef} className="panel p-6 min-w-0">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 pb-3">
          <div>
            <h2 className="text-base font-bold text-slate-900">Chia sẻ TKQC cho khách hàng</h2>
            <p className="text-xs text-slate-500">
              Cấp quyền qua Meta Business API, theo dõi trạng thái Accept và thu hồi trực tiếp tại bảng bên phải.
            </p>
          </div>
          <Link className="btn" href="/accounts?share=bridge">
            Mở Extension Bridge ↗
          </Link>
        </div>

        <div className="mt-5">
          <BmShareManager
            accountIds={queryAccountIds}
            sourceBm={selectedBmId}
            initialCustomerId={queryCustomerId}
            customers={data.customers}
            bms={data.bms}
            onBridge={(backup) => {
              const params = new URLSearchParams({ share: "bridge" });
              if (backup?.businessId) params.set("bmId", backup.businessId);
              if (backup?.accountIds?.length) params.set("accountIds", backup.accountIds.join(","));
              window.location.href = `/accounts?${params.toString()}`;
            }}
          />
        </div>
      </section>

      <section className="panel">
        <div className="filter-bar">
          <input aria-label="Tìm BM" placeholder="Tìm tên, mã BM hoặc UID VIA…" value={search} onChange={(e) => setSearch(e.target.value)} />
          <select aria-label="Lọc BM" value={filter} onChange={(e) => setFilter(e.target.value)}>
            <option value="all">Tất cả BM</option>
            <option value="primary">BM cho thuê chính</option>
          </select>
        </div>
        {rows.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>Business Manager</th>
                  <th>VIA quản lý</th>
                  <th>TKQC</th>
                  <th>Trạng thái</th>
                  <th>Cho thuê chính</th>
                  <th>Thao tác</th>
                </tr>
              </thead>
              <tbody>
                {rows.slice((page - 1) * size, page * size).map((b) => (
                  <tr key={b.id}>
                    <td>
                      <strong>{b.name}</strong>
                      <span className="table-muted mono tabular-nums">{b.bm_id}</span>
                    </td>
                    <td>
                      {b.via_profile_name || "Chưa có"}
                      <small className="table-muted mono tabular-nums">{b.via_uid}</small>
                    </td>
                    <td className="tabular-nums">{b.ad_account_count}</td>
                    <td>
                      <span className={`pill ${b.status === "ACTIVE" ? "good" : "warn"}`}>
                        {b.status === "ACTIVE" ? "Hoạt động" : "Cần kiểm tra"}
                      </span>
                    </td>
                    <td>
                      <button
                        className={`btn ${b.is_primary_rental ? "active" : ""}`}
                        disabled={busy === b.bm_id}
                        onClick={() => void toggle(b.bm_id, b.is_primary_rental)}
                      >
                        {b.is_primary_rental ? " Đang chọn" : "Chọn làm BM chính"}
                      </button>
                    </td>
                    <td>
                      <button
                        type="button"
                        className="btn"
                        onClick={() => {
                          setSelectedBmId(b.bm_id);
                          shareSectionRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
                        }}
                      >
                        Chia sẻ từ BM này
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty
            description={loading ? "Đang đọc dữ liệu BM…" : "Không tìm thấy BM. Đồng bộ tài sản tại trang Dàn VIA."}
            action={<Link className="btn" href="/vias">Mở dàn VIA</Link>}
          />
        )}
        <Pagination total={rows.length} page={page} size={size} onPage={setPage} onSize={setSize} />
      </section>
    </>
  );
}

export default function BusinessManagersPage() {
  const [admin, setAdmin] = useState<boolean | null>(null);
  useEffect(() => setAdmin(isAdminUser(readStoredAuthUser())), []);
  if (admin === null) return <p role="status">Đang tải quyền truy cập…</p>;
  if (!admin) return <section className="panel p-6"><h1>Chia sẻ TKQC</h1><div className="mt-5"><BmShareManager /></div></section>;
  return (
    <AdminDataProvider>
    <Suspense fallback={<p className="p-6 text-sm text-slate-500">Đang tải trang Business Manager…</p>}>
      <BusinessManagersContent />
    </Suspense>
    </AdminDataProvider>
  );
}
