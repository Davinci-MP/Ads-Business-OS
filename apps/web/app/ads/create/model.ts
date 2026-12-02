// Mô hình dữ liệu, kiểm tra và dựng payload cho trình tạo quảng cáo (chỉ phía giao diện).

import {
  ATTRIBUTION_OPTIONS, BID_NEEDS_AMOUNT, CONVERSION_GOALS, CTAS_BY_DESTINATION, DESTINATIONS_BY_OBJECTIVE,
  Destination, GeoItem, INTEREST_SAMPLE, InterestItem, LOCATION_TYPES, OBJECTIVES, Objective, PLATFORMS,
  ZERO_DECIMAL_CURRENCIES, goalsFor, BILLING_OPTIONS,
} from "./config";

export type BudgetType = "daily" | "lifetime";
export type Media = { url: string; kind: "image" | "video"; name: string };
export type Card = { id: string; media: Media | null; headline: string; description: string; link: string };
export type GeoSel = GeoItem & { radius?: number };

export type Campaign = {
  name: string; objective: Objective; specialCats: string[]; specialCountries: string[]; buyingType: "AUCTION" | "RESERVED";
  cbo: boolean; budgetType: BudgetType; budget: string; bidStrategy: string; spendCap: string;
};

export type AdSet = {
  savedTargeting?: Record<string, unknown>;
  id: string; name: string;
  destination: Destination; msgApps: { messenger: boolean; instagram: boolean; whatsapp: boolean }; whatsappNumber: string;
  goal: string; billing: string; pageId: string; pixelId: string; pixelEvent: string; appId: string; appStoreUrl: string;
  attribution: string; bidAmount: string; minRoas: string;
  budgetType: BudgetType; budget: string; start: string; end: string; hasEnd: boolean;
  dayparting: boolean; scheduleDays: number[]; scheduleFrom: string; scheduleTo: string;
  freqCap: boolean; freqImpressions: number; freqDays: number;
  customInclude: string[]; customExclude: string[];
  geoInclude: GeoSel[]; geoExclude: GeoSel[]; locationType: string;
  ageMin: number; ageMax: number; gender: "all" | "male" | "female"; locales: number[];
  interests: InterestItem[]; narrow: InterestItem[]; excluded: InterestItem[];
  advantageAudience: boolean;
  advantagePlacements: boolean; devices: ("mobile" | "desktop")[]; platforms: Record<string, string[]>;
  ads: Ad[];
};

export type Ad = {
  id: string; name: string; pageId: string; igId: string;
  source: "new" | "existing"; postId: string;
  format: "single" | "carousel"; media: Media | null; cards: Card[];
  primaryText: string; headline: string; description: string; cta: string;
  link: string; displayLink: string; urlTags: string;
  greeting: string; iceBreakers: string[];
  leadFormId: string; phone: string;
  pixelTracking: boolean;
};

export type Draft = { accountId: string; campaign: Campaign; adsets: AdSet[] };

export type Sel = { kind: "campaign" } | { kind: "adset"; s: string } | { kind: "ad"; s: string; a: string };

export const uid = () => Math.random().toString(36).slice(2, 10);

export const tomorrowLocal = () => {
  const d = new Date(); d.setDate(d.getDate() + 1);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T00:00`;
};

const objLabel = (o: Objective) => OBJECTIVES.find(x => x.key === o)!.label;

export function newAd(objective: Objective, destination: Destination, pageId: string, n = 1): Ad {
  return {
    id: uid(), name: `Quảng cáo ${objLabel(objective)} ${n}`, pageId, igId: "",
    source: "new", postId: "", format: "single", media: null,
    cards: [newCard(), newCard()],
    primaryText: "", headline: "", description: "", cta: CTAS_BY_DESTINATION[destination][0],
    link: "https://", displayLink: "", urlTags: "utm_source=facebook&utm_medium=paid&utm_campaign={{campaign.name}}",
    greeting: "Xin chào! Chúng tôi có thể giúp gì cho bạn?", iceBreakers: ["Tôi muốn biết giá", "Còn hàng không?"],
    leadFormId: "", phone: "+84", pixelTracking: true,
  };
}
export const newCard = (): Card => ({ id: uid(), media: null, headline: "", description: "", link: "" });

export function newAdSet(objective: Objective, pageId: string, pixelId: string, n = 1): AdSet {
  const destination = DESTINATIONS_BY_OBJECTIVE[objective][0];
  const goal = goalsFor(objective, destination)[0];
  return {
    id: uid(), name: `Nhóm quảng cáo ${objLabel(objective)} ${n}`,
    destination, msgApps: { messenger: true, instagram: false, whatsapp: false }, whatsappNumber: "",
    goal, billing: "IMPRESSIONS", pageId, pixelId, pixelEvent: "PURCHASE", appId: "", appStoreUrl: "",
    attribution: "7c1v", bidAmount: "", minRoas: "",
    budgetType: "daily", budget: "", start: tomorrowLocal(), end: "", hasEnd: false,
    dayparting: false, scheduleDays: [0, 1, 2, 3, 4, 5, 6], scheduleFrom: "08:00", scheduleTo: "22:00",
    freqCap: false, freqImpressions: 2, freqDays: 7,
    customInclude: [], customExclude: [],
    geoInclude: [{ type: "country", key: "VN", name: "Việt Nam", sub: "Quốc gia" }], geoExclude: [], locationType: "home_recent",
    ageMin: 18, ageMax: 65, gender: "all", locales: [],
    interests: [], narrow: [], excluded: [],
    advantageAudience: true,
    advantagePlacements: true, devices: ["mobile", "desktop"],
    platforms: Object.fromEntries(PLATFORMS.map(p => [p.key, p.positions.map(x => x.key)])),
    ads: [newAd(objective, destination, pageId, 1)],
  };
}

export function newDraft(accountId: string, pageId: string, pixelId: string): Draft {
  const objective: Objective = "OUTCOME_ENGAGEMENT";
  return {
    accountId,
    campaign: { name: `Chiến dịch ${objLabel(objective)} mới`, objective, specialCats: [], specialCountries: ["VN"], buyingType: "AUCTION", cbo: true, budgetType: "daily", budget: "", bidStrategy: "LOWEST_COST_WITHOUT_CAP", spendCap: "" },
    adsets: [newAdSet(objective, pageId, pixelId, 1)],
  };
}

// ---------- Tiền ----------
export const isZeroDecimal = (c: string) => ZERO_DECIMAL_CURRENCIES.includes(c.toUpperCase());

// Số tiền nhập → đơn vị nhỏ nhất (chuỗi số nguyên), không dùng float.
export function toMinorUnits(raw: string, currency: string): string | null {
  const s = raw.replace(/[\s,]/g, "");
  if (!/^\d+(\.\d+)?$/.test(s)) return null;
  const [int, frac = ""] = s.split(".");
  let v: bigint;
  if (isZeroDecimal(currency)) {
    if (frac && /[^0]/.test(frac)) return null;
    v = BigInt(int);
  } else {
    if (frac.length > 2) return null;
    v = BigInt(int + frac.padEnd(2, "0"));
  }
  return v > BigInt(0) ? String(v) : null;
}

export function formatMoney(raw: string, currency: string) {
  const s = raw.replace(/[\s,]/g, "");
  if (!s) return "—";
  const [int, frac] = s.split(".");
  return isZeroDecimal(currency)
    ? `${int.replace(/\B(?=(\d{3})+(?!\d))/g, ".")} ${currency === "VND" ? "₫" : currency}`
    : `${int.replace(/\B(?=(\d{3})+(?!\d))/g, ",")}${frac ? "." + frac : ""} ${currency}`;
}

export const toMetaTime = (local: string) => (local ? `${local.replace("T", " ")}:00+07:00` : undefined);
const minutes = (hhmm: string) => { const [h, m] = hhmm.split(":").map(Number); return h * 60 + m; };

// ---------- Suy luận ----------
export function messagingDestinationType(m: AdSet["msgApps"]) {
  const k = [m.instagram && "INSTAGRAM_DIRECT", m.messenger && "MESSENGER", m.whatsapp && "WHATSAPP"].filter(Boolean) as string[];
  if (k.length === 0) return null;
  if (k.length === 1) return k[0];
  return `MESSAGING_${k.join("_")}`;
}

export function destinationType(a: AdSet): string | undefined {
  switch (a.destination) {
    case "NONE": return undefined;
    case "MESSAGING": return messagingDestinationType(a.msgApps) ?? undefined;
    case "CALL": return "PHONE_CALL";
    default: return a.destination;
  }
}

export const usesLifetime = (c: Campaign, a: AdSet) => (c.cbo ? c.budgetType : a.budgetType) === "lifetime";

// ---------- Kiểm tra ----------
export type Issue = { node: string; msg: string };

export function validate(d: Draft, currency: string): Issue[] {
  const out: Issue[] = [];
  const c = d.campaign;
  const push = (node: string, msg: string) => out.push({ node, msg });
  if (!c.name.trim()) push("campaign", "Chưa đặt tên chiến dịch.");
  if (c.cbo && !toMinorUnits(c.budget, currency)) push("campaign", `Nhập ngân sách chiến dịch hợp lệ (${currency}).`);
  if (c.spendCap && !toMinorUnits(c.spendCap, currency)) push("campaign", "Giới hạn chi tiêu không hợp lệ.");
  if (c.specialCats.length && c.specialCountries.length === 0) push("campaign", "Danh mục đặc biệt cần chọn quốc gia áp dụng.");
  if (c.bidStrategy === "LOWEST_COST_WITH_MIN_ROAS" && d.adsets.some(a => a.goal !== "VALUE")) push("campaign", "ROAS tối thiểu chỉ dùng với mục tiêu Giá trị chuyển đổi.");
  if (d.adsets.length === 0) push("campaign", "Cần ít nhất một nhóm quảng cáo.");

  for (const a of d.adsets) {
    const n = `adset:${a.id}`;
    if (!a.name.trim()) push(n, "Chưa đặt tên nhóm quảng cáo.");
    if (a.destination === "MESSAGING" && !messagingDestinationType(a.msgApps)) push(n, "Chọn ít nhất một ứng dụng nhắn tin.");
    if (a.destination === "MESSAGING" && a.msgApps.whatsapp && !/^\+\d{8,15}$/.test(a.whatsappNumber)) push(n, "Số WhatsApp phải ở dạng +84xxxxxxxxx.");
    if (["MESSAGING", "ON_AD", "CALL", "ON_PAGE", "ON_POST"].includes(a.destination) && !a.pageId) push(n, "Chọn Trang Facebook.");
    if (CONVERSION_GOALS.includes(a.goal) && a.destination === "WEBSITE" && !a.pixelId) push(n, "Mục tiêu chuyển đổi cần chọn Pixel.");
    if (a.destination === "APP" && (!a.appId || !/^https:\/\//.test(a.appStoreUrl))) push(n, "Nhập ID ứng dụng và link kho ứng dụng (https://).");
    if (!c.cbo && !toMinorUnits(a.budget, currency)) push(n, `Nhập ngân sách nhóm hợp lệ (${currency}).`);
    if (usesLifetime(c, a) && !(a.hasEnd && a.end)) push(n, "Ngân sách trọn đời cần có ngày kết thúc.");
    if (BID_NEEDS_AMOUNT.includes(c.bidStrategy) && !toMinorUnits(a.bidAmount, currency)) push(n, "Chiến lược giá thầu này cần nhập số tiền.");
    if (c.bidStrategy === "LOWEST_COST_WITH_MIN_ROAS" && !/^\d+(\.\d{1,4})?$/.test(a.minRoas)) push(n, "Nhập ROAS tối thiểu (ví dụ 1.5).");
    if (!a.start) push(n, "Chọn ngày bắt đầu.");
    if (a.hasEnd && a.end && a.end <= a.start) push(n, "Ngày kết thúc phải sau ngày bắt đầu.");
    if (a.dayparting && !usesLifetime(c, a)) push(n, "Lịch chạy theo giờ chỉ dùng với ngân sách trọn đời.");
    if (a.dayparting && (a.scheduleDays.length === 0 || minutes(a.scheduleTo) <= minutes(a.scheduleFrom))) push(n, "Lịch chạy theo giờ chưa hợp lệ.");
    if (a.geoInclude.length === 0) push(n, "Chọn ít nhất một vị trí.");
    if (a.ageMin > a.ageMax) push(n, "Tuổi tối thiểu lớn hơn tuổi tối đa.");
    if (c.specialCats.length && (a.ageMin !== 18 || a.ageMax !== 65 || a.gender !== "all")) push(n, "Danh mục đặc biệt: không được giới hạn tuổi hoặc giới tính.");
    if (!a.advantagePlacements && Object.values(a.platforms).every(x => x.length === 0)) push(n, "Chọn ít nhất một vị trí quảng cáo.");
    if (a.devices.length === 0) push(n, "Chọn ít nhất một loại thiết bị.");
    if (a.ads.length === 0) push(n, "Nhóm cần ít nhất một quảng cáo.");

    for (const ad of a.ads) {
      const m = `ad:${ad.id}`;
      if (!ad.name.trim()) push(m, "Chưa đặt tên quảng cáo.");
      if (!ad.pageId) push(m, "Chọn Trang Facebook.");
      if (ad.source === "existing") {
        if (!/^\d{5,}$/.test(ad.postId)) push(m, "Nhập ID bài viết (chỉ gồm số).");
        continue;
      }
      if (ad.format === "single" && !ad.media) push(m, "Chọn ảnh hoặc video.");
      if (ad.format === "carousel") {
        if (ad.cards.length < 2) push(m, "Băng chuyền cần ít nhất 2 thẻ.");
        if (ad.cards.some(x => !x.media)) push(m, "Mỗi thẻ băng chuyền cần ảnh hoặc video.");
        if (a.destination === "WEBSITE" && ad.cards.some(x => x.link && !/^https:\/\/\S+\.\S+/.test(x.link))) push(m, "Link thẻ băng chuyền phải bắt đầu bằng https://");
      }
      if (!ad.primaryText.trim()) push(m, "Chưa nhập văn bản chính.");
      if (a.destination === "WEBSITE" && !/^https:\/\/\S+\.\S+/.test(ad.link)) push(m, "URL trang web phải bắt đầu bằng https://");
      if (a.destination === "ON_AD" && !ad.leadFormId) push(m, "Chọn biểu mẫu tức thì.");
      if (a.destination === "CALL" && !/^\+\d{8,15}$/.test(ad.phone)) push(m, "Số điện thoại phải ở dạng +84xxxxxxxxx.");
      if (a.destination === "MESSAGING" && !ad.greeting.trim()) push(m, "Nhập lời chào trong mẫu tin nhắn.");
    }
  }
  return out;
}

// ---------- Dựng payload ----------
export type Req = { node: string; endpoint: string; body: Record<string, unknown> };

const interestGroup = (items: InterestItem[]) => {
  const g: Record<string, { id: string; name: string }[]> = {};
  for (const i of items) (g[i.kind] ??= []).push({ id: i.id, name: i.name });
  return g;
};

function geoSpec(list: GeoSel[]) {
  const g: Record<string, unknown> = {};
  const countries = list.filter(x => x.type === "country").map(x => x.key);
  const regions = list.filter(x => x.type === "region").map(x => ({ key: x.key }));
  const cities = list.filter(x => x.type === "city").map(x => ({ key: x.key, radius: x.radius ?? 10, distance_unit: "kilometer" }));
  if (countries.length) g.countries = countries;
  if (regions.length) g.regions = regions;
  if (cities.length) g.cities = cities;
  return g;
}

export function buildRequests(d: Draft, currency: string): Req[] {
  const c = d.campaign;
  const act = d.accountId;
  const reqs: Req[] = [];
  const budgetKey = (t: BudgetType) => (t === "daily" ? "daily_budget" : "lifetime_budget");

  const campaign: Record<string, unknown> = {
    name: c.name, objective: c.objective, status: "PAUSED", special_ad_categories: c.specialCats, buying_type: c.buyingType,
  };
  if (c.specialCats.length) campaign.special_ad_category_country = c.specialCountries;
  if (c.cbo) { campaign[budgetKey(c.budgetType)] = toMinorUnits(c.budget, currency); campaign.bid_strategy = c.bidStrategy; }
  else campaign.is_adset_budget_sharing_enabled = false;
  if (c.spendCap) campaign.spend_cap = toMinorUnits(c.spendCap, currency);
  reqs.push({ node: "campaign", endpoint: `POST /${act}/campaigns`, body: campaign });

  d.adsets.forEach((a, si) => {
    const targeting: Record<string, unknown> = {
      geo_locations: { ...geoSpec(a.geoInclude), location_types: LOCATION_TYPES.find(l => l.key === a.locationType)?.value },
      age_min: a.ageMin, age_max: a.ageMax,
    };
    if (a.geoExclude.length) targeting.excluded_geo_locations = geoSpec(a.geoExclude);
    if (a.gender !== "all") targeting.genders = [a.gender === "male" ? 1 : 2];
    if (a.locales.length) targeting.locales = a.locales;
    if (a.customInclude.length) targeting.custom_audiences = a.customInclude.map(id => ({ id }));
    if (a.customExclude.length) targeting.excluded_custom_audiences = a.customExclude.map(id => ({ id }));
    const flex = [a.interests, a.narrow].filter(x => x.length).map(interestGroup);
    if (flex.length) targeting.flexible_spec = flex;
    if (a.excluded.length) targeting.exclusions = interestGroup(a.excluded);
    targeting.targeting_automation = { advantage_audience: a.advantageAudience ? 1 : 0 };
    targeting.device_platforms = a.devices;
    if (!a.advantagePlacements) {
      const used = PLATFORMS.filter(p => a.platforms[p.key]?.length);
      targeting.publisher_platforms = used.map(p => p.key);
      for (const p of used) targeting[p.field] = a.platforms[p.key];
    }

    const adset: Record<string, unknown> = {
      name: a.name, campaign_id: "{campaign.id}", status: "PAUSED",
      optimization_goal: a.goal, billing_event: (BILLING_OPTIONS[a.goal] ?? ["IMPRESSIONS"]).includes(a.billing) ? a.billing : "IMPRESSIONS",
      targeting: a.savedTargeting ?? targeting, start_time: toMetaTime(a.start),
    };
    const dt = destinationType(a);
    if (dt) adset.destination_type = dt;
    if (a.hasEnd && a.end) adset.end_time = toMetaTime(a.end);
    if (!c.cbo) { adset[budgetKey(a.budgetType)] = toMinorUnits(a.budget, currency); adset.bid_strategy = c.bidStrategy; }
    if (BID_NEEDS_AMOUNT.includes(c.bidStrategy) && a.bidAmount) adset.bid_amount = toMinorUnits(a.bidAmount, currency);
    if (c.bidStrategy === "LOWEST_COST_WITH_MIN_ROAS" && a.minRoas) adset.bid_constraints = { roas_average_floor: Math.round(Number(a.minRoas) * 10000) };

    if (a.destination === "APP") adset.promoted_object = { application_id: a.appId, object_store_url: a.appStoreUrl, ...(CONVERSION_GOALS.includes(a.goal) ? { custom_event_type: a.pixelEvent } : {}) };
    else if (CONVERSION_GOALS.includes(a.goal)) adset.promoted_object = { pixel_id: a.pixelId, custom_event_type: a.pixelEvent };
    else if (a.destination === "MESSAGING" && a.msgApps.whatsapp) adset.promoted_object = { page_id: a.pageId, whatsapp_phone_number: a.whatsappNumber };
    else if (["MESSAGING", "ON_AD", "CALL", "ON_PAGE", "ON_POST"].includes(a.destination)) adset.promoted_object = { page_id: a.pageId };

    if (CONVERSION_GOALS.includes(a.goal)) adset.attribution_spec = ATTRIBUTION_OPTIONS.find(x => x.key === a.attribution)?.spec;
    if (a.dayparting && usesLifetime(c, a)) {
      adset.pacing_type = ["day_parting"];
      adset.adset_schedule = [{ start_minute: minutes(a.scheduleFrom), end_minute: minutes(a.scheduleTo), days: [...a.scheduleDays].sort() }];
    }
    if (a.freqCap && a.goal === "REACH") adset.frequency_control_specs = [{ event: "IMPRESSIONS", interval_days: a.freqDays, max_frequency: a.freqImpressions }];
    reqs.push({ node: `adset:${a.id}`, endpoint: `POST /${act}/adsets`, body: adset });

    a.ads.forEach((ad, ai) => {
      const ref = `adset${si + 1}.ad${ai + 1}`;
      let creative: Record<string, unknown>;
      if (ad.source === "existing") {
        creative = { name: `${ad.name} – creative`, object_story_id: `${ad.pageId}_${ad.postId}` };
      } else {
        const ctaValue: Record<string, unknown> = {};
        if (a.destination === "WEBSITE" || a.destination === "APP") ctaValue.link = a.destination === "APP" ? a.appStoreUrl : ad.link;
        if (a.destination === "ON_AD") ctaValue.lead_gen_form_id = ad.leadFormId;
        if (a.destination === "CALL") ctaValue.link = `tel:${ad.phone}`;
        if (a.destination === "MESSAGING") ctaValue.app_destination = a.msgApps.whatsapp && !a.msgApps.messenger ? "WHATSAPP" : a.msgApps.instagram && !a.msgApps.messenger ? "INSTAGRAM_DIRECT" : "MESSENGER";
        const allowed = CTAS_BY_DESTINATION[a.destination];
        const ctaType = allowed.includes(ad.cta) ? ad.cta : allowed[0];
        const cta = ctaType === "NO_BUTTON" ? undefined : { type: ctaType, ...(Object.keys(ctaValue).length ? { value: ctaValue } : {}) };
        const link = a.destination === "WEBSITE" ? ad.link
          : a.destination === "APP" ? a.appStoreUrl
          : a.destination === "MESSAGING" ? "https://fb.com/messenger_doc/"
          : `https://www.facebook.com/${ad.pageId}`;
        const welcome = a.destination === "MESSAGING"
          ? { page_welcome_message: JSON.stringify({ type: "VISUAL_EDITOR", version: 2, landing_screen_type: "welcome_message", media_type: "text", text_format: { customer_action_type: "ice_breakers", message: { text: ad.greeting, ice_breakers: ad.iceBreakers.filter(Boolean).map(t => ({ title: t, response: "" })) } } }) }
          : {};
        let spec: Record<string, unknown>;
        if (ad.format === "carousel") {
          spec = { link_data: { message: ad.primaryText, link, multi_share_optimized: true, child_attachments: ad.cards.map((x, i) => ({ ...(x.media?.kind === "video" ? { video_id: `{video:${ref}.card${i + 1}}` } : { image_hash: `{image:${ref}.card${i + 1}}` }), name: x.headline, description: x.description, link: x.link || link, ...(cta ? { call_to_action: cta } : {}) })), ...(cta ? { call_to_action: cta } : {}), ...welcome } };
        } else if (ad.media?.kind === "video") {
          spec = { video_data: { video_id: `{video:${ref}}`, image_url: `{thumbnail:${ref}}`, message: ad.primaryText, title: ad.headline, link_description: ad.description, ...(cta ? { call_to_action: cta } : {}), ...welcome } };
        } else {
          spec = { link_data: { image_hash: `{image:${ref}}`, message: ad.primaryText, link, name: ad.headline, description: ad.description, caption: ad.displayLink || undefined, ...(cta ? { call_to_action: cta } : {}), ...welcome } };
        }
        creative = { name: `${ad.name} – creative`, object_story_spec: { page_id: ad.pageId, ...(ad.igId ? { instagram_user_id: ad.igId } : {}), ...spec }, ...(ad.urlTags && a.destination === "WEBSITE" ? { url_tags: ad.urlTags } : {}) };
      }
      reqs.push({ node: `ad:${ad.id}`, endpoint: `POST /${act}/adcreatives`, body: creative });
      const adBody: Record<string, unknown> = { name: ad.name, adset_id: `{adset${si + 1}.id}`, creative: { creative_id: `{creative:${ref}}` }, status: "PAUSED" };
      if (ad.pixelTracking && a.pixelId && a.destination === "WEBSITE") adBody.tracking_specs = [{ "action.type": ["offsite_conversion"], fb_pixel: [a.pixelId] }];
      reqs.push({ node: `ad:${ad.id}`, endpoint: `POST /${act}/ads`, body: adBody });
    });
  });
  return reqs;
}

export const countUploads = (d: Draft) =>
  d.adsets.flatMap(a => a.ads).filter(ad => ad.source === "new").reduce((n, ad) => n + (ad.format === "carousel" ? ad.cards.length : ad.media ? 1 : 0), 0);

// Lưu nháp: bỏ URL blob (không còn hiệu lực sau khi tải lại trang)
export function serializeDraft(d: Draft) {
  const strip = (m: Media | null) => (m && m.url.startsWith("blob:") ? null : m);
  return JSON.stringify({ ...d, adsets: d.adsets.map(a => ({ ...a, ads: a.ads.map(ad => ({ ...ad, media: strip(ad.media), cards: ad.cards.map(c => ({ ...c, media: strip(c.media) })) })) })) });
}

export const searchInterests = (q: string, taken: InterestItem[]) =>
  INTEREST_SAMPLE.filter(i => !taken.some(t => t.id === i.id) && i.name.toLowerCase().includes(q.toLowerCase()));
