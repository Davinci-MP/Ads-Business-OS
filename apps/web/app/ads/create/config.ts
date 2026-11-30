// Danh mục lựa chọn cho trình tạo quảng cáo.
// LƯU Ý: bảng ghép mục tiêu ↔ vị trí chuyển đổi ↔ mục tiêu hiệu quả, danh sách destination_type,
// offset tiền tệ và các ID mẫu (vị trí, ngôn ngữ, sở thích) là BẢN NHÁP — phải đối chiếu tài liệu
// Marketing API và dữ liệu /search trước khi nối ghi thật.

export const OBJECTIVES = [
  { key: "OUTCOME_AWARENESS", label: "Nhận biết", desc: "Hiển thị với nhiều người nhất có khả năng nhớ quảng cáo.", icon: "📣" },
  { key: "OUTCOME_TRAFFIC", label: "Lưu lượng truy cập", desc: "Đưa mọi người đến website, ứng dụng, tin nhắn hoặc cuộc gọi.", icon: "🖱️" },
  { key: "OUTCOME_ENGAGEMENT", label: "Lượt tương tác", desc: "Tăng tin nhắn, lượt xem video, tương tác bài viết, lượt thích Trang.", icon: "💬" },
  { key: "OUTCOME_LEADS", label: "Khách hàng tiềm năng", desc: "Thu thập thông tin qua biểu mẫu, tin nhắn, cuộc gọi, website.", icon: "🧲" },
  { key: "OUTCOME_APP_PROMOTION", label: "Quảng bá ứng dụng", desc: "Tìm người cài đặt và dùng ứng dụng.", icon: "📱" },
  { key: "OUTCOME_SALES", label: "Doanh số", desc: "Tìm người có khả năng mua hàng qua website, ứng dụng, tin nhắn.", icon: "🛍️" },
] as const;
export type Objective = (typeof OBJECTIVES)[number]["key"];

export type Destination = "NONE" | "WEBSITE" | "APP" | "MESSAGING" | "ON_AD" | "CALL" | "ON_POST" | "ON_PAGE" | "ON_VIDEO";

export const DESTINATION_LABEL: Record<Destination, { label: string; desc: string }> = {
  NONE: { label: "Không cần", desc: "Mục tiêu nhận biết không có vị trí chuyển đổi." },
  WEBSITE: { label: "Trang web", desc: "Đưa người xem tới website của bạn." },
  APP: { label: "Ứng dụng", desc: "Đưa người xem tới ứng dụng trên kho ứng dụng." },
  MESSAGING: { label: "Ứng dụng nhắn tin", desc: "Messenger, Instagram Direct, WhatsApp." },
  ON_AD: { label: "Biểu mẫu tức thì", desc: "Thu thông tin ngay trên quảng cáo." },
  CALL: { label: "Cuộc gọi", desc: "Người xem gọi trực tiếp cho bạn." },
  ON_POST: { label: "Trên quảng cáo (bài viết)", desc: "Tương tác với bài viết quảng cáo." },
  ON_PAGE: { label: "Trang Facebook", desc: "Tăng lượt thích / theo dõi Trang." },
  ON_VIDEO: { label: "Trên quảng cáo (video)", desc: "Tăng lượt xem video." },
};

export const DESTINATIONS_BY_OBJECTIVE: Record<Objective, Destination[]> = {
  OUTCOME_AWARENESS: ["NONE"],
  OUTCOME_TRAFFIC: ["WEBSITE", "APP", "MESSAGING", "CALL"],
  OUTCOME_ENGAGEMENT: ["MESSAGING", "ON_VIDEO", "ON_POST", "ON_PAGE", "WEBSITE", "CALL"],
  OUTCOME_LEADS: ["ON_AD", "WEBSITE", "MESSAGING", "CALL"],
  OUTCOME_APP_PROMOTION: ["APP"],
  OUTCOME_SALES: ["WEBSITE", "APP", "MESSAGING", "CALL"],
};

export const GOAL_LABEL: Record<string, string> = {
  REACH: "Tối đa hóa lượt tiếp cận",
  IMPRESSIONS: "Tối đa hóa lượt hiển thị",
  AD_RECALL_LIFT: "Tối đa hóa mức độ nhớ quảng cáo",
  THRUPLAY: "Tối đa hóa lượt ThruPlay",
  TWO_SECOND_CONTINUOUS_VIDEO_VIEWS: "Tối đa hóa lượt xem video liên tục 2 giây",
  LINK_CLICKS: "Tối đa hóa lượt click vào liên kết",
  LANDING_PAGE_VIEWS: "Tối đa hóa lượt xem trang đích",
  CONVERSATIONS: "Tối đa hóa số cuộc trò chuyện",
  POST_ENGAGEMENT: "Tối đa hóa lượt tương tác với bài viết",
  PAGE_LIKES: "Tối đa hóa lượt thích Trang",
  LEAD_GENERATION: "Tối đa hóa số khách hàng tiềm năng",
  QUALITY_LEAD: "Tối đa hóa khách hàng tiềm năng chất lượng",
  QUALITY_CALL: "Tối đa hóa số cuộc gọi",
  OFFSITE_CONVERSIONS: "Tối đa hóa số lượt chuyển đổi",
  VALUE: "Tối đa hóa giá trị chuyển đổi",
  APP_INSTALLS: "Tối đa hóa lượt cài đặt ứng dụng",
};

const G = (o: Objective, d: Destination) => `${o}|${d}`;
export const GOALS: Record<string, string[]> = {
  [G("OUTCOME_AWARENESS", "NONE")]: ["REACH", "IMPRESSIONS", "AD_RECALL_LIFT", "THRUPLAY"],
  [G("OUTCOME_TRAFFIC", "WEBSITE")]: ["LANDING_PAGE_VIEWS", "LINK_CLICKS", "IMPRESSIONS", "REACH"],
  [G("OUTCOME_TRAFFIC", "APP")]: ["LINK_CLICKS"],
  [G("OUTCOME_TRAFFIC", "MESSAGING")]: ["LINK_CLICKS"],
  [G("OUTCOME_TRAFFIC", "CALL")]: ["QUALITY_CALL"],
  [G("OUTCOME_ENGAGEMENT", "MESSAGING")]: ["CONVERSATIONS", "LINK_CLICKS"],
  [G("OUTCOME_ENGAGEMENT", "ON_VIDEO")]: ["THRUPLAY", "TWO_SECOND_CONTINUOUS_VIDEO_VIEWS"],
  [G("OUTCOME_ENGAGEMENT", "ON_POST")]: ["POST_ENGAGEMENT", "IMPRESSIONS", "REACH"],
  [G("OUTCOME_ENGAGEMENT", "ON_PAGE")]: ["PAGE_LIKES"],
  [G("OUTCOME_ENGAGEMENT", "WEBSITE")]: ["OFFSITE_CONVERSIONS", "LANDING_PAGE_VIEWS", "LINK_CLICKS"],
  [G("OUTCOME_ENGAGEMENT", "CALL")]: ["QUALITY_CALL"],
  [G("OUTCOME_LEADS", "ON_AD")]: ["LEAD_GENERATION", "QUALITY_LEAD"],
  [G("OUTCOME_LEADS", "WEBSITE")]: ["OFFSITE_CONVERSIONS", "LANDING_PAGE_VIEWS", "LINK_CLICKS"],
  [G("OUTCOME_LEADS", "MESSAGING")]: ["LEAD_GENERATION", "CONVERSATIONS"],
  [G("OUTCOME_LEADS", "CALL")]: ["QUALITY_CALL"],
  [G("OUTCOME_APP_PROMOTION", "APP")]: ["APP_INSTALLS", "LINK_CLICKS"],
  [G("OUTCOME_SALES", "WEBSITE")]: ["OFFSITE_CONVERSIONS", "VALUE", "LANDING_PAGE_VIEWS", "LINK_CLICKS"],
  [G("OUTCOME_SALES", "APP")]: ["OFFSITE_CONVERSIONS", "VALUE"],
  [G("OUTCOME_SALES", "MESSAGING")]: ["CONVERSATIONS", "OFFSITE_CONVERSIONS"],
  [G("OUTCOME_SALES", "CALL")]: ["QUALITY_CALL"],
};
export const goalsFor = (o: Objective, d: Destination) => GOALS[G(o, d)] ?? ["LINK_CLICKS"];

// Mục tiêu hiệu quả có thể chọn sự kiện tính phí khác IMPRESSIONS
export const BILLING_OPTIONS: Record<string, string[]> = {
  LINK_CLICKS: ["IMPRESSIONS", "LINK_CLICKS"],
  THRUPLAY: ["IMPRESSIONS", "THRUPLAY"],
};
export const BILLING_LABEL: Record<string, string> = {
  IMPRESSIONS: "Lượt hiển thị", LINK_CLICKS: "Lượt click vào liên kết (CPC)", THRUPLAY: "ThruPlay",
};

export const CONVERSION_GOALS = ["OFFSITE_CONVERSIONS", "VALUE"];

export const PIXEL_EVENTS = [
  { key: "PURCHASE", label: "Mua hàng" }, { key: "ADD_TO_CART", label: "Thêm vào giỏ" },
  { key: "INITIATED_CHECKOUT", label: "Bắt đầu thanh toán" }, { key: "ADD_PAYMENT_INFO", label: "Thêm thông tin thanh toán" },
  { key: "LEAD", label: "Khách hàng tiềm năng" }, { key: "COMPLETE_REGISTRATION", label: "Hoàn tất đăng ký" },
  { key: "CONTACT", label: "Liên hệ" }, { key: "CONTENT_VIEW", label: "Xem nội dung" }, { key: "SEARCH", label: "Tìm kiếm" },
];

export const ATTRIBUTION_OPTIONS = [
  { key: "7c1v", label: "7 ngày sau khi click hoặc 1 ngày sau khi xem", spec: [{ event_type: "CLICK_THROUGH", window_days: 7 }, { event_type: "VIEW_THROUGH", window_days: 1 }] },
  { key: "7c", label: "7 ngày sau khi click", spec: [{ event_type: "CLICK_THROUGH", window_days: 7 }] },
  { key: "1c1v", label: "1 ngày sau khi click hoặc 1 ngày sau khi xem", spec: [{ event_type: "CLICK_THROUGH", window_days: 1 }, { event_type: "VIEW_THROUGH", window_days: 1 }] },
  { key: "1c", label: "1 ngày sau khi click", spec: [{ event_type: "CLICK_THROUGH", window_days: 1 }] },
];

export const SPECIAL_CATS = [
  { key: "CREDIT", label: "Tín dụng / sản phẩm tài chính" },
  { key: "EMPLOYMENT", label: "Việc làm" },
  { key: "HOUSING", label: "Nhà ở" },
  { key: "ISSUES_ELECTIONS_POLITICS", label: "Vấn đề xã hội, bầu cử hoặc chính trị" },
];

export const BID_STRATEGIES = [
  { key: "LOWEST_COST_WITHOUT_CAP", label: "Số lượng cao nhất", desc: "Chi tiêu hết ngân sách để có nhiều kết quả nhất." },
  { key: "COST_CAP", label: "Mục tiêu chi phí trên mỗi kết quả", desc: "Giữ chi phí trung bình quanh mức bạn đặt." },
  { key: "LOWEST_COST_WITH_BID_CAP", label: "Giới hạn giá thầu", desc: "Đặt mức giá thầu tối đa trong mỗi phiên đấu giá." },
  { key: "LOWEST_COST_WITH_MIN_ROAS", label: "ROAS tối thiểu", desc: "Chỉ dùng cho mục tiêu giá trị chuyển đổi." },
];
export const BID_NEEDS_AMOUNT = ["COST_CAP", "LOWEST_COST_WITH_BID_CAP"];

export const CTA_VI: Record<string, string> = {
  LEARN_MORE: "Tìm hiểu thêm", SHOP_NOW: "Mua ngay", SIGN_UP: "Đăng ký", CONTACT_US: "Liên hệ với chúng tôi",
  MESSAGE_PAGE: "Gửi tin nhắn", WHATSAPP_MESSAGE: "Gửi tin nhắn WhatsApp", INSTAGRAM_MESSAGE: "Gửi tin nhắn Instagram",
  ORDER_NOW: "Đặt hàng ngay", GET_OFFER: "Nhận ưu đãi", GET_QUOTE: "Nhận báo giá", SUBSCRIBE: "Đăng ký theo dõi",
  APPLY_NOW: "Ứng tuyển ngay", DOWNLOAD: "Tải xuống", BOOK_TRAVEL: "Đặt ngay", CALL_NOW: "Gọi ngay",
  INSTALL_MOBILE_APP: "Cài đặt", USE_APP: "Dùng ứng dụng", WATCH_MORE: "Xem thêm", LIKE_PAGE: "Thích Trang", NO_BUTTON: "Không có nút",
};
export const CTAS_BY_DESTINATION: Record<Destination, string[]> = {
  NONE: ["NO_BUTTON", "LEARN_MORE", "SHOP_NOW", "CONTACT_US", "WATCH_MORE"],
  WEBSITE: ["LEARN_MORE", "SHOP_NOW", "ORDER_NOW", "SIGN_UP", "GET_OFFER", "GET_QUOTE", "SUBSCRIBE", "APPLY_NOW", "BOOK_TRAVEL", "CONTACT_US", "DOWNLOAD"],
  APP: ["INSTALL_MOBILE_APP", "USE_APP", "DOWNLOAD", "SHOP_NOW", "LEARN_MORE"],
  MESSAGING: ["MESSAGE_PAGE", "WHATSAPP_MESSAGE", "INSTAGRAM_MESSAGE", "LEARN_MORE", "SHOP_NOW", "ORDER_NOW"],
  ON_AD: ["SIGN_UP", "APPLY_NOW", "GET_QUOTE", "LEARN_MORE", "SUBSCRIBE", "GET_OFFER"],
  CALL: ["CALL_NOW"],
  ON_POST: ["NO_BUTTON", "LEARN_MORE", "SHOP_NOW", "MESSAGE_PAGE"],
  ON_PAGE: ["LIKE_PAGE"],
  ON_VIDEO: ["NO_BUTTON", "WATCH_MORE", "LEARN_MORE", "SHOP_NOW"],
};

export const PLATFORMS: { key: string; label: string; field: string; positions: { key: string; label: string }[] }[] = [
  { key: "facebook", label: "Facebook", field: "facebook_positions", positions: [{ key: "feed", label: "Bảng feed" }, { key: "profile_feed", label: "Feed trang cá nhân" }, { key: "story", label: "Tin" }, { key: "facebook_reels", label: "Reels" }, { key: "marketplace", label: "Marketplace" }, { key: "video_feeds", label: "Video feed" }, { key: "right_hand_column", label: "Cột bên phải" }, { key: "search", label: "Kết quả tìm kiếm" }, { key: "instream_video", label: "Video trong luồng" }] },
  { key: "instagram", label: "Instagram", field: "instagram_positions", positions: [{ key: "stream", label: "Bảng feed" }, { key: "profile_feed", label: "Feed trang cá nhân" }, { key: "story", label: "Tin" }, { key: "reels", label: "Reels" }, { key: "explore", label: "Khám phá" }, { key: "explore_home", label: "Trang chủ Khám phá" }, { key: "ig_search", label: "Kết quả tìm kiếm" }] },
  { key: "messenger", label: "Messenger", field: "messenger_positions", positions: [{ key: "messenger_home", label: "Hộp thư" }, { key: "story", label: "Tin" }, { key: "sponsored_messages", label: "Tin nhắn được tài trợ" }] },
  { key: "audience_network", label: "Audience Network", field: "audience_network_positions", positions: [{ key: "classic", label: "Gốc, biểu ngữ, xen kẽ" }, { key: "rewarded_video", label: "Video có tặng thưởng" }] },
];

export const LOCATION_TYPES = [
  { key: "home_recent", label: "Người sống hoặc ở gần đây tại vị trí này", value: ["home", "recent"] },
  { key: "home", label: "Người sống tại vị trí này", value: ["home"] },
  { key: "recent", label: "Người ở gần đây tại vị trí này", value: ["recent"] },
  { key: "travel_in", label: "Người đi du lịch tới vị trí này", value: ["travel_in"] },
];

export type GeoItem = { type: "country" | "region" | "city"; key: string; name: string; sub?: string };
// Dữ liệu MẪU — bản thật lấy key từ GET /search?type=adgeolocation
export const GEO_SAMPLE: GeoItem[] = [
  { type: "country", key: "VN", name: "Việt Nam", sub: "Quốc gia" },
  { type: "country", key: "US", name: "Hoa Kỳ", sub: "Quốc gia" },
  { type: "country", key: "TH", name: "Thái Lan", sub: "Quốc gia" },
  { type: "country", key: "PH", name: "Philippines", sub: "Quốc gia" },
  { type: "country", key: "ID", name: "Indonesia", sub: "Quốc gia" },
  { type: "country", key: "MY", name: "Malaysia", sub: "Quốc gia" },
  { type: "country", key: "KH", name: "Campuchia", sub: "Quốc gia" },
  { type: "country", key: "JP", name: "Nhật Bản", sub: "Quốc gia" },
  { type: "region", key: "3005", name: "Hà Nội", sub: "Tỉnh/thành · Việt Nam (mẫu)" },
  { type: "region", key: "3006", name: "TP. Hồ Chí Minh", sub: "Tỉnh/thành · Việt Nam (mẫu)" },
  { type: "region", key: "3007", name: "Đà Nẵng", sub: "Tỉnh/thành · Việt Nam (mẫu)" },
  { type: "region", key: "3008", name: "Hải Phòng", sub: "Tỉnh/thành · Việt Nam (mẫu)" },
  { type: "region", key: "3009", name: "Cần Thơ", sub: "Tỉnh/thành · Việt Nam (mẫu)" },
  { type: "city", key: "1001", name: "Biên Hòa", sub: "Thành phố · Đồng Nai (mẫu)" },
  { type: "city", key: "1002", name: "Thủ Dầu Một", sub: "Thành phố · Bình Dương (mẫu)" },
  { type: "city", key: "1003", name: "Nha Trang", sub: "Thành phố · Khánh Hòa (mẫu)" },
  { type: "city", key: "1004", name: "Vinh", sub: "Thành phố · Nghệ An (mẫu)" },
];

// Dữ liệu MẪU — bản thật lấy từ GET /search?type=adlocale
export const LOCALES = [
  { key: 27, name: "Tiếng Việt (mẫu)" }, { key: 6, name: "Tiếng Anh (Mỹ) (mẫu)" }, { key: 24, name: "Tiếng Anh (Anh) (mẫu)" },
  { key: 1001, name: "Tiếng Trung (mẫu)" }, { key: 1002, name: "Tiếng Thái (mẫu)" }, { key: 1003, name: "Tiếng Hàn (mẫu)" },
];

export type InterestItem = { id: string; name: string; kind: "interests" | "behaviors" | "demographics"; size?: string };
// Dữ liệu MẪU — bản thật lấy từ GET /search?type=adinterest / adTargetingCategory
export const INTEREST_SAMPLE: InterestItem[] = [
  { id: "6003107902433", name: "Mua sắm trực tuyến", kind: "interests", size: "12–15 triệu" },
  { id: "6003139266461", name: "Thời trang", kind: "interests", size: "20–24 triệu" },
  { id: "6003384248805", name: "Làm đẹp", kind: "interests", size: "15–18 triệu" },
  { id: "6003020834693", name: "Du lịch", kind: "interests", size: "18–21 triệu" },
  { id: "6003349442621", name: "Công nghệ", kind: "interests", size: "14–17 triệu" },
  { id: "6003397425735", name: "Ẩm thực", kind: "interests", size: "22–26 triệu" },
  { id: "6003012317397", name: "Bất động sản", kind: "interests", size: "5–6 triệu" },
  { id: "6003263791114", name: "Mẹ và bé", kind: "interests", size: "6–7 triệu" },
  { id: "6002714895372", name: "Người dùng thiết bị di động 4G", kind: "behaviors", size: "30–35 triệu" },
  { id: "6015559470583", name: "Mua sắm tương tác (Engaged shoppers)", kind: "behaviors", size: "10–12 triệu" },
  { id: "6002714898572", name: "Chủ doanh nghiệp nhỏ", kind: "demographics", size: "2–3 triệu" },
  { id: "6003050210972", name: "Đã kết hôn", kind: "demographics", size: "8–10 triệu" },
];
export const INTEREST_KIND_VI = { interests: "Sở thích", behaviors: "Hành vi", demographics: "Nhân khẩu học" } as const;

// Dữ liệu MẪU — bản thật lấy từ GET /act_{id}/customaudiences
export const CUSTOM_AUDIENCE_SAMPLE = [
  { id: "238000000000001", name: "Khách đã mua 180 ngày", kind: "Tùy chỉnh · Danh sách khách hàng" },
  { id: "238000000000002", name: "Người xem trang web 30 ngày", kind: "Tùy chỉnh · Trang web" },
  { id: "238000000000003", name: "Người nhắn tin Trang 90 ngày", kind: "Tùy chỉnh · Tương tác" },
  { id: "238000000000004", name: "Tương tự 1% – Khách đã mua (VN)", kind: "Tương tự" },
];

// Dữ liệu MẪU — bản thật lấy từ GET /{page_id}/leadgen_forms
export const LEAD_FORM_SAMPLE = [
  { id: "910000000000001", name: "Form đăng ký tư vấn" },
  { id: "910000000000002", name: "Form nhận báo giá" },
];

// Dữ liệu MẪU — bản thật lấy từ GET /{page_id}/instagram_accounts hoặc page_backed_instagram_accounts
export const IG_SAMPLE = [{ id: "178400000000001", name: "@cuahang.mau" }];

export const SAMPLE_ACCOUNTS = [
  { act_id: "act_100000000000001", name: "TKQC Mẫu 01", currency: "VND", via_profile_id: 0, status_dot: "LIVE" },
  { act_id: "act_100000000000002", name: "TKQC Mẫu 02", currency: "USD", via_profile_id: 0, status_dot: "LIVE" },
];
export const SAMPLE_PAGES = [{ page_id: "100000000000101", name: "Fanpage Mẫu", via_profile_id: 0 }, { page_id: "100000000000102", name: "Cửa hàng Mẫu", via_profile_id: 0 }];
export const SAMPLE_PIXELS = [{ pixel_id: "200000000000001", name: "Pixel Mẫu", accounts: [] as { act_id: string }[] }];

// Tiền tệ không có đơn vị con trên Meta (offset = 1). Danh sách cần xác nhận với bảng tiền tệ chính thức.
export const ZERO_DECIMAL_CURRENCIES = ["VND", "JPY", "KRW", "IDR", "CLP", "COP", "CRC", "HUF", "ISK", "PYG", "TWD"];

export const DAYS_VI = ["CN", "T2", "T3", "T4", "T5", "T6", "T7"]; // index = days[] của adset_schedule (0 = Chủ nhật)
