import type { MonoIconName } from "../mono-icon";
import type { WorkspaceArea, WorkspaceView } from "./types";

export type WorkspaceApp = {
  id: string;
  label: string;
  description: string;
  area: Exclude<WorkspaceArea, "HOME">;
  view: WorkspaceView;
  icon: MonoIconName;
  tone: string;
};

export const workspaceApps: WorkspaceApp[] = [
  { id: "accounts", label: "Quản lý TKQC", description: "Theo dõi trạng thái và thao tác theo từng tài khoản quảng cáo.", area: "ADS", view: "accounts", icon: "account", tone: "purple" },
  { id: "pixels", label: "Quản lý Pixel", description: "Xem Pixel Meta và các tài khoản quảng cáo được cấp quyền.", area: "ADS", view: "pixels", icon: "analytics", tone: "blue" },
  { id: "campaigns", label: "Quản lý Camp", description: "Quản lý chiến dịch, nhóm quảng cáo và quảng cáo theo TKQC.", area: "ADS", view: "campaigns", icon: "campaign", tone: "rose" },
  { id: "bm", label: "Quản lý BM", description: "Quản lý Business Manager và tài nguyên trong một giao diện.", area: "BM", view: "bm", icon: "business", tone: "emerald" },
  { id: "check-bm", label: "Check BM", description: "Xem trạng thái xác minh và tài sản liên quan của từng BM.", area: "BM", view: "bm", icon: "shield", tone: "blue" },
  { id: "sync-bm", label: "Đồng bộ BM", description: "Xem dữ liệu BM đã đồng bộ từ các hồ sơ Facebook.", area: "BM", view: "bm", icon: "refresh", tone: "cyan" },
  { id: "bm-links", label: "Quản lý link BM", description: "Mở Workspace BM để quản lý tài sản và chia sẻ quyền.", area: "BM", view: "bm", icon: "link", tone: "pink" },
  { id: "vias", label: "Quản lý Clone", description: "Theo dõi hồ sơ Facebook, trạng thái và kết nối OAuth.", area: "CLONE", view: "vias", icon: "customer", tone: "blue" },
  { id: "optimize", label: "Tối ưu Facebook", description: "Mở hồ sơ VIA để kiểm tra trạng thái và kết nối Facebook.", area: "CLONE", view: "vias", icon: "settings", tone: "indigo" },
  { id: "pages", label: "Quản lý Page", description: "Theo dõi Fanpage và tài sản của từng tài khoản Facebook.", area: "PAGE", view: "pages", icon: "account", tone: "amber" },
  { id: "page-content", label: "Trả lời tự động", description: "Mở mục nội dung Fanpage và xem trạng thái tích hợp tự động.", area: "PAGE", view: "page-content", icon: "bell", tone: "cyan" },
  { id: "groups", label: "Quản lý Group", description: "Mở Workspace Group để xem trạng thái nguồn dữ liệu nhóm.", area: "GROUP", view: "groups", icon: "customer", tone: "sky" },
  { id: "uid-2fa", label: "Tra cứu UID & 2FA", description: "Mở danh sách hồ sơ để tra cứu UID và quản lý phiên VIA.", area: "CLONE", view: "vias", icon: "key", tone: "teal" },
];

export const topViews: Record<WorkspaceArea, WorkspaceView> = {
  HOME: "home", CLONE: "vias", ADS: "accounts", BM: "bm", PAGE: "pages", GROUP: "groups",
};
