export type WorkspaceAudience = "staff" | "customer";
export type WorkspaceArea = "HOME" | "CLONE" | "ADS" | "BM" | "PAGE" | "GROUP";
export type WorkspaceView = "home" | "vias" | "accounts" | "pixels" | "campaigns" | "bm" | "pages" | "page-content" | "groups" | "group-content";
export type CurrencyFilter = "Mix" | "VND" | "USD";

export type WorkspaceIdentity = { name: string; detail: string; active?: boolean };

export function initials(name: string) {
  return name.trim().split(/\s+/).slice(-2).map((word) => Array.from(word)[0] || "").join("").toLocaleUpperCase("vi");
}

export type WorkspaceSettings = {
  compactRows: boolean;
  verticalBorders: boolean;
  hideCurrency: boolean;
  hideBilling: boolean;
  expandedLog: boolean;
  refreshSeconds: number;
  notifications: boolean;
  showSource: boolean;
  pageSize: number;
};

export const defaultWorkspaceSettings: WorkspaceSettings = {
  compactRows: false,
  verticalBorders: false,
  hideCurrency: false,
  hideBilling: false,
  expandedLog: false,
  refreshSeconds: 0,
  notifications: true,
  showSource: true,
  pageSize: 50,
};
