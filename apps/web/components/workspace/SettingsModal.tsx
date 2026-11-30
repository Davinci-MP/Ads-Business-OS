"use client";

import { useState } from "react";
import { Modal } from "../admin-ui";
import type { WorkspaceAudience, WorkspaceSettings } from "./types";

const tabs = ["Cài đặt chung", "Thông tin bảo mật", "Popup thông tin", "Đồng bộ", "Thông báo", "Tài khoản"] as const;

export function SettingsModal({ audience, settings, onChange, onClose }: {
  audience: WorkspaceAudience;
  settings: WorkspaceSettings;
  onChange: (next: WorkspaceSettings) => void;
  onClose: () => void;
}) {
  const [tab, setTab] = useState<(typeof tabs)[number]>("Cài đặt chung");

  function setting(key: "compactRows" | "verticalBorders" | "hideCurrency" | "hideBilling" | "expandedLog" | "notifications" | "showSource",
    label: string, detail: string) {
    return <label className="ws-setting-row">
      <span><strong>{label}</strong><small>{detail}</small></span>
      <input type="checkbox" role="switch" checked={settings[key]} onChange={(event) => onChange({ ...settings, [key]: event.target.checked })} />
    </label>;
  }

  return (
    <Modal title="Cài đặt Workspace" onClose={onClose}>
      <nav className="ws-settings-tabs" aria-label="Nhóm cài đặt">
        {tabs.map((name) => <button key={name} type="button" aria-pressed={name === tab} onClick={() => setTab(name)}>{name}</button>)}
      </nav>
      <div className="ws-settings-content">
        {tab === "Cài đặt chung" && <>
          {setting("compactRows", "Thu gọn dòng", "Giảm khoảng cách theo chiều dọc trong bảng.")}
          {setting("verticalBorders", "Vạch kẻ dọc", "Hiển thị đường phân cách giữa các cột.")}
          {setting("hideCurrency", "Ẩn tiền tệ", "Che các số tiền trên bảng và thanh tổng kết.")}
        </>}
        {tab === "Thông tin bảo mật" && (audience === "staff"
          ? setting("hideBilling", "Ẩn thông tin thẻ", "Ẩn cột thẻ thanh toán trên bảng TKQC.")
          : <p>Thông tin thẻ thanh toán chỉ hiển thị trong Workspace nhân viên.</p>)}
        {tab === "Popup thông tin" && setting("expandedLog", "Mở sẵn chi tiết Log", "Hiện các dòng chi tiết khi mở Log của tài sản.")}
        {tab === "Đồng bộ" && <label className="ws-setting-row">
          <span><strong>Tự làm mới bảng</strong><small>Tải lại dữ liệu đã đồng bộ khi Workspace đang hiển thị.</small></span>
          <select value={settings.refreshSeconds} onChange={(event) => onChange({ ...settings, refreshSeconds: Number(event.target.value) })}>
            <option value={0}>Thủ công</option><option value={30}>30 giây</option><option value={60}>1 phút</option><option value={120}>2 phút</option>
          </select>
        </label>}
        {tab === "Thông báo" && setting("notifications", "Hiện thông báo thành công", "Hiện kết quả thao tác ngay phía trên bảng.")}
        {tab === "Tài khoản" && <>
          {audience === "staff" && setting("showSource", "Hiện VIA nguồn", "Hiện cột hồ sơ đã đồng bộ từng tài sản.")}
          <label className="ws-setting-row">
            <span><strong>Số dòng mỗi trang</strong><small>Áp dụng cho các danh sách có phân trang.</small></span>
            <select value={settings.pageSize} onChange={(event) => onChange({ ...settings, pageSize: Number(event.target.value) })}>
              <option value={25}>25 dòng</option><option value={50}>50 dòng</option><option value={100}>100 dòng</option>
            </select>
          </label>
        </>}
      </div>
    </Modal>
  );
}
