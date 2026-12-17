/** Phân tích & báo cáo 3 nguồn (D-118). Tiền là chuỗi thập phân từ backend; Number chỉ dùng để vẽ biểu đồ, không để cộng/hiển thị. */
export const ANALYTICS_RANGES = [[7, "7 ngày"], [30, "30 ngày"], [90, "3 tháng"], [365, "12 tháng"]];
export const NO_BM_LABEL = "Chưa gắn BM";

/** Chọn nguồn chi tiêu: Meta live (nếu có số) ưu tiên, ngược lại Sheets đối soát; luôn trả kèm nhãn nguồn. */
export function pickSpendSource(spend) {
  if (!spend) return { source: "Sheets đối soát", hasData: false, trend: [], byCustomer: [], totalSpend: null, totalFee: null, alsoSheets: false };
  const meta = spend.preferred === "meta" ? spend.meta : null;
  const chosen = meta || spend.sheets;
  return {
    source: chosen?.source || "Sheets đối soát",
    hasData: Boolean(chosen && (chosen.trend || []).length),
    trend: chosen?.trend || [],
    byCustomer: (chosen?.by_customer || []).slice(0, 10),
    totalSpend: chosen?.total_spend ?? null,
    totalFee: chosen?.total_fee ?? null,
    alsoSheets: Boolean(meta && spend.sheets?.has_data),
  };
}

/** Số liệu vẽ biểu đồ (chỉ để vẽ). */
export function chartRows(trend) {
  return (trend || []).map(r => ({ date: r.business_date, spend: Number(r.spend), fee: Number(r.fee) }));
}

/** Danh sách tiền tệ chọn được: VND/USD luôn có, thêm tiền tệ thấy trong Sheets. */
export function currencyOptions(spend) {
  return [...new Set(["VND", "USD", ...(spend?.sheets?.available_currencies || [])])];
}

/** Nhãn lý do khóa (disable_reason của SMIT) hiển thị cho người dùng. */
export function disableReasonLabel(reason) {
  const map = { POLICY: "Vi phạm chính sách", RISK_PAYMENT: "Rủi ro thanh toán", UNSETTLED: "Nợ chưa thanh toán", VERIFY_IDENTITY: "Cần xác minh danh tính" };
  return map[String(reason || "").toUpperCase()] || String(reason || "Không rõ");
}
