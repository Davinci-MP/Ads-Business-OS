/** Tên file từ Content-Disposition (ưu tiên filename*=UTF-8''...); không có thì dùng fallback. Chỉ lấy phần tên, không đường dẫn. */
export function filenameFromDisposition(header, fallback) {
  const text = String(header || "");
  const star = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(text);
  const plain = /filename\s*=\s*"?([^";]+)"?/i.exec(text);
  let name = "";
  try { name = star ? decodeURIComponent(star[1].trim()) : plain ? plain[1].trim() : ""; } catch { name = plain ? plain[1].trim() : ""; }
  name = name.split(/[\\/]/).pop() || "";
  return name || fallback;
}

export const SMIT_INSTALL_STEPS = [
  "Giải nén file .zip",
  "Mở chrome://extensions và bật Developer mode",
  "Kéo thả thư mục smit-crm-bridge vào Chrome, rồi nhập CRM API URL và Bridge Token ở popup extension",
];
