export type WorkspaceAudience = "staff" | "customer";
export type WorkspaceArea = "HOME" | "CLONE" | "ADS" | "BM" | "PAGE" | "GROUP";
export type WorkspaceView = "home" | "vias" | "accounts" | "pixels" | "bm" | "pages" | "page-content" | "groups" | "group-content";
export type CurrencyFilter = "Mix" | "VND" | "USD";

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
