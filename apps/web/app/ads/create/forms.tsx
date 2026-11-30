"use client";

import {
  ATTRIBUTION_OPTIONS, BID_NEEDS_AMOUNT, BID_STRATEGIES, BILLING_LABEL, BILLING_OPTIONS, CONVERSION_GOALS, CTAS_BY_DESTINATION, CTA_VI,
  CUSTOM_AUDIENCE_SAMPLE, DAYS_VI, DESTINATIONS_BY_OBJECTIVE, DESTINATION_LABEL, GEO_SAMPLE, GOAL_LABEL, IG_SAMPLE, INTEREST_KIND_VI,
  InterestItem, LEAD_FORM_SAMPLE, LOCALES, LOCATION_TYPES, OBJECTIVES, Objective, PIXEL_EVENTS, PLATFORMS, SPECIAL_CATS, goalsFor,
} from "./config";
import { Ad, AdSet, Campaign, GeoSel, newCard, searchInterests, usesLifetime } from "./model";
import { BudgetRow, Card, Field, MediaDrop, MoneyInput, Picker, Radios, Toggle } from "./ui";

export type Assets = {
  currency: string;
  pages: { page_id: string; name: string }[];
  pixels: { pixel_id: string; name: string }[];
};

const ageOptions = Array.from({ length: 48 }, (_, i) => i + 18);

// ======================= CHIẾN DỊCH =======================
export function CampaignForm({ c, set, onObjective, assets, adsetCount }: { c: Campaign; set: (p: Partial<Campaign>) => void; onObjective: (o: Objective) => void; assets: Assets; adsetCount: number }) {
  const cur = assets.currency;
  return (
    <>
      <Card title="Tên chiến dịch">
        <input className="amc-input" value={c.name} maxLength={400} onChange={e => set({ name: e.target.value })} />
      </Card>

      <Card title="Mục tiêu chiến dịch" hint="objective">
        <div className="amc-objectives">
          {OBJECTIVES.map(o => (
            <label key={o.key} className={`amc-obj ${c.objective === o.key ? "on" : ""}`}>
              <input type="radio" name="obj" checked={c.objective === o.key} onChange={() => onObjective(o.key)} />
              <span className="amc-obj-icon">{o.icon}</span>
              <span><strong>{o.label}</strong><small>{o.desc}</small></span>
            </label>
          ))}
        </div>
        <p className="amc-help top">Đổi mục tiêu sẽ đặt lại vị trí chuyển đổi, mục tiêu hiệu quả và nút CTA của mọi nhóm/quảng cáo.</p>
      </Card>

      <Card title="Danh mục quảng cáo đặc biệt" hint="special_ad_categories">
        <p className="amc-help">Bắt buộc khai báo nếu quảng cáo liên quan tín dụng, việc làm, nhà ở hoặc chính trị. Nếu không thuộc danh mục nào, để trống.</p>
        {SPECIAL_CATS.map(x => (
          <label key={x.key} className="amc-check">
            <input type="checkbox" checked={c.specialCats.includes(x.key)} onChange={e => set({ specialCats: e.target.checked ? [...c.specialCats, x.key] : c.specialCats.filter(v => v !== x.key) })} />
            {x.label}
          </label>
        ))}
        {c.specialCats.length > 0 && (
          <Field label="Quốc gia áp dụng" hint="special_ad_category_country">
            <div className="amc-chips">
              {["VN", "US", "TH", "PH", "ID", "MY"].map(k => (
                <button key={k} type="button" className={`amc-chip ${c.specialCountries.includes(k) ? "on" : ""}`} onClick={() => set({ specialCountries: c.specialCountries.includes(k) ? c.specialCountries.filter(v => v !== k) : [...c.specialCountries, k] })}>{k}</button>
              ))}
            </div>
          </Field>
        )}
      </Card>

      <Card title="Chi tiết chiến dịch">
        <div className="amc-grid2">
          <Field label="Loại hình mua" hint="buying_type">
            <select className="amc-select" value={c.buyingType} onChange={e => set({ buyingType: e.target.value as Campaign["buyingType"] })}>
              <option value="AUCTION">Đấu giá</option>
              <option value="RESERVED" disabled>Đặt trước (chưa hỗ trợ)</option>
            </select>
          </Field>
          <Field label="Giới hạn chi tiêu chiến dịch" hint="spend_cap" help="Tùy chọn. Chiến dịch dừng khi chạm mức này.">
            <MoneyInput value={c.spendCap} currency={cur} onChange={v => set({ spendCap: v })} placeholder="Không giới hạn" />
          </Field>
        </div>
      </Card>

      <Card title="Ngân sách Advantage+ cho chiến dịch" hint="CBO" right={<Toggle label="Ngân sách chiến dịch" on={c.cbo} onChange={v => set({ cbo: v })} />}>
        <p className="amc-help">{c.cbo ? `Ngân sách chung, tự phân bổ cho ${adsetCount} nhóm quảng cáo.` : "Tắt: mỗi nhóm quảng cáo có ngân sách riêng."}</p>
        {c.cbo && <BudgetRow type={c.budgetType} amount={c.budget} currency={cur} onType={t => set({ budgetType: t })} onAmount={v => set({ budget: v })} />}
        <Field label="Chiến lược giá thầu" hint="bid_strategy">
          <Radios name="bid" value={c.bidStrategy} onChange={v => set({ bidStrategy: v })} options={BID_STRATEGIES.map(b => ({ key: b.key, label: b.label, desc: b.desc }))} />
        </Field>
        {BID_NEEDS_AMOUNT.includes(c.bidStrategy) && <p className="amc-help">Số tiền giá thầu / chi phí mục tiêu nhập ở từng nhóm quảng cáo.</p>}
      </Card>
    </>
  );
}

// ======================= NHÓM QUẢNG CÁO =======================
export function AdSetForm({ a, c, set, assets, onDestination }: { a: AdSet; c: Campaign; set: (p: Partial<AdSet>) => void; assets: Assets; onDestination: (d: AdSet["destination"]) => void }) {
  const cur = assets.currency;
  const goals = goalsFor(c.objective, a.destination);
  const billing = BILLING_OPTIONS[a.goal];
  const lifetime = usesLifetime(c, a);

  const geoSearch = (q: string) => GEO_SAMPLE.filter(g => g.name.toLowerCase().includes(q.toLowerCase()) && !a.geoInclude.some(x => x.key === g.key) && !a.geoExclude.some(x => x.key === g.key));
  const geoChip = (g: GeoSel, list: "geoInclude" | "geoExclude") => (
    <>
      {g.name}
      {g.type === "city" && list === "geoInclude" && (
        <select className="amc-radius" value={g.radius ?? 10} onChange={e => set({ geoInclude: a.geoInclude.map(x => (x.key === g.key ? { ...x, radius: Number(e.target.value) } : x)) })} aria-label="Bán kính">
          {[0, 10, 17, 25, 40, 50, 80].map(r => <option key={r} value={r}>{r === 0 ? "chỉ TP" : `+${r} km`}</option>)}
        </select>
      )}
    </>
  );
  const interestRender = (i: InterestItem) => <><span>{i.name}</span><small>{INTEREST_KIND_VI[i.kind]}{i.size ? ` · ${i.size}` : ""}</small></>;
  const interestChip = (i: InterestItem) => <>{i.name}</>;
  const caSearch = (q: string, taken: string[]) => CUSTOM_AUDIENCE_SAMPLE.filter(x => !taken.includes(x.id) && x.name.toLowerCase().includes(q.toLowerCase()));

  return (
    <>
      <Card title="Tên nhóm quảng cáo">
        <input className="amc-input" value={a.name} maxLength={400} onChange={e => set({ name: e.target.value })} />
      </Card>

      <Card title="Chuyển đổi" hint="destination_type · optimization_goal">
        <Field label="Vị trí chuyển đổi">
          <Radios name={`dest-${a.id}`} value={a.destination} onChange={onDestination}
            options={DESTINATIONS_BY_OBJECTIVE[c.objective].map(d => ({ key: d, ...DESTINATION_LABEL[d] }))} />
        </Field>

        {a.destination === "MESSAGING" && (
          <Field label="Ứng dụng nhắn tin">
            <div className="amc-inline">
              {([["messenger", "Messenger"], ["instagram", "Instagram"], ["whatsapp", "WhatsApp"]] as const).map(([k, l]) => (
                <label key={k} className="amc-check"><input type="checkbox" checked={a.msgApps[k]} onChange={e => set({ msgApps: { ...a.msgApps, [k]: e.target.checked } })} />{l}</label>
              ))}
            </div>
            {a.msgApps.whatsapp && <input className="amc-input mt" placeholder="Số WhatsApp, ví dụ +84901234567" value={a.whatsappNumber} onChange={e => set({ whatsappNumber: e.target.value.replace(/[^\d+]/g, "") })} />}
          </Field>
        )}

        {a.destination === "APP" && (
          <div className="amc-grid2">
            <Field label="ID ứng dụng" hint="application_id"><input className="amc-input" value={a.appId} onChange={e => set({ appId: e.target.value.replace(/\D/g, "") })} /></Field>
            <Field label="Link kho ứng dụng" hint="object_store_url"><input className="amc-input" placeholder="https://play.google.com/store/apps/details?id=…" value={a.appStoreUrl} onChange={e => set({ appStoreUrl: e.target.value })} /></Field>
          </div>
        )}

        {["MESSAGING", "ON_AD", "CALL", "ON_PAGE", "ON_POST"].includes(a.destination) && (
          <Field label="Trang Facebook" hint="promoted_object.page_id">
            <select className="amc-select" value={a.pageId} onChange={e => set({ pageId: e.target.value })}>
              <option value="">— Chọn Trang —</option>
              {assets.pages.map(p => <option key={p.page_id} value={p.page_id}>{p.name}</option>)}
            </select>
          </Field>
        )}

        <div className="amc-grid2">
          <Field label="Mục tiêu hiệu quả" hint="optimization_goal">
            <select className="amc-select" value={a.goal} onChange={e => set({ goal: e.target.value, billing: "IMPRESSIONS" })}>
              {goals.map(g => <option key={g} value={g}>{GOAL_LABEL[g] ?? g}</option>)}
            </select>
          </Field>
          <Field label="Tính phí theo" hint="billing_event">
            <select className="amc-select" value={billing ? a.billing : "IMPRESSIONS"} disabled={!billing} onChange={e => set({ billing: e.target.value })}>
              {(billing ?? ["IMPRESSIONS"]).map(b => <option key={b} value={b}>{BILLING_LABEL[b]}</option>)}
            </select>
          </Field>
        </div>

        {CONVERSION_GOALS.includes(a.goal) && a.destination !== "APP" && (
          <div className="amc-grid2">
            <Field label="Pixel" hint="promoted_object.pixel_id">
              <select className="amc-select" value={a.pixelId} onChange={e => set({ pixelId: e.target.value })}>
                <option value="">— Chọn Pixel —</option>
                {assets.pixels.map(p => <option key={p.pixel_id} value={p.pixel_id}>{p.name} ({p.pixel_id})</option>)}
              </select>
            </Field>
            <Field label="Sự kiện chuyển đổi" hint="custom_event_type">
              <select className="amc-select" value={a.pixelEvent} onChange={e => set({ pixelEvent: e.target.value })}>{PIXEL_EVENTS.map(x => <option key={x.key} value={x.key}>{x.label}</option>)}</select>
            </Field>
          </div>
        )}
        {CONVERSION_GOALS.includes(a.goal) && (
          <Field label="Cài đặt ghi nhận chuyển đổi" hint="attribution_spec">
            <select className="amc-select" value={a.attribution} onChange={e => set({ attribution: e.target.value })}>{ATTRIBUTION_OPTIONS.map(x => <option key={x.key} value={x.key}>{x.label}</option>)}</select>
          </Field>
        )}

        {BID_NEEDS_AMOUNT.includes(c.bidStrategy) && (
          <Field label={c.bidStrategy === "COST_CAP" ? "Chi phí mục tiêu trên mỗi kết quả" : "Giới hạn giá thầu"} hint="bid_amount">
            <MoneyInput value={a.bidAmount} currency={cur} onChange={v => set({ bidAmount: v })} />
          </Field>
        )}
        {c.bidStrategy === "LOWEST_COST_WITH_MIN_ROAS" && (
          <Field label="ROAS tối thiểu" hint="bid_constraints.roas_average_floor" help="Ví dụ 1.5 = thu về 1,5 lần chi tiêu.">
            <input className="amc-input" inputMode="decimal" value={a.minRoas} onChange={e => set({ minRoas: e.target.value.replace(/[^\d.]/g, "") })} />
          </Field>
        )}
      </Card>

      <Card title="Ngân sách & lịch chạy">
        {!c.cbo ? (
          <BudgetRow type={a.budgetType} amount={a.budget} currency={cur} onType={t => set({ budgetType: t })} onAmount={v => set({ budget: v })} />
        ) : (
          <p className="amc-help">Đang dùng ngân sách chiến dịch (CBO). Tắt CBO ở cấp chiến dịch để đặt ngân sách riêng cho nhóm này.</p>
        )}
        <div className="amc-grid2">
          <Field label="Ngày bắt đầu" hint="start_time (GMT+7)">
            <input type="datetime-local" className="amc-input" value={a.start} onChange={e => set({ start: e.target.value })} />
          </Field>
          <Field label={<label className="amc-check inline"><input type="checkbox" checked={a.hasEnd} onChange={e => set({ hasEnd: e.target.checked })} />Ngày kết thúc</label>} hint="end_time">
            <input type="datetime-local" className="amc-input" disabled={!a.hasEnd} value={a.end} onChange={e => set({ end: e.target.value })} />
          </Field>
        </div>
        <div className="amc-sub">
          <label className="amc-check"><input type="checkbox" checked={a.dayparting} disabled={!lifetime} onChange={e => set({ dayparting: e.target.checked })} />Chạy quảng cáo theo lịch (chỉ với ngân sách trọn đời)</label>
          {a.dayparting && lifetime && (
            <div className="amc-schedule">
              <div className="amc-chips">
                {DAYS_VI.map((d, i) => (
                  <button key={d} type="button" className={`amc-chip ${a.scheduleDays.includes(i) ? "on" : ""}`} onClick={() => set({ scheduleDays: a.scheduleDays.includes(i) ? a.scheduleDays.filter(x => x !== i) : [...a.scheduleDays, i] })}>{d}</button>
                ))}
              </div>
              <div className="amc-inline">
                <span>Từ</span>
                <select className="amc-select w-auto" aria-label="Giờ bắt đầu" value={a.scheduleFrom} onChange={e => set({ scheduleFrom: e.target.value })}>
                  {Array.from({ length: 24 }, (_, h) => `${String(h).padStart(2, "0")}:00`).map(t => <option key={t}>{t}</option>)}
                </select>
                <span>đến</span>
                <select className="amc-select w-auto" aria-label="Giờ kết thúc" value={a.scheduleTo} onChange={e => set({ scheduleTo: e.target.value })}>
                  {Array.from({ length: 24 }, (_, h) => `${String(h + 1).padStart(2, "0")}:00`).map(t => <option key={t}>{t}</option>)}
                </select>
                <code className="amc-hint">adset_schedule</code>
              </div>
            </div>
          )}
        </div>
        {a.goal === "REACH" && (
          <div className="amc-sub">
            <label className="amc-check"><input type="checkbox" checked={a.freqCap} onChange={e => set({ freqCap: e.target.checked })} />Giới hạn tần suất</label>
            {a.freqCap && (
              <div className="amc-inline">
                <input type="number" min={1} max={90} className="amc-input w-num" value={a.freqImpressions} onChange={e => set({ freqImpressions: Math.max(1, Number(e.target.value)) })} />
                <span>lần hiển thị mỗi</span>
                <input type="number" min={1} max={90} className="amc-input w-num" value={a.freqDays} onChange={e => set({ freqDays: Math.max(1, Number(e.target.value)) })} />
                <span>ngày</span><code className="amc-hint">frequency_control_specs</code>
              </div>
            )}
          </div>
        )}
      </Card>

      <Card title="Đối tượng" hint="targeting">
        <div className="amc-adv">
          <div><strong>Đối tượng Advantage+</strong><small>Hệ thống có thể mở rộng ra ngoài đối tượng bạn chọn nếu giúp cải thiện hiệu quả. Tắt để nhắm chính xác.</small></div>
          <Toggle label="Đối tượng Advantage+" on={a.advantageAudience} onChange={v => set({ advantageAudience: v })} />
        </div>

        <Field label="Đối tượng tùy chỉnh" hint="custom_audiences (dữ liệu mẫu)">
          <Picker selected={CUSTOM_AUDIENCE_SAMPLE.filter(x => a.customInclude.includes(x.id))} keyOf={x => x.id}
            search={q => caSearch(q, [...a.customInclude, ...a.customExclude])} onPick={x => set({ customInclude: [...a.customInclude, x.id] })}
            onRemove={x => set({ customInclude: a.customInclude.filter(v => v !== x.id) })}
            render={x => <><span>{x.name}</span><small>{x.kind}</small></>} renderChip={x => <>{x.name}</>} placeholder="Tìm đối tượng tùy chỉnh hoặc tương tự…" />
          <details className="amc-more" open={a.customExclude.length > 0}>
            <summary>Loại trừ đối tượng tùy chỉnh</summary>
            <Picker tone="exclude" selected={CUSTOM_AUDIENCE_SAMPLE.filter(x => a.customExclude.includes(x.id))} keyOf={x => x.id}
              search={q => caSearch(q, [...a.customInclude, ...a.customExclude])} onPick={x => set({ customExclude: [...a.customExclude, x.id] })}
              onRemove={x => set({ customExclude: a.customExclude.filter(v => v !== x.id) })}
              render={x => <><span>{x.name}</span><small>{x.kind}</small></>} renderChip={x => <>{x.name}</>} placeholder="Tìm đối tượng cần loại trừ…" />
          </details>
        </Field>

        <Field label="Vị trí" hint="geo_locations (dữ liệu mẫu)">
          <select className="amc-select mb" value={a.locationType} onChange={e => set({ locationType: e.target.value })}>
            {LOCATION_TYPES.map(l => <option key={l.key} value={l.key}>{l.label}</option>)}
          </select>
          <Picker selected={a.geoInclude} keyOf={g => g.key} search={geoSearch}
            onPick={g => set({ geoInclude: [...a.geoInclude, { ...g, radius: g.type === "city" ? 10 : undefined }] })}
            onRemove={g => set({ geoInclude: a.geoInclude.filter(x => x.key !== g.key) })}
            render={g => <><span>{g.name}</span><small>{g.sub}</small></>} renderChip={g => geoChip(g, "geoInclude")} placeholder="Tìm quốc gia, tỉnh/thành, thành phố…" />
          <details className="amc-more" open={a.geoExclude.length > 0}>
            <summary>Loại trừ vị trí</summary>
            <Picker tone="exclude" selected={a.geoExclude} keyOf={g => g.key} search={geoSearch}
              onPick={g => set({ geoExclude: [...a.geoExclude, g] })} onRemove={g => set({ geoExclude: a.geoExclude.filter(x => x.key !== g.key) })}
              render={g => <><span>{g.name}</span><small>{g.sub}</small></>} renderChip={g => <>{g.name}</>} placeholder="Tìm vị trí cần loại trừ…" />
          </details>
        </Field>

        <div className="amc-grid3">
          <Field label="Tuổi từ" hint="age_min">
            <select className="amc-select" value={a.ageMin} onChange={e => set({ ageMin: Number(e.target.value) })}>{ageOptions.map(n => <option key={n}>{n}</option>)}</select>
          </Field>
          <Field label="Đến" hint="age_max">
            <select className="amc-select" value={a.ageMax} onChange={e => set({ ageMax: Number(e.target.value) })}>{ageOptions.map(n => <option key={n} value={n}>{n === 65 ? "65+" : n}</option>)}</select>
          </Field>
          <Field label="Giới tính" hint="genders">
            <select className="amc-select" value={a.gender} onChange={e => set({ gender: e.target.value as AdSet["gender"] })}>
              <option value="all">Tất cả</option><option value="male">Nam</option><option value="female">Nữ</option>
            </select>
          </Field>
        </div>

        <Field label="Ngôn ngữ" hint="locales (dữ liệu mẫu)">
          <Picker selected={LOCALES.filter(l => a.locales.includes(l.key))} keyOf={l => String(l.key)}
            search={q => LOCALES.filter(l => !a.locales.includes(l.key) && l.name.toLowerCase().includes(q.toLowerCase()))}
            onPick={l => set({ locales: [...a.locales, l.key] })} onRemove={l => set({ locales: a.locales.filter(v => v !== l.key) })}
            render={l => <span>{l.name}</span>} placeholder="Tất cả ngôn ngữ" />
        </Field>

        <Field label="Nhắm mục tiêu chi tiết" hint="flexible_spec (dữ liệu mẫu)" help="Bao gồm người phù hợp với ÍT NHẤT MỘT mục sau.">
          <Picker selected={a.interests} keyOf={i => i.id} search={q => searchInterests(q, [...a.interests, ...a.narrow, ...a.excluded])}
            onPick={i => set({ interests: [...a.interests, i] })} onRemove={i => set({ interests: a.interests.filter(x => x.id !== i.id) })}
            render={interestRender} renderChip={interestChip} placeholder="Tìm sở thích, hành vi, nhân khẩu học…" />
        </Field>
        <details className="amc-more" open={a.narrow.length > 0}>
          <summary>Thu hẹp đối tượng (phải khớp THÊM)</summary>
          <Picker selected={a.narrow} keyOf={i => i.id} search={q => searchInterests(q, [...a.interests, ...a.narrow, ...a.excluded])}
            onPick={i => set({ narrow: [...a.narrow, i] })} onRemove={i => set({ narrow: a.narrow.filter(x => x.id !== i.id) })}
            render={interestRender} renderChip={interestChip} placeholder="Người cũng phải phù hợp với…" />
        </details>
        <details className="amc-more" open={a.excluded.length > 0}>
          <summary>Loại trừ theo sở thích / hành vi</summary>
          <Picker tone="exclude" selected={a.excluded} keyOf={i => i.id} search={q => searchInterests(q, [...a.interests, ...a.narrow, ...a.excluded])}
            onPick={i => set({ excluded: [...a.excluded, i] })} onRemove={i => set({ excluded: a.excluded.filter(x => x.id !== i.id) })}
            render={interestRender} renderChip={interestChip} placeholder="Loại trừ người phù hợp với…" />
        </details>
      </Card>

      <Card title="Vị trí quảng cáo" hint="publisher_platforms · *_positions">
        <Radios name={`pl-${a.id}`} value={a.advantagePlacements ? "adv" : "manual"} onChange={v => set({ advantagePlacements: v === "adv" })} options={[
          { key: "adv", label: "Vị trí Advantage+ (khuyên dùng)", desc: "Tự phân bổ ngân sách sang nơi có hiệu quả tốt nhất." },
          { key: "manual", label: "Vị trí thủ công", desc: "Tự chọn nền tảng và vị trí hiển thị." },
        ]} />
        <Field label="Thiết bị" hint="device_platforms">
          <div className="amc-inline">
            {([["mobile", "Di động"], ["desktop", "Máy tính"]] as const).map(([k, l]) => (
              <label key={k} className="amc-check"><input type="checkbox" checked={a.devices.includes(k)} onChange={e => set({ devices: e.target.checked ? [...a.devices, k] : a.devices.filter(x => x !== k) })} />{l}</label>
            ))}
          </div>
        </Field>
        {!a.advantagePlacements && (
          <div className="amc-platforms">
            {PLATFORMS.map(p => (
              <div key={p.key} className="amc-platform">
                <label className="amc-check"><input type="checkbox" checked={a.platforms[p.key].length > 0} onChange={e => set({ platforms: { ...a.platforms, [p.key]: e.target.checked ? p.positions.map(x => x.key) : [] } })} /><b>{p.label}</b></label>
                <div className="amc-positions">
                  {p.positions.map(pos => (
                    <label key={pos.key} className="amc-check"><input type="checkbox" checked={a.platforms[p.key].includes(pos.key)} onChange={() => set({ platforms: { ...a.platforms, [p.key]: a.platforms[p.key].includes(pos.key) ? a.platforms[p.key].filter(x => x !== pos.key) : [...a.platforms[p.key], pos.key] } })} />{pos.label}</label>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}
      </Card>
    </>
  );
}

// ======================= QUẢNG CÁO =======================
export function AdForm({ ad, adset, set, assets }: { ad: Ad; adset: AdSet; set: (p: Partial<Ad>) => void; assets: Assets }) {
  const dest = adset.destination;
  const ctas = CTAS_BY_DESTINATION[dest];
  const setCard = (id: string, p: Partial<Ad["cards"][number]>) => set({ cards: ad.cards.map(c => (c.id === id ? { ...c, ...p } : c)) });

  return (
    <>
      <Card title="Tên quảng cáo">
        <input className="amc-input" value={ad.name} onChange={e => set({ name: e.target.value })} />
      </Card>

      <Card title="Danh tính" hint="page_id · instagram_user_id">
        <div className="amc-grid2">
          <Field label="Trang Facebook">
            <select className="amc-select" value={ad.pageId} onChange={e => set({ pageId: e.target.value })}>
              <option value="">— Chọn Trang —</option>
              {assets.pages.map(p => <option key={p.page_id} value={p.page_id}>{p.name}</option>)}
            </select>
          </Field>
          <Field label="Tài khoản Instagram" help="Dữ liệu mẫu.">
            <select className="amc-select" value={ad.igId} onChange={e => set({ igId: e.target.value })}>
              <option value="">Dùng Trang Facebook</option>
              {IG_SAMPLE.map(x => <option key={x.id} value={x.id}>{x.name}</option>)}
            </select>
          </Field>
        </div>
      </Card>

      <Card title="Thiết lập quảng cáo">
        <Radios name={`src-${ad.id}`} value={ad.source} onChange={v => set({ source: v })} options={[
          { key: "new", label: "Tạo quảng cáo mới", desc: "Tải ảnh/video và viết nội dung." },
          { key: "existing", label: "Dùng bài viết có sẵn", desc: "Chạy quảng cáo từ một bài viết đã đăng trên Trang." },
        ]} />
        {ad.source === "existing" ? (
          <Field label="ID bài viết" hint="object_story_id = {page_id}_{post_id}" help="Lấy ID từ link bài viết, phần số sau /posts/.">
            <input className="amc-input" placeholder="Ví dụ 123456789012345" value={ad.postId} onChange={e => set({ postId: (e.target.value.match(/\d{5,}/g)?.pop() ?? e.target.value).replace(/\D/g, "") })} />
          </Field>
        ) : (
          <Field label="Định dạng">
            <div className="amc-inline">
              <label className="amc-check"><input type="radio" checked={ad.format === "single"} onChange={() => set({ format: "single" })} />Một hình ảnh hoặc video</label>
              <label className="amc-check"><input type="radio" checked={ad.format === "carousel"} onChange={() => set({ format: "carousel" })} />Băng chuyền (2–10 thẻ)</label>
            </div>
          </Field>
        )}
      </Card>

      {ad.source === "new" && (
        <>
          {ad.format === "single" ? (
            <Card title="File phương tiện" hint="/adimages → image_hash · /advideos → video_id">
              <MediaDrop media={ad.media} onChange={m => set({ media: m })} />
            </Card>
          ) : (
            <Card title={`Thẻ băng chuyền (${ad.cards.length}/10)`} hint="link_data.child_attachments">
              <div className="amc-cards">
                {ad.cards.map((card, i) => (
                  <div key={card.id} className="amc-cardedit">
                    <div className="amc-cardedit-head"><b>Thẻ {i + 1}</b>{ad.cards.length > 2 && <button type="button" onClick={() => set({ cards: ad.cards.filter(c => c.id !== card.id) })}>Xoá thẻ</button>}</div>
                    <MediaDrop compact media={card.media} onChange={m => setCard(card.id, { media: m })} />
                    <input className="amc-input" placeholder="Tiêu đề" value={card.headline} onChange={e => setCard(card.id, { headline: e.target.value })} />
                    <input className="amc-input" placeholder="Mô tả" value={card.description} onChange={e => setCard(card.id, { description: e.target.value })} />
                    {dest === "WEBSITE" && <input className="amc-input" placeholder="URL riêng của thẻ (tùy chọn)" value={card.link} onChange={e => setCard(card.id, { link: e.target.value })} />}
                  </div>
                ))}
                {ad.cards.length < 10 && <button type="button" className="amc-addcard" onClick={() => set({ cards: [...ad.cards, newCard()] })}>＋ Thêm thẻ</button>}
              </div>
            </Card>
          )}

          <Card title="Nội dung quảng cáo">
            <Field label="Văn bản chính" hint="message" help={`${ad.primaryText.length} ký tự · nên dưới 125 ký tự để không bị cắt.`}>
              <textarea className="amc-input" rows={4} value={ad.primaryText} onChange={e => set({ primaryText: e.target.value })} placeholder="Cho mọi người biết quảng cáo của bạn nói về điều gì" />
            </Field>
            {ad.format === "single" && (
              <div className="amc-grid2">
                <Field label="Tiêu đề" hint="name / title"><input className="amc-input" value={ad.headline} onChange={e => set({ headline: e.target.value })} placeholder="Viết tiêu đề ngắn" /></Field>
                <Field label="Mô tả" hint="description"><input className="amc-input" value={ad.description} onChange={e => set({ description: e.target.value })} placeholder="Thêm mô tả" /></Field>
              </div>
            )}
            <Field label="Nút kêu gọi hành động" hint="call_to_action.type">
              <select className="amc-select" value={ctas.includes(ad.cta) ? ad.cta : ctas[0]} onChange={e => set({ cta: e.target.value })}>{ctas.map(x => <option key={x} value={x}>{CTA_VI[x]}</option>)}</select>
            </Field>
          </Card>

          {dest === "WEBSITE" && (
            <Card title="Đích đến: Trang web">
              <Field label="URL trang web" hint="link"><input className="amc-input" value={ad.link} onChange={e => set({ link: e.target.value.trim() })} /></Field>
              <div className="amc-grid2">
                <Field label="Liên kết hiển thị" hint="caption"><input className="amc-input" placeholder="example.com" value={ad.displayLink} onChange={e => set({ displayLink: e.target.value })} /></Field>
                <Field label="Tham số URL" hint="url_tags"><input className="amc-input" value={ad.urlTags} onChange={e => set({ urlTags: e.target.value })} /></Field>
              </div>
            </Card>
          )}

          {dest === "MESSAGING" && (
            <Card title="Mẫu tin nhắn" hint="page_welcome_message (cấu trúc cần đối chiếu tài liệu)">
              <Field label="Lời chào"><textarea className="amc-input" rows={2} value={ad.greeting} onChange={e => set({ greeting: e.target.value })} /></Field>
              <Field label="Câu hỏi thường gặp (tối đa 4)">
                {ad.iceBreakers.map((q, i) => (
                  <div key={i} className="amc-inline mb">
                    <input className="amc-input" value={q} onChange={e => set({ iceBreakers: ad.iceBreakers.map((x, j) => (j === i ? e.target.value : x)) })} />
                    <button type="button" className="amc-btn" onClick={() => set({ iceBreakers: ad.iceBreakers.filter((_, j) => j !== i) })}>Xoá</button>
                  </div>
                ))}
                {ad.iceBreakers.length < 4 && <button type="button" className="amc-btn" onClick={() => set({ iceBreakers: [...ad.iceBreakers, ""] })}>＋ Thêm câu hỏi</button>}
              </Field>
            </Card>
          )}

          {dest === "ON_AD" && (
            <Card title="Biểu mẫu tức thì" hint="call_to_action.value.lead_gen_form_id">
              <select className="amc-select" value={ad.leadFormId} onChange={e => set({ leadFormId: e.target.value })}>
                <option value="">— Chọn biểu mẫu (dữ liệu mẫu) —</option>
                {LEAD_FORM_SAMPLE.map(f => <option key={f.id} value={f.id}>{f.name}</option>)}
              </select>
            </Card>
          )}

          {dest === "CALL" && (
            <Card title="Số điện thoại" hint="call_to_action.value.link = tel:">
              <input className="amc-input" value={ad.phone} onChange={e => set({ phone: e.target.value.replace(/[^\d+]/g, "") })} />
            </Card>
          )}

          {dest === "WEBSITE" && (
            <Card title="Theo dõi" hint="tracking_specs" right={<Toggle label="Theo dõi pixel" on={ad.pixelTracking} onChange={v => set({ pixelTracking: v })} />}>
              <p className="amc-help">{adset.pixelId ? `Theo dõi sự kiện trang web bằng ${assets.pixels.find(p => p.pixel_id === adset.pixelId)?.name ?? adset.pixelId}.` : "Chưa chọn Pixel ở nhóm quảng cáo."}</p>
            </Card>
          )}
        </>
      )}
    </>
  );
}
