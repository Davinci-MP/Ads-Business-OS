"use client";

// TRÌNH TẠO QUẢNG CÁO — BẢN THỬ NGHIỆM GIAO DIỆN.
// Đọc TKQC / Trang / Pixel thật từ backend (chỉ đọc, có dữ liệu mẫu dự phòng). KHÔNG gửi gì lên Meta:
// nút "Gửi phê duyệt" chỉ hiển thị kế hoạch request. Mọi đối tượng dự kiến tạo ở trạng thái PAUSED.

import { useEffect, useMemo, useState } from "react";
import { getAdsCheckData, getAdsCheckPixels, SyncedAdAccount, SyncedPageItem } from "../../../lib/api";
import { CTAS_BY_DESTINATION, CTA_VI, DESTINATIONS_BY_OBJECTIVE, DESTINATION_LABEL, GOAL_LABEL, OBJECTIVES, Objective, SAMPLE_ACCOUNTS, SAMPLE_PAGES, SAMPLE_PIXELS, goalsFor } from "./config";
import { AdForm, AdSetForm, Assets, CampaignForm } from "./forms";
import { Ad, AdSet, Campaign, Draft, Sel, buildRequests, countUploads, formatMoney, newAd, newAdSet, newDraft, serializeDraft, uid, validate } from "./model";
import "./adcreate.css";
import { OfficialCampaignTools } from "./OfficialCampaignTools";

const DRAFT_KEY = "adsos.adcreate.draft.v2";

type Acc = { act_id: string; name: string; currency: string; via_profile_id: number; status_dot: string };
type Pg = { page_id: string; name: string; via_profile_id: number };
type Px = { pixel_id: string; name: string; accounts: { act_id: string }[] };

export default function AdCreatePage() {
  const [accounts, setAccounts] = useState<Acc[]>(SAMPLE_ACCOUNTS);
  const [pages, setPages] = useState<Pg[]>(SAMPLE_PAGES);
  const [pixels, setPixels] = useState<Px[]>(SAMPLE_PIXELS);
  const [dataSource, setDataSource] = useState<"loading" | "live" | "sample">("loading");
  const [d, setD] = useState<Draft>(() => newDraft(SAMPLE_ACCOUNTS[0].act_id, SAMPLE_PAGES[0].page_id, SAMPLE_PIXELS[0].pixel_id));
  const [sel, setSel] = useState<Sel>({ kind: "campaign" });
  const [rightTab, setRightTab] = useState<"preview" | "payload">("preview");
  const [payloadScope, setPayloadScope] = useState<"node" | "all">("node");
  const [placement, setPlacement] = useState<"feed" | "story">("feed");
  const [toast, setToast] = useState<string | null>(null);
  const [savedAt, setSavedAt] = useState<string | null>(null);
  const [reviewOpen, setReviewOpen] = useState(false);

  const flash = (m: string) => { setToast(m); window.setTimeout(() => setToast(null), 3000); };

  // ---------- Nạp dữ liệu thật (chỉ đọc) + khôi phục nháp ----------
  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const [acc, pg, px] = await Promise.all([
          getAdsCheckData({ tab: "accounts", page: 1, page_size: 500 }),
          getAdsCheckData({ tab: "page", page: 1, page_size: 500 }),
          getAdsCheckPixels().catch(() => ({ items: [], total_count: 0 })),
        ]);
        if (!alive) return;
        const accs = (acc.items as SyncedAdAccount[]).filter(x => x.act_id).map(x => ({ act_id: x.act_id.startsWith("act_") ? x.act_id : `act_${x.act_id}`, name: x.name, currency: x.currency || "USD", via_profile_id: x.via_profile_id, status_dot: x.status_dot }));
        if (accs.length === 0) throw new Error("empty");
        const pgs = (pg.items as SyncedPageItem[]).filter(x => x.page_id).map(x => ({ page_id: x.page_id, name: x.name, via_profile_id: x.via_profile_id }));
        setAccounts(accs);
        setPages(pgs);
        setPixels(px.items.filter(p => !p.is_unavailable).map(p => ({ pixel_id: p.pixel_id, name: p.name, accounts: p.accounts })));
        setDataSource("live");
        applyStart(accs.map(a => a.act_id), pgs[0]?.page_id ?? "", "");
      } catch {
        if (!alive) return;
        setDataSource("sample");
        applyStart(SAMPLE_ACCOUNTS.map(a => a.act_id), SAMPLE_PAGES[0].page_id, SAMPLE_PIXELS[0].pixel_id);
      }
    })();
    return () => { alive = false; };
  }, []);

  // Khôi phục nháp nếu có; nếu TKQC trong nháp không còn trong danh sách thì chuyển sang TKQC đầu tiên.
  function applyStart(actIds: string[], pageId: string, pixelId: string) {
    let restored: Draft | null = null;
    try {
      const raw = localStorage.getItem(DRAFT_KEY);
      if (raw) restored = JSON.parse(raw) as Draft;
    } catch { restored = null; }
    if (restored?.campaign && Array.isArray(restored.adsets)) {
      const moved = !actIds.includes(restored.accountId);
      setD({ ...restored, accountId: moved ? actIds[0] : restored.accountId });
      setSavedAt(moved ? "đã khôi phục nháp (TKQC cũ không còn, đã đổi TKQC)" : "đã khôi phục bản nháp");
    } else {
      setD(newDraft(actIds[0], pageId, pixelId));
    }
  }

  const account = accounts.find(a => a.act_id === d.accountId) ?? accounts[0];
  const currency = account?.currency ?? "USD";
  const acctPages = useMemo(() => {
    const same = pages.filter(p => p.via_profile_id === account?.via_profile_id);
    return [...same, ...pages.filter(p => p.via_profile_id !== account?.via_profile_id)];
  }, [pages, account]);
  const acctPixels = useMemo(() => {
    const linked = pixels.filter(p => p.accounts.some(x => x.act_id === d.accountId || `act_${x.act_id}` === d.accountId));
    return linked.length ? linked : pixels;
  }, [pixels, d.accountId]);
  const assets: Assets = { currency, pages: acctPages, pixels: acctPixels };

  // ---------- Cập nhật state ----------
  const setCampaign = (p: Partial<Campaign>) => setD(v => ({ ...v, campaign: { ...v.campaign, ...p } }));
  const setAdSet = (id: string, p: Partial<AdSet>) => setD(v => ({ ...v, adsets: v.adsets.map(a => (a.id === id ? { ...a, ...p } : a)) }));
  const setAd = (sid: string, aid: string, p: Partial<Ad>) => setD(v => ({ ...v, adsets: v.adsets.map(a => (a.id === sid ? { ...a, ads: a.ads.map(x => (x.id === aid ? { ...x, ...p } : x)) } : a)) }));

  const changeObjective = (o: Objective) => {
    const label = OBJECTIVES.find(x => x.key === o)!.label;
    setD(v => ({
      ...v,
      campaign: { ...v.campaign, objective: o, name: v.campaign.name.startsWith("Chiến dịch ") ? `Chiến dịch ${label} mới` : v.campaign.name, bidStrategy: v.campaign.bidStrategy === "LOWEST_COST_WITH_MIN_ROAS" && o !== "OUTCOME_SALES" ? "LOWEST_COST_WITHOUT_CAP" : v.campaign.bidStrategy },
      adsets: v.adsets.map(a => {
        const dest = DESTINATIONS_BY_OBJECTIVE[o][0];
        return { ...a, destination: dest, goal: goalsFor(o, dest)[0], billing: "IMPRESSIONS", ads: a.ads.map(ad => ({ ...ad, cta: CTAS_BY_DESTINATION[dest][0] })) };
      }),
    }));
  };
  const changeDestination = (sid: string, dest: AdSet["destination"]) => setD(v => ({
    ...v,
    adsets: v.adsets.map(a => (a.id === sid ? { ...a, destination: dest, goal: goalsFor(v.campaign.objective, dest)[0], billing: "IMPRESSIONS", ads: a.ads.map(ad => ({ ...ad, cta: CTAS_BY_DESTINATION[dest][0] })) } : a)),
  }));

  // ---------- Cây: thêm / nhân bản / xoá ----------
  const addAdSet = () => {
    const s = newAdSet(d.campaign.objective, acctPages[0]?.page_id ?? "", acctPixels[0]?.pixel_id ?? "", d.adsets.length + 1);
    setD(v => ({ ...v, adsets: [...v.adsets, s] }));
    setSel({ kind: "adset", s: s.id });
  };
  const dupAdSet = (sid: string) => {
    const src = d.adsets.find(a => a.id === sid)!;
    const copy: AdSet = { ...structuredClone({ ...src, ads: [] as Ad[] }), ads: src.ads.map(ad => ({ ...ad, id: uid(), cards: ad.cards.map(c => ({ ...c, id: uid() })) })), id: uid(), name: `${src.name} – Bản sao` };
    setD(v => ({ ...v, adsets: [...v.adsets, copy] }));
    setSel({ kind: "adset", s: copy.id });
  };
  const delAdSet = (sid: string) => {
    if (d.adsets.length <= 1) return flash("Chiến dịch cần ít nhất một nhóm quảng cáo.");
    setD(v => ({ ...v, adsets: v.adsets.filter(a => a.id !== sid) }));
    setSel({ kind: "campaign" });
  };
  const addAd = (sid: string) => {
    const s = d.adsets.find(a => a.id === sid)!;
    const ad = newAd(d.campaign.objective, s.destination, s.ads[0]?.pageId || acctPages[0]?.page_id || "", s.ads.length + 1);
    setD(v => ({ ...v, adsets: v.adsets.map(a => (a.id === sid ? { ...a, ads: [...a.ads, ad] } : a)) }));
    setSel({ kind: "ad", s: sid, a: ad.id });
  };
  const dupAd = (sid: string, aid: string) => {
    const s = d.adsets.find(a => a.id === sid)!;
    const src = s.ads.find(x => x.id === aid)!;
    const copy: Ad = { ...src, id: uid(), name: `${src.name} – Bản sao`, cards: src.cards.map(c => ({ ...c, id: uid() })) };
    setD(v => ({ ...v, adsets: v.adsets.map(a => (a.id === sid ? { ...a, ads: [...a.ads, copy] } : a)) }));
    setSel({ kind: "ad", s: sid, a: copy.id });
  };
  const delAd = (sid: string, aid: string) => {
    const s = d.adsets.find(a => a.id === sid)!;
    if (s.ads.length <= 1) return flash("Nhóm quảng cáo cần ít nhất một quảng cáo.");
    setD(v => ({ ...v, adsets: v.adsets.map(a => (a.id === sid ? { ...a, ads: a.ads.filter(x => x.id !== aid) } : a)) }));
    setSel({ kind: "adset", s: sid });
  };

  // ---------- Nháp ----------
  const saveDraft = () => {
    try {
      localStorage.setItem(DRAFT_KEY, serializeDraft(d));
      const t = new Date().toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" });
      setSavedAt(`đã lưu lúc ${t}`);
      flash("Đã lưu nháp trên trình duyệt này. Ảnh/video cần chọn lại sau khi tải lại trang.");
    } catch { flash("Không lưu được nháp (trình duyệt chặn bộ nhớ)."); }
  };
  const resetDraft = () => {
    try { localStorage.removeItem(DRAFT_KEY); } catch { /* bỏ qua */ }
    setD(newDraft(accounts[0].act_id, acctPages[0]?.page_id ?? "", acctPixels[0]?.pixel_id ?? ""));
    setSel({ kind: "campaign" });
    setSavedAt(null);
    flash("Đã tạo bản nháp mới.");
  };

  // ---------- Suy diễn ----------
  const issues = useMemo(() => {
    const out = validate(d, currency);
    // Trang / Pixel phải thuộc danh sách của TKQC đang chọn (đổi TKQC có thể làm lựa chọn cũ không còn hợp lệ)
    if (dataSource === "loading") return out;
    const pageOk = (id: string) => !id || acctPages.some(p => p.page_id === id);
    const pixelOk = (id: string) => !id || acctPixels.some(p => p.pixel_id === id);
    for (const a of d.adsets) {
      if (!pageOk(a.pageId)) out.push({ node: `adset:${a.id}`, msg: "Trang đã chọn không có trong danh sách của TKQC này." });
      if (!pixelOk(a.pixelId)) out.push({ node: `adset:${a.id}`, msg: "Pixel đã chọn không có trong danh sách của TKQC này." });
      for (const ad of a.ads) if (!pageOk(ad.pageId)) out.push({ node: `ad:${ad.id}`, msg: "Trang đã chọn không có trong danh sách của TKQC này." });
    }
    return out;
  }, [d, currency, dataSource, acctPages, acctPixels]);
  const requests = useMemo(() => buildRequests(d, currency), [d, currency]);
  const nodeKey = sel.kind === "campaign" ? "campaign" : sel.kind === "adset" ? `adset:${sel.s}` : `ad:${sel.a}`;
  const countFor = (node: string) => issues.filter(i => i.node === node).length;
  const curAdSet = sel.kind !== "campaign" ? d.adsets.find(a => a.id === sel.s) : undefined;
  const curAd = sel.kind === "ad" ? curAdSet?.ads.find(x => x.id === sel.a) : undefined;
  const previewSet = curAdSet ?? d.adsets[0];
  const previewAd = curAd ?? previewSet?.ads[0];
  const goTo = (node: string) => {
    if (node === "campaign") return setSel({ kind: "campaign" });
    const [k, id] = node.split(":");
    if (k === "adset") return setSel({ kind: "adset", s: id });
    const s = d.adsets.find(a => a.ads.some(x => x.id === id));
    if (s) setSel({ kind: "ad", s: s.id, a: id });
  };
  const totalAds = d.adsets.reduce((n, a) => n + a.ads.length, 0);
  const shownReqs = payloadScope === "all" ? requests : requests.filter(r => r.node === nodeKey);

  // tránh trạng thái chọn trỏ tới nút đã xoá / nháp vừa khôi phục
  useEffect(() => {
    if (sel.kind === "campaign") return;
    const s = d.adsets.find(a => a.id === sel.s);
    if (!s) setSel({ kind: "campaign" });
    else if (sel.kind === "ad" && !s.ads.some(x => x.id === sel.a)) setSel({ kind: "adset", s: s.id });
  }, [d.adsets, sel]);

  useEffect(() => {
    if (!reviewOpen) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setReviewOpen(false); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [reviewOpen]);

  return (
    <div className="amc">
      {/* ---------- Thanh trên ---------- */}
      <div className="amc-top">
        <div className="amc-top-left">
          <span className="amc-badge">Thử nghiệm</span>
          <select className="amc-select amc-account" value={d.accountId} onChange={e => setD(v => ({ ...v, accountId: e.target.value }))} aria-label="Tài khoản quảng cáo">
            {accounts.map(a => <option key={a.act_id} value={a.act_id}>{a.status_dot === "LIVE" ? "🟢" : a.status_dot === "DIE" ? "🔴" : "🟡"} {a.name} · {a.act_id.replace("act_", "")} · {a.currency}</option>)}
          </select>
          <span className={`amc-source ${dataSource}`}>{dataSource === "loading" ? "Đang tải dữ liệu…" : dataSource === "live" ? `Dữ liệu thật · ${accounts.length} TKQC · ${pages.length} Trang` : "Dữ liệu mẫu (không tải được dữ liệu thật)"}</span>
        </div>
        <div className="amc-top-right">
          <span className="amc-saved">{savedAt ?? "chưa lưu"}</span>
          <button className="amc-btn" onClick={resetDraft}>Nháp mới</button>
          <button className="amc-btn" onClick={saveDraft}>Lưu nháp</button>
          <button className="amc-btn amc-primary" onClick={() => (issues.length ? (goTo(issues[0].node), flash(`Còn ${issues.length} mục cần sửa.`)) : setReviewOpen(true))}>
            Xem lại & gửi phê duyệt
          </button>
        </div>
      </div>

      <OfficialCampaignTools draft={d} viaId={account?.via_profile_id} currency={currency} live={dataSource === "live"} setDraft={setD} />
      <div className="amc-body">
        {/* ---------- Cây ---------- */}
        <aside className="amc-tree">
          <TreeNode depth={0} icon="▣" title={d.campaign.name} sub="Chiến dịch" on={sel.kind === "campaign"} warn={countFor("campaign")} onClick={() => setSel({ kind: "campaign" })} />
          {d.adsets.map(a => {
            return (
              <div key={a.id}>
                <TreeNode depth={1} icon="▦" title={a.name} sub={`Nhóm quảng cáo · ${a.ads.length} QC`} on={sel.kind === "adset" && sel.s === a.id} warn={countFor(`adset:${a.id}`)}
                  onClick={() => setSel({ kind: "adset", s: a.id })} actions={[["⧉", "Nhân bản nhóm", () => dupAdSet(a.id)], ["🗑", "Xoá nhóm", () => delAdSet(a.id)]]} />
                {a.ads.map(ad => (
                  <TreeNode key={ad.id} depth={2} icon="▭" title={ad.name} sub="Quảng cáo" on={sel.kind === "ad" && sel.a === ad.id} warn={countFor(`ad:${ad.id}`)}
                    onClick={() => setSel({ kind: "ad", s: a.id, a: ad.id })} actions={[["⧉", "Nhân bản quảng cáo", () => dupAd(a.id, ad.id)], ["🗑", "Xoá quảng cáo", () => delAd(a.id, ad.id)]]} />
                ))}
                <button className="amc-add" style={{ paddingLeft: 44 }} onClick={() => addAd(a.id)}>＋ Quảng cáo</button>
              </div>
            );
          })}
          <button className="amc-add" style={{ paddingLeft: 28 }} onClick={addAdSet}>＋ Nhóm quảng cáo</button>
          <div className="amc-tree-note">
            {d.adsets.length} nhóm · {totalAds} quảng cáo · {requests.length + countUploads(d)} request dự kiến. Tất cả tạo ở trạng thái <b>PAUSED</b>; bật chạy là bước riêng cần phê duyệt.
          </div>
        </aside>

        {/* ---------- Biểu mẫu ---------- */}
        <section className="amc-form">
          {sel.kind === "campaign" && <CampaignForm c={d.campaign} set={setCampaign} onObjective={changeObjective} assets={assets} adsetCount={d.adsets.length} />}
          {sel.kind === "adset" && curAdSet && <AdSetForm key={curAdSet.id} a={curAdSet} c={d.campaign} set={p => setAdSet(curAdSet.id, p)} assets={assets} onDestination={dest => changeDestination(curAdSet.id, dest)} />}
          {sel.kind === "ad" && curAdSet && curAd && <AdForm key={curAd.id} ad={curAd} adset={curAdSet} set={p => setAd(curAdSet.id, curAd.id, p)} assets={assets} />}
        </section>

        {/* ---------- Cột phải ---------- */}
        <aside className="amc-side">
          <div className="amc-tabs">
            <button className={rightTab === "preview" ? "on" : ""} onClick={() => setRightTab("preview")}>Xem trước</button>
            <button className={rightTab === "payload" ? "on" : ""} onClick={() => setRightTab("payload")}>Payload API</button>
          </div>

          {issues.length > 0 ? (
            <div className="amc-issues">
              <strong>{issues.length} mục cần sửa</strong>
              {issues.slice(0, 8).map((i, n) => <button key={n} onClick={() => goTo(i.node)}>• {i.msg}</button>)}
              {issues.length > 8 && <small>… và {issues.length - 8} mục khác</small>}
            </div>
          ) : <div className="amc-ok">✓ Đã đủ thông tin để gửi phê duyệt</div>}

          {rightTab === "preview" ? (
            previewSet && previewAd && <Preview ad={previewAd} adset={previewSet} pages={acctPages} placement={placement} setPlacement={setPlacement} />
          ) : (
            <div className="amc-payload">
              <div className="amc-seg">
                <button className={payloadScope === "node" ? "on" : ""} onClick={() => setPayloadScope("node")}>Mục đang chọn</button>
                <button className={payloadScope === "all" ? "on" : ""} onClick={() => setPayloadScope("all")}>Toàn bộ ({requests.length})</button>
              </div>
              <p className="amc-help top">Thứ tự: tải ảnh/video → chiến dịch → nhóm → creative → quảng cáo. Mỗi POST kèm <code>X-Client-Idempotent-Key</code>. Giá trị dạng <code>{"{…}"}</code> được điền sau khi bước trước trả về ID. Tiền ở đơn vị nhỏ nhất của {currency}.</p>
              {shownReqs.map((r, i) => (
                <div key={i}>
                  <div className="amc-endpoint">{r.endpoint}</div>
                  <pre>{JSON.stringify(r.body, null, 2)}</pre>
                </div>
              ))}
            </div>
          )}
        </aside>
      </div>

      {reviewOpen && (
        <div className="amc-modal" role="dialog" aria-modal="true" aria-label="Xem lại trước khi gửi phê duyệt" onClick={() => setReviewOpen(false)}>
          <div className="amc-modal-box" onClick={e => e.stopPropagation()}>
            <h3>Xem lại trước khi gửi phê duyệt</h3>
            <div className="amc-review">
              <div><span>Tài khoản</span><b>{account?.name} ({currency})</b></div>
              <div><span>Chiến dịch</span><b>{d.campaign.name}</b></div>
              <div><span>Mục tiêu</span><b>{OBJECTIVES.find(o => o.key === d.campaign.objective)?.label}</b></div>
              <div><span>Ngân sách</span><b>{d.campaign.cbo ? `${formatMoney(d.campaign.budget, currency)} / ${d.campaign.budgetType === "daily" ? "ngày" : "trọn đời"} (CBO)` : "Theo từng nhóm (xem bên dưới)"}</b></div>
              <div><span>Cấu trúc</span><b>{d.adsets.length} nhóm · {totalAds} quảng cáo · {countUploads(d)} file phương tiện</b></div>
              {d.adsets.map(a => <div key={a.id} className="sub"><span>{a.name}</span><b>{DESTINATION_LABEL[a.destination].label} · {GOAL_LABEL[a.goal]}{!d.campaign.cbo && ` · ${formatMoney(a.budget, currency)} / ${a.budgetType === "daily" ? "ngày" : "trọn đời"}`}</b></div>)}
            </div>
            <p className="amc-help top">Khi nối backend: bản nháp được gửi vào hàng chờ phê duyệt. Sau khi duyệt, hệ thống tạo toàn bộ ở trạng thái <b>PAUSED</b> qua Marketing API chính thức; bật chạy cần duyệt lần nữa. Bản thử nghiệm này chưa gửi gì.</p>
            <div className="amc-modal-actions">
              <button className="amc-btn" onClick={() => setReviewOpen(false)}>Quay lại chỉnh sửa</button>
              <button className="amc-btn amc-primary" onClick={() => { setReviewOpen(false); flash("Bản thử nghiệm: chưa nối backend phê duyệt."); }}>Gửi phê duyệt</button>
            </div>
          </div>
        </div>
      )}

      {toast && <div className="amc-toast" role="status">{toast}</div>}
    </div>
  );
}

function TreeNode({ depth, icon, title, sub, on, warn, onClick, actions }: { depth: number; icon: string; title: string; sub: string; on: boolean; warn: number; onClick: () => void; actions?: [string, string, () => void][] }) {
  return (
    <div className={`amc-node ${on ? "on" : ""}`} style={{ paddingLeft: 12 + depth * 16 }}>
      <button className="amc-node-main" onClick={onClick} title={title} aria-current={on ? "true" : undefined}>
        <span className="amc-node-icon">{icon}</span>
        <span className="amc-node-copy"><strong>{title || "(chưa đặt tên)"}</strong><small>{sub}</small></span>
      </button>
      {warn > 0 && <span className="amc-node-warn" title={`${warn} mục cần sửa`}>{warn}</span>}
      {actions && (
        <span className="amc-node-actions">
          {actions.map(([ic, label, fn]) => <button key={label} title={label} aria-label={label} onClick={fn}>{ic}</button>)}
        </span>
      )}
    </div>
  );
}

function Preview({ ad, adset, pages, placement, setPlacement }: { ad: Ad; adset: AdSet; pages: { page_id: string; name: string }[]; placement: "feed" | "story"; setPlacement: (p: "feed" | "story") => void }) {
  const page = pages.find(p => p.page_id === ad.pageId);
  const pageName = page?.name ?? "Trang của bạn";
  const ctaLabel = ad.cta === "NO_BUTTON" ? null : CTA_VI[ad.cta];
  const domain = (ad.displayLink || ad.link.replace(/^https?:\/\//, "").split("/")[0] || "").toUpperCase();
  const sub = adset.destination === "WEBSITE" ? domain : adset.destination === "MESSAGING" ? "MESSENGER" : adset.destination === "CALL" ? ad.phone : adset.destination === "ON_AD" ? "BIỂU MẪU" : "";
  const media = (m: Ad["media"], cls = "") => m ? (m.kind === "video" ? <video className={cls} src={m.url} muted controls={placement === "feed"} autoPlay={placement === "story"} loop /> : <img className={cls} src={m.url} alt="" />) : <span className="amc-ph">Ảnh / video</span>;

  return (
    <>
      <div className="amc-seg">
        <button className={placement === "feed" ? "on" : ""} onClick={() => setPlacement("feed")}>Bảng feed</button>
        <button className={placement === "story" ? "on" : ""} onClick={() => setPlacement("story")}>Tin / Reels</button>
      </div>
      {ad.source === "existing" ? (
        <div className="amc-post existing"><p>Quảng cáo dùng bài viết có sẵn <b>{ad.postId || "(chưa nhập ID)"}</b> của {pageName}. Bản thật sẽ lấy bản xem trước từ Meta (generatepreviews).</p></div>
      ) : placement === "feed" ? (
        <div className="amc-post">
          <div className="amc-post-head">
            <span className="amc-avatar">{pageName[0]}</span>
            <span><strong>{pageName}</strong><small>Được tài trợ · 🌐</small></span>
          </div>
          <p className="amc-post-text">{ad.primaryText || "Văn bản chính sẽ hiển thị ở đây."}</p>
          {ad.format === "carousel" ? (
            <div className="amc-carousel">
              {ad.cards.map(c => (
                <div key={c.id} className="amc-carousel-card">
                  <div className="amc-carousel-media">{media(c.media)}</div>
                  <div className="amc-carousel-copy"><strong>{c.headline || "Tiêu đề"}</strong><small>{c.description}</small>{ctaLabel && <button>{ctaLabel}</button>}</div>
                </div>
              ))}
            </div>
          ) : (
            <>
              <div className="amc-post-media">{media(ad.media)}</div>
              <div className="amc-post-link">
                <span>{sub && <small>{sub}</small>}<strong>{ad.headline || "Tiêu đề"}</strong>{ad.description && <em>{ad.description}</em>}</span>
                {ctaLabel && <button>{ctaLabel}</button>}
              </div>
            </>
          )}
          <div className="amc-post-actions"><span>👍 Thích</span><span>💬 Bình luận</span><span>↗ Chia sẻ</span></div>
        </div>
      ) : (
        <div className="amc-story">
          {media(ad.format === "carousel" ? ad.cards[0]?.media ?? null : ad.media)}
          <div className="amc-story-top"><span className="amc-avatar sm">{pageName[0]}</span><b>{pageName}</b><small>Được tài trợ</small></div>
          <div className="amc-story-bottom"><p>{ad.primaryText}</p>{ctaLabel && <button>{ctaLabel}</button>}</div>
        </div>
      )}
      {adset.destination === "MESSAGING" && ad.source === "new" && (
        <div className="amc-chatprev">
          <small>Khi người xem bấm nút, Messenger mở với:</small>
          <div className="amc-bubble">{ad.greeting || "Lời chào"}</div>
          <div className="amc-ice">{ad.iceBreakers.filter(Boolean).map((q, i) => <span key={i}>{q}</span>)}</div>
        </div>
      )}
      <div className="amc-summary">
        <div><span>Vị trí chuyển đổi</span><b>{DESTINATION_LABEL[adset.destination].label}</b></div>
        <div><span>Mục tiêu hiệu quả</span><b>{GOAL_LABEL[adset.goal]}</b></div>
        <div><span>Đối tượng</span><b>{adset.geoInclude.map(g => g.name).join(", ") || "—"} · {adset.ageMin}–{adset.ageMax === 65 ? "65+" : adset.ageMax}{adset.gender !== "all" ? (adset.gender === "male" ? " · Nam" : " · Nữ") : ""}</b></div>
        <div><span>Sở thích</span><b>{adset.interests.length ? adset.interests.map(i => i.name).join(", ") : "Rộng"}</b></div>
        <div><span>Vị trí quảng cáo</span><b>{adset.advantagePlacements ? "Advantage+" : "Thủ công"}</b></div>
      </div>
    </>
  );
}
