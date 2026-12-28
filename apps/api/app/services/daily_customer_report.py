"""Báo cáo ngân sách hàng ngày qua Telegram cho khách hàng (D-120, D-124: chỉ đọc Sheet khách xem `public_sheet_url`)."""

from __future__ import annotations

import html
import logging
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import wraps
from typing import Any, Callable, Iterator, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.sheets import SheetsAPIError, SheetsAuthError, sheets_read_batch
from app.connectors.telegram import TelegramAPIError, TelegramBotConnector, TelegramDeliveryPaused
from app.db import SessionLocal
from app.models.customer import Customer
from app.models.finance import AuditLog, OUTBOX_PENDING, OUTBOX_SENT, TelegramOutbox
from app.models.sheet_reports import (
    SheetReportCustomerLink,
    SheetReportSettings,
    SheetReportSource,
)
from app.services.app_settings import get_telegram_daily_report_config, telegram_delivery_paused
from app.services.daily_report_cross_check import POSSIBLE_MISSING_INPUT, cross_check_spend
from app.services.sheet_report_store import latest_snapshot
from app.services.telegram_bot import get_configured_telegram_connector

logger = logging.getLogger(__name__)
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
DAILY_REPORT_AUDIT_ACTION = "telegram_daily_customer_report"
# D-120: trạng thái trong ngày lưu bằng AuditLog (không thêm bảng/migration), khóa `{ngày VN}:{customer_id}`.
DAILY_REPORT_WAITING_ACTION = "telegram_daily_report_waiting"      # WAITING_SHEET_UPDATE
DAILY_REPORT_SKIPPED_ACTION = "telegram_daily_report_skipped"      # lọc: không cần báo
DAILY_REPORT_ADMIN_NOTICE_ACTION = "telegram_daily_report_admin_notice"  # khóa `{ngày VN}`
DAILY_REPORT_BALANCE_NOTICE_ACTION = "telegram_daily_report_balance_notice"  # khóa `{ngày VN}`
DAILY_REPORT_READ_ERROR_NOTICE_ACTION = "telegram_daily_report_read_error_notice"  # khóa `{ngày VN}` (D-124)
DAILY_REPORT_NO_MONTH_TAB_NOTICE_ACTION = "telegram_daily_report_no_month_tab_notice"  # khóa `{ngày VN}` (D-124)
DAILY_REPORT_MISSING_INPUT_NOTICE_ACTION = "telegram_daily_report_missing_input_notice"  # khóa `{ngày VN}` (D-132)
DAILY_REPORT_ADMIN_SUMMARY_ACTION = "telegram_daily_report_admin_summary"  # khóa `{YYYY-MM-DD}` (D-126)
DAILY_REPORT_RETRY_RUN_ACTION = "telegram_daily_report_retry_run"  # khóa `{ngày VN}:{khe}` (D-125), detail = kết quả lượt bù
# D-130: nút tay "Gửi số liệu lại". RESEND = gửi lại chat đã nhận hôm nay; REFRESH = chỉ cập nhật số liệu mới nhất cho tin tổng kết.
DAILY_REPORT_MANUAL_RESEND_ACTION = "telegram_daily_report_manual_resend"  # khóa `{ngày VN}:{customer_id}:{chat_id}`
DAILY_REPORT_REFRESH_ACTION = "telegram_daily_report_refresh"  # khóa `{ngày VN}:{customer_id}`
# D-131: cổng "cả đội chưa cập nhật" của ngày, khóa `{ngày VN}`; bản ghi mới nhất là trạng thái hiện tại.
DAILY_REPORT_GATE_ACTION = "telegram_daily_report_update_gate"
GATE_HOLD, GATE_PASSED = "HOLD_LOW_UPDATE_RATIO", "PASSED"
HOLD_NO_ROW = "HOLD_NO_ROW"  # đang tạm hoãn: thiếu dòng hôm qua CHƯA được coi là không chi tiêu
# D-125: khung gửi bù TỰ THEO `send_time`: các khe send_time+30', +60', … đến RETRY_END (giờ VN), mỗi 30 phút.
RETRY_END = "17:00"
RETRY_INTERVAL_MIN = 30
# D-124: trạng thái đọc Sheet khách xem. Chỉ NO_YESTERDAY_ROW là "chưa cập nhật"; các lỗi còn lại báo Admin riêng.
SHEET_OK, SHEET_NO_SHEET, SHEET_READ_ERROR, SHEET_NO_MONTH_TAB, SHEET_NO_YESTERDAY_ROW = (
    "OK", "NO_SHEET", "READ_ERROR", "NO_MONTH_TAB", "NO_YESTERDAY_ROW")

# D-130: API và scheduler chạy chung một tiến trình; mọi lượt gửi báo cáo ngày dùng chung khóa này để bấm tay không gửi trùng lượt tự động.
_RUN_LOCK = threading.RLock()


class DailyReportBusy(Exception):
    """Đang có lượt gửi báo cáo ngày khác chạy."""


def _single_run(func: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """Lượt tự động gặp lúc đang có lượt khác thì nhường; tick sau (mỗi phút) tự chạy lại."""
    @wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        if not _RUN_LOCK.acquire(blocking=False):
            return {"status": "busy", "queued": 0, "sent": 0}
        try:
            return func(*args, **kwargs)
        finally:
            _RUN_LOCK.release()
    return wrapper


def _fmt_vnd(raw: Any) -> Optional[str]:
    if raw is None or str(raw).strip() == "":
        return None
    try:
        dec = Decimal(str(raw).strip())
    except InvalidOperation:
        return None
    if not dec.is_finite():
        return None
    rounded = dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return f"{rounded:,.0f} đ"


def _fmt_currency_amount(raw: Any, currency: str) -> Optional[str]:
    if raw is None or str(raw).strip() == "":
        return None
    try:
        dec = Decimal(str(raw).strip())
    except InvalidOperation:
        return None
    if not dec.is_finite():
        return None
    cur = (currency or "VND").upper()
    if cur == "VND":
        return f"{dec.quantize(Decimal('1'), rounding=ROUND_HALF_UP):,.0f} đ"
    return f"{dec.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,.2f} {cur}"


def report_sheet_url(customer: Customer) -> Optional[str]:
    """Link Sheet khách xem — nguồn DUY NHẤT cho báo cáo gửi khách (D-124); không fallback `sheet_url`/Sheet nội bộ."""
    return (customer.public_sheet_url or "").strip() or None


def _active_customers_with_telegram(session: Session, *, paused: bool = False) -> list[Customer]:
    from app.models.customer import get_customer_telegram_contacts

    rows = session.scalars(select(Customer).where(
        Customer.is_active.is_(True), Customer.daily_report_paused.is_(paused)).order_by(Customer.id)).all()
    return [c for c in rows if any(ct["chat_id"] and ct["username"] for ct in get_customer_telegram_contacts(c))]


def paused_customers(session: Session) -> list[Customer]:
    """D-131: khách active có Telegram đang tạm ngưng báo cáo ngày (chỉ để hiển thị/bật lại)."""
    return _active_customers_with_telegram(session, paused=True)


def _reportable_ids(session: Session) -> set[int]:
    """Khách còn trong phạm vi báo cáo ngày. Dấu vết AuditLog của khách đã vô hiệu hóa/tạm ngưng trong ngày phải bỏ qua."""
    return set(session.scalars(select(Customer.id).where(Customer.is_active.is_(True), Customer.daily_report_paused.is_(False))))


def eligible_customers(session: Session, period: Optional[str] = None) -> list[Customer]:
    """Khách active có Telegram hợp lệ và `public_sheet_url` (D-124). `period` giữ để tương thích, không còn dùng."""
    return [c for c in _active_customers_with_telegram(session) if report_sheet_url(c)]


def customers_without_public_sheet(session: Session) -> list[Customer]:
    """Khách active có Telegram hợp lệ nhưng chưa có `public_sheet_url` → trạng thái NO_SHEET, không gửi báo cáo."""
    return [c for c in _active_customers_with_telegram(session) if not report_sheet_url(c)]


def _resolve_current_source(session: Session, period: str) -> Optional[SheetReportSource]:
    source = session.scalar(
        select(SheetReportSource).where(
            SheetReportSource.period == period,
            SheetReportSource.active.is_(True),
        )
    )
    if source is not None:
        return source
    settings_row = session.get(SheetReportSettings, 1)
    if settings_row and settings_row.default_source_id:
        default_src = session.get(SheetReportSource, settings_row.default_source_id)
        if default_src and default_src.active:
            return default_src
    return session.scalar(
        select(SheetReportSource)
        .where(SheetReportSource.active.is_(True))
        .order_by(SheetReportSource.period.desc(), SheetReportSource.id.desc())
        .limit(1)
    )


def _extract_yesterday_spend(tab: Optional[dict[str, Any]], yesterday_iso: str) -> str:
    if not tab:
        return "0 đ (Chưa phát sinh)"
    for day_row in tab.get("daily") or []:
        if day_row.get("business_date") != yesterday_iso:
            continue
        by_cur = day_row.get("spend_by_currency") or {}
        if not by_cur:
            break
        parts = []
        for cur, val in by_cur.items():
            formatted = _fmt_currency_amount(val, cur)
            if formatted:
                parts.append(formatted)
        if parts:
            return " · ".join(parts)

    # Fallback từ account_rows nếu tab chỉ có danh sách dòng tài khoản theo ngày
    total_by_cur: dict[str, Decimal] = {}
    for row in tab.get("account_rows") or []:
        if row.get("business_date") != yesterday_iso:
            continue
        orig = row.get("original_spend") or {}
        val = orig.get("value")
        cur = str(orig.get("currency") or "VND").upper()
        if val is None:
            continue
        try:
            dec = Decimal(str(val))
        except InvalidOperation:
            continue
        total_by_cur[cur] = total_by_cur.get(cur, Decimal("0")) + dec
    if total_by_cur:
        parts = [_fmt_currency_amount(v, cur) for cur, v in total_by_cur.items()]
        clean_parts = [p for p in parts if p]
        if clean_parts:
            return " · ".join(clean_parts)
    return "0 đ (Chưa phát sinh)"


def _yesterday_totals(tab: Optional[dict[str, Any]], yesterday_iso: str) -> Optional[dict[str, Decimal]]:
    """Tổng chi tiêu ngày hôm qua theo từng tiền tệ; None = Sheet CHƯA có dòng ngày đó (chưa cập nhật)."""
    if not tab:
        return None
    found = False
    totals: dict[str, Decimal] = {}
    for day_row in tab.get("daily") or []:
        if day_row.get("business_date") != yesterday_iso:
            continue
        found = True
        for cur, val in (day_row.get("spend_by_currency") or {}).items():
            try:
                dec = Decimal(str(val).strip())
            except InvalidOperation:
                continue
            if dec.is_finite():
                totals[str(cur).upper()] = totals.get(str(cur).upper(), Decimal(0)) + dec
    if found:
        return totals
    for row in tab.get("account_rows") or []:
        if row.get("business_date") != yesterday_iso:
            continue
        found = True
        orig = row.get("original_spend") or {}
        try:
            dec = Decimal(str(orig.get("value")))
        except InvalidOperation:
            continue
        if dec.is_finite():
            cur = str(orig.get("currency") or "VND").upper()
            totals[cur] = totals.get(cur, Decimal(0)) + dec
    return totals if found else None


def linked_snapshot_tab(session: Session, customer_id: int, period: str) -> Optional[dict[str, Any]]:
    """Tab của khách trong snapshot Sheet nội bộ (dùng khi khách chưa có link Sheet riêng)."""
    source = _resolve_current_source(session, period)
    if source is None:
        return None
    snapshot = latest_snapshot(session, source.id)
    link = session.scalar(
        select(SheetReportCustomerLink).where(
            SheetReportCustomerLink.source_id == source.id,
            SheetReportCustomerLink.customer_id == customer_id,
            SheetReportCustomerLink.active.is_(True),
        )
    )
    if not snapshot or not link:
        return None
    tabs = snapshot.report.get("customers") or []
    return next((t for t in tabs if t.get("sheet_id") == link.sheet_id), None)


def _read_error_text(exc: Exception) -> str:
    code = getattr(exc, "status_code", None)
    reason = "vượt giới hạn lượt đọc (429)" if code == 429 else str(exc).strip() or type(exc).__name__
    return reason[:200]


def _load_tab(customer: Customer, period: str) -> tuple[Optional[dict[str, Any]], Optional[str], str, Optional[str]]:
    """(tab, sheet_url, trạng thái, mô tả lỗi) của tab tháng `period` — CHỈ từ `public_sheet_url` (D-124)."""
    from app.services.customer_sheets import NoMonthTabError, read_customer_public_month_tab

    url = report_sheet_url(customer)
    if not url:
        return None, None, SHEET_NO_SHEET, None
    try:
        res = read_customer_public_month_tab(customer, period=period)
    except NoMonthTabError as exc:
        return None, url, SHEET_NO_MONTH_TAB, _read_error_text(exc)
    except SheetsAuthError as exc:
        logger.warning("Thiếu quyền Service Account khi đọc Sheet khách %s: %s", customer.id, exc)
        return None, url, SHEET_READ_ERROR, "Lỗi quyền Service Account (chưa share file Sheet)"
    except (SheetsAPIError, ValueError) as exc:
        logger.warning("Không đọc được Sheet khách %s (tháng %s): %s", customer.id, period, exc)
        return None, url, SHEET_READ_ERROR, _read_error_text(exc)
    except Exception as exc:  # noqa: BLE001 - 1 khách lỗi không được làm hỏng cả lượt gửi
        logger.exception("Lỗi không lường trước khi đọc Sheet khách %s", customer.id)
        return None, url, SHEET_READ_ERROR, f"Lỗi xử lý Sheet: {type(exc).__name__}"
    return res.get("tab"), url, SHEET_OK, None


def _tab_structure_trusted(tab: Optional[dict[str, Any]]) -> bool:
    """Tab đọc được và nhận diện đúng cột (ID TK…): chỉ khi đó "không có dòng hôm qua" mới có nghĩa là không chi tiêu.

    Chặn trường hợp lỗi cấu trúc/parse (vd. header không khớp) bị hiểu nhầm thành "không tiêu" và nuốt báo cáo."""
    if not tab or tab.get("profile_status") == "STRUCTURE_ERROR":
        return False
    fields = tab.get("field_status") or {}
    return (fields.get("ad_account_id") or {}).get("status") not in (None, "UNIDENTIFIED")


def _yesterday_state(tab: Optional[dict[str, Any]], status: str, yesterday_iso: str) -> tuple[str, Optional[dict[str, Decimal]], bool]:
    """(trạng thái, tổng chi tiêu hôm qua, thiếu dòng hôm qua) của tab chứa ngày hôm qua."""
    totals = _yesterday_totals(tab, yesterday_iso)
    if status == SHEET_OK and totals is None:
        if _tab_structure_trusted(tab):
            # D-128: nhân viên không tạo dòng cho ngày khách không tiêu → tab tháng hợp lệ mà thiếu dòng hôm qua = chi tiêu 0.
            return SHEET_OK, {}, True
        return SHEET_NO_YESTERDAY_ROW, None, False  # không tin cấu trúc tab → không đoán 0, giữ chờ như D-120
    return status, totals, False


def build_customer_daily_report(
    session: Session,
    customer: Customer,
    *,
    now: Optional[datetime] = None,
    sync_sheet: bool = False,  # giữ tương thích: báo cáo khách không còn đọc/đồng bộ snapshot nội bộ (D-124)
) -> dict[str, Any]:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    now_vn = current.astimezone(VN_TZ)
    period = now_vn.strftime("%Y-%m")
    yesterday_vn = (now_vn - timedelta(days=1)).date()
    yesterday_iso = yesterday_vn.isoformat()
    yesterday_ddmmyyyy = yesterday_vn.strftime("%d/%m/%Y")

    tab, sheet_url, tab_status, error_msg = _load_tab(customer, period)

    totals = (tab or {}).get("tab_source_totals") or {}
    month_spend_val = (totals.get("spend_vnd") or {}).get("value")
    month_balance_val = (totals.get("current_balance") or {}).get("value")

    month_spend_text = _fmt_vnd(month_spend_val) or error_msg or "Chưa có số liệu"
    month_balance_text = _fmt_vnd(month_balance_val) or error_msg or "Chưa có số liệu"
    yesterday_tab, yesterday_status, yesterday_error = tab, tab_status, error_msg
    if yesterday_vn.strftime("%Y-%m") != period:  # ngày 1: "hôm qua" thuộc tab tháng trước
        yesterday_tab, _, yesterday_status, yesterday_error = _load_tab(customer, yesterday_vn.strftime("%Y-%m"))
    yesterday_spend_text = _extract_yesterday_spend(yesterday_tab, yesterday_iso)
    yesterday_status, yesterday_totals, row_missing = _yesterday_state(yesterday_tab, yesterday_status, yesterday_iso)

    from app.services.customer_campaign_spend import accounts_for_customer, uses_campaign_spend, customer_campaign_spend
    shared = [a for a in accounts_for_customer(session, customer.id) if uses_campaign_spend(session, a)]
    allocated = {}
    for label, start, end in (("month", now_vn.date().replace(day=1), now_vn.date()),
                              ("yesterday", yesterday_vn, yesterday_vn)):
        totals = {}
        complete = True
        for account in shared:
            split = customer_campaign_spend(session, account, customer.id, start, end)
            complete &= split.complete and not split.unassigned
            for code, amount in split.by_currency.items():
                totals[code] = totals.get(code, Decimal("0")) + amount
        allocated[label] = (" · ".join(f"{amount:,.2f} {code}" for code, amount in sorted(totals.items())) or "0") if complete else "Chưa đủ dữ liệu Campaign"

    return {
        "shared_meta_spend": allocated if shared else None,
        "customer_id": customer.id,
        "customer_name": customer.name,
        "report_date": now_vn.date().isoformat(),
        "period": period,
        "month_spend": month_spend_text,
        "month_balance": month_balance_text,
        "yesterday_date": yesterday_ddmmyyyy,
        "yesterday_spend": yesterday_spend_text,
        "sheet_url": sheet_url,
        "has_sheet_url": bool(sheet_url),
        "month_balance_value": month_balance_val,
        "sheet_error": yesterday_error or error_msg,
        # D-124: NO_SHEET | READ_ERROR | NO_MONTH_TAB | NO_YESTERDAY_ROW | OK (xét tab chứa ngày hôm qua)
        "sheet_status": yesterday_status,
        # D-120: dữ liệu có cấu trúc để lọc/kiểm tra độ mới (Decimal dạng chuỗi)
        "sheet_fresh": yesterday_status == SHEET_OK,
        "yesterday_row_missing": row_missing,  # D-128: không có dòng hôm qua → coi là 0, vẫn lọc theo số dư
        "yesterday_totals": {cur: str(v) for cur, v in (yesterday_totals or {}).items()},
    }


def format_customer_daily_report_html(data: dict[str, Any]) -> str:
    safe_name = html.escape(str(data["customer_name"]))
    safe_period = html.escape(str(data["period"]))
    safe_month_spend = html.escape(str(data["month_spend"]))
    safe_month_balance = html.escape(str(data["month_balance"]))
    safe_yest_date = html.escape(str(data["yesterday_date"]))
    safe_yest_spend = html.escape(str(data["yesterday_spend"]))
    sheet_url = data.get("sheet_url")
    sheet_line = (
        f'• 🔗 Link bảng sheet: <a href="{html.escape(str(sheet_url), quote=True)}">Mở Google Sheet</a>'
        if sheet_url
        else "• 🔗 Link bảng sheet: Chưa gắn link bảng công khai"
    )
    shared = data.get("shared_meta_spend")
    meta_line = (f"\n• Chi tiêu Meta TKQC chạy chung (tháng): <b>{html.escape(shared['month'])}</b>"
                 f"\n• Chi tiêu Meta TKQC chạy chung (ngày {safe_yest_date}): <b>{html.escape(shared['yesterday'])}</b>\n") if shared else ""
    return (
        f"📊 <b>BÁO CÁO NGÂN SÁCH HÀNG NGÀY ({safe_period})</b>\n\n"
        f"• 👤 Khách hàng: <b>{safe_name}</b>\n"
        f"• 💸 Chi tiêu tháng này: <b>{safe_month_spend}</b>\n"
        f"• 💰 Số dư tháng này: <b>{safe_month_balance}</b>\n"
        f"• 📅 Chi tiêu ngày {safe_yest_date}: <b>{safe_yest_spend}</b>\n"
        f"{sheet_line}\n{meta_line}\n"
        "<i>Số liệu cập nhật từ Google Sheet đối soát của bạn.</i>"
    )


def _already_queued_today(session: Session, report_date: str, customer_id: int, chat_id: Optional[str] = None) -> bool:
    keys = [f"{report_date}:{customer_id}"]
    if chat_id:
        keys.append(f"{report_date}:{customer_id}:{chat_id}")
    return _has_marker(session, DAILY_REPORT_AUDIT_ACTION, keys)


def _has_marker(session: Session, action: str, keys: list[str]) -> bool:
    return session.scalar(select(AuditLog.id).where(
        AuditLog.action == action, AuditLog.entity_type == "customer", AuditLog.entity_id.in_(keys)).limit(1)) is not None


def _any_sent_today(session: Session, report_date: str, customer_id: int) -> bool:
    prefix = f"{report_date}:{customer_id}"
    return session.scalar(select(AuditLog.id).where(
        AuditLog.action == DAILY_REPORT_AUDIT_ACTION, AuditLog.entity_type == "customer",
        (AuditLog.entity_id == prefix) | AuditLog.entity_id.like(prefix + ":%")).limit(1)) is not None


def _mark(session: Session, action: str, entity_type: str, entity_id: str, detail: dict[str, Any],
          actor: str = "daily_customer_report_job") -> None:
    session.add(AuditLog(actor=actor, action=action, entity_type=entity_type,
                         entity_id=entity_id, detail=detail))


def _dec(value: Any) -> Optional[Decimal]:
    try:
        parsed = Decimal(str(value).strip())
    except (InvalidOperation, AttributeError):
        return None
    return parsed if parsed.is_finite() else None


def should_send_report(customer: Customer, data: dict[str, Any]) -> tuple[bool, str]:
    """Phần 1 (D-120): GỬI nếu chi tiêu hôm qua > 0, hoặc số dư < 0, hoặc số dư dưới ngưỡng cảnh báo.

    Số dư/ngưỡng là VND (`budget_alert_threshold_vnd`). Hôm qua = 0 + số dư an toàn → bỏ qua.
    Số dư không đọc được + hôm qua = 0 → bỏ qua (không có gì để báo, không đoán).
    """
    if any(v > 0 for v in (_dec(x) or Decimal(0) for x in (data.get("yesterday_totals") or {}).values())):
        return True, "YESTERDAY_SPEND"
    balance = _dec(data.get("month_balance_value"))
    if balance is None:
        return False, "BALANCE_UNKNOWN_NO_SPEND"
    if balance < 0:
        return True, "NEGATIVE_BALANCE"
    threshold = customer.budget_alert_threshold_vnd
    if threshold is not None and balance < Decimal(str(threshold)):
        return True, "BELOW_THRESHOLD"
    return False, "NO_SPEND_SAFE_BALANCE"


def _hold_for_input(cust: Customer, data: dict[str, Any], check: Optional[str]) -> bool:
    """D-132: đủ điều kiện nhận tin nhưng Sheet nghi thiếu dòng hôm qua → chờ nhập, không báo khách "chi tiêu 0"."""
    return bool(data["yesterday_row_missing"]) and check == POSSIBLE_MISSING_INPUT and should_send_report(cust, data)[0]


def _valid_chat_ids(cust: Customer) -> list[str]:
    from app.models.customer import get_customer_telegram_contacts

    out: list[str] = []
    for ct in get_customer_telegram_contacts(cust):
        if ct["chat_id"] and ct["username"] and ct["chat_id"] not in out:
            out.append(ct["chat_id"])
    return out


def _summary_snapshot(cust: Customer, data: dict[str, Any], outcome: str, reason: Optional[str] = None) -> dict[str, Any]:
    """D-126: số liệu tối thiểu lưu vào AuditLog ngay lúc đọc Sheet để dựng tin tổng kết mà KHÔNG đọc lại Sheet."""
    balance = _dec(data.get("month_balance_value"))
    return {
        "name": cust.name, "outcome": outcome, "reason": reason,
        "sheet_status": data.get("sheet_status"),
        "yesterday_totals": dict(data.get("yesterday_totals") or {}),
        "balance": str(balance) if balance is not None else None,
        "currency": "VND",
    }


def _mark_waiting(db: Session, cust: Customer, data: dict[str, Any], key: str, actor: str = "daily_customer_report_job") -> bool:
    """Ghi trạng thái chờ khi mới phát sinh hoặc đổi (vd. READ_ERROR → NO_YESTERDAY_ROW). True = khách bắt đầu chờ hôm nay."""
    status = data.get("sheet_status") or SHEET_NO_YESTERDAY_ROW
    previous = _latest_waiting_status(db, key)
    if previous != status:
        _mark(db, DAILY_REPORT_WAITING_ACTION, "customer", key,
              {"status": "WAITING_SHEET_UPDATE", "sheet_status": status, "sheet_error": data.get("sheet_error"), "name": cust.name,
               "summary": _summary_snapshot(cust, data, "WAITING")}, actor=actor)
    return previous is None


def _process_customer(db: Session, cust: Customer, current: datetime, report_date: str, stats: dict[str, Any],
                      queued_rows: list[TelegramOutbox], *, force: bool = False) -> None:
    """Một khách: đã gửi/đã lọc → bỏ qua; chưa có số liệu hôm qua → WAITING; ngược lại lọc rồi xếp hàng gửi (tối đa 1 tin/chat/ngày)."""
    chat_ids = _valid_chat_ids(cust)
    if not chat_ids:
        return
    key = f"{report_date}:{cust.id}"
    pending = [c for c in chat_ids if not _already_queued_today(db, report_date, cust.id, c)]
    stats["skipped_duplicate"] += len(chat_ids) - len(pending)
    if not pending or (not force and _has_marker(db, DAILY_REPORT_SKIPPED_ACTION, [key])):
        return
    data = build_customer_daily_report(db, cust, now=current, sync_sheet=False)
    if data["yesterday_row_missing"]:
        stats["row_missing"].append(cust)
    if not force:
        if not data["sheet_fresh"]:
            status = data.get("sheet_status") or SHEET_NO_YESTERDAY_ROW
            if status == SHEET_NO_SHEET:  # link bị gỡ giữa chừng: bỏ qua, không gửi số từ nguồn khác
                if not _has_marker(db, DAILY_REPORT_SKIPPED_ACTION, [key]):
                    _mark(db, DAILY_REPORT_SKIPPED_ACTION, "customer", key, {"reason": SHEET_NO_SHEET})
                    stats["no_sheet"] += 1
                return
            stats["waiting"] += _mark_waiting(db, cust, data, key)
            return
        ok, reason = should_send_report(cust, data)
        if not ok:
            _mark(db, DAILY_REPORT_SKIPPED_ACTION, "customer", key,
                  {"reason": reason, "summary": _summary_snapshot(cust, data, "SKIPPED_FILTERED", reason)})
            stats["skipped_filtered"] += 1
            return
        if data["yesterday_row_missing"]:
            check = cross_check_spend(db, [cust], (current.astimezone(VN_TZ) - timedelta(days=1)).date()).get(cust.id)
            if _hold_for_input(cust, data, check):  # lượt bù tự xét lại đến RETRY_END
                stats["waiting"] += _mark_waiting(db, cust, {**data, "sheet_status": POSSIBLE_MISSING_INPUT}, key)
                return
    html_msg = format_customer_daily_report_html(data)
    for target_cid in pending:
        outbox = TelegramOutbox(chat_id=target_cid, message=html_msg)
        db.add(outbox)
        _mark(db, DAILY_REPORT_AUDIT_ACTION, "customer", f"{key}:{target_cid}", {"period": data["period"], "chat_id": target_cid,
                  "summary": _summary_snapshot(cust, data, "SENT")})
        queued_rows.append(outbox)


def _deliver(db: Session, tg: TelegramBotConnector, rows: list[TelegramOutbox]) -> int:
    db.flush()
    sent = 0
    for row in rows:
        if telegram_delivery_paused(db):
            break
        try:
            tg.send_message(row.chat_id, row.message, parse_mode="HTML")
            row.status = OUTBOX_SENT
            row.sent_at = datetime.now(timezone.utc)
            row.last_error = None
            sent += 1
        except TelegramDeliveryPaused:
            break
        except TelegramAPIError as exc:
            row.attempts += 1
            row.last_error = str(exc)
    return sent


def _latest_waiting_status(db: Session, key: str) -> Optional[str]:
    """Trạng thái chờ gần nhất của khách trong ngày (None = chưa chờ). Bản ghi cũ không có `sheet_status` = NO_YESTERDAY_ROW."""
    row = db.scalar(select(AuditLog).where(
        AuditLog.action == DAILY_REPORT_WAITING_ACTION, AuditLog.entity_type == "customer",
        AuditLog.entity_id == key).order_by(AuditLog.id.desc()).limit(1))
    return None if row is None else str((row.detail or {}).get("sheet_status") or SHEET_NO_YESTERDAY_ROW)


def _waiting_customer_ids(db: Session, report_date: str) -> list[int]:
    """Khách có WAITING hôm nay mà CHƯA đã gửi/đã lọc."""
    ids: list[int] = []
    reportable = _reportable_ids(db)
    for entity_id in db.scalars(select(AuditLog.entity_id).where(
            AuditLog.action == DAILY_REPORT_WAITING_ACTION, AuditLog.entity_type == "customer",
            AuditLog.entity_id.like(report_date + ":%")).order_by(AuditLog.id)):
        cid = int(entity_id.split(":")[1])
        key = f"{report_date}:{cid}"
        if cid in reportable and cid not in ids and not _has_marker(db, DAILY_REPORT_SKIPPED_ACTION, [key]) and not _any_sent_today(db, report_date, cid):
            ids.append(cid)
    return ids


def _waiting_by_status(db: Session, report_date: str, status: str) -> list[tuple[int, Optional[str]]]:
    """Khách đang chờ hôm nay mà trạng thái gần nhất = `status` → [(customer_id, mô tả lỗi)]."""
    out: list[tuple[int, Optional[str]]] = []
    for cid in _waiting_customer_ids(db, report_date):
        row = db.scalar(select(AuditLog).where(
            AuditLog.action == DAILY_REPORT_WAITING_ACTION, AuditLog.entity_type == "customer",
            AuditLog.entity_id == f"{report_date}:{cid}").order_by(AuditLog.id.desc()).limit(1))
        detail = (row.detail or {}) if row else {}
        if str(detail.get("sheet_status") or SHEET_NO_YESTERDAY_ROW) == status:
            out.append((cid, detail.get("sheet_error")))
    return out


def _send_admin_notice(db: Session, tg: TelegramBotConnector, action: str, report_date: str, text: str, payload: dict[str, Any],
                       *, buttons: bool = False) -> None:
    admin = str(getattr(tg, "admin_chat_id", "") or "").strip()
    _mark(db, action, "customer", report_date, payload)
    db.flush()
    try:
        tg.send_message(admin, text, parse_mode="HTML", **({"reply_markup": action_keyboard(report_date)} if buttons else {}))
    except (TelegramAPIError, TelegramDeliveryPaused):  # bản gửi bù từ outbox không có nút; web vẫn thao tác được
        db.add(TelegramOutbox(chat_id=admin, message=text, last_error="admin notice"))


def action_keyboard(report_date: str, *, can_send: bool = True) -> dict[str, Any]:
    """D-131: nút thao tác cho Admin; quyền luôn được kiểm tra lại lúc bấm (telegram_daily_report_actions)."""
    rows = [[{"text": "🔍 Kiểm tra lại số liệu", "callback_data": f"dr:chk:{report_date}"}]]
    if can_send:
        rows.append([{"text": "📤 Gửi khách chưa nhận", "callback_data": f"dr:snd:{report_date}"}])
    return {"inline_keyboard": rows}


def _customer_name(db: Session, cid: int) -> str:
    cust = db.get(Customer, cid)
    return cust.name if cust else f"#{cid}"


def _missing_input_names(db: Session, customers: list[Customer], current: datetime) -> list[tuple[int, str]]:
    day = (current.astimezone(VN_TZ) - timedelta(days=1)).date()
    checks = cross_check_spend(db, customers, day)
    return [(c.id, c.name) for c in customers if checks.get(c.id) == POSSIBLE_MISSING_INPUT]


def missing_input_section(names: list[str]) -> str:
    """Mục ngắn trong tin Admin; không kèm số tiền nội bộ."""
    shown = "\n".join(f"• {html.escape(name)}" for name in names[:40])
    more = f"\n… và {len(names) - 40} khách khác" if len(names) > 40 else ""
    return (f"🟡 <b>Nghi quên nhập (SMIT có tiêu): {len(names)} khách</b>\n{shown}{more}\n"
            "Khách số dư thấp trong danh sách được giữ lại, bot gửi khi Sheet có dòng hôm qua.")


def _notify_admin_missing_input(db: Session, tg: TelegramBotConnector, report_date: str, customers: list[Customer],
                                current: datetime) -> bool:
    """D-132: 1 tin/ngày, liệt kê khách nghi quên nhập."""
    if not customers or _has_marker(db, DAILY_REPORT_MISSING_INPUT_NOTICE_ACTION, [report_date]) \
            or not str(getattr(tg, "admin_chat_id", "") or "").strip():
        return False
    found = _missing_input_names(db, customers, current)
    if not found:
        return False
    text = ("⚠️ Sheet khách xem chưa có dòng hôm qua nhưng dữ liệu nội bộ ghi nhận có chi tiêu. Hãy nhắc nhân viên kiểm tra.\n"
            + missing_input_section([name for _, name in found]))
    _send_admin_notice(db, tg, DAILY_REPORT_MISSING_INPUT_NOTICE_ACTION, report_date, text,
                       {"customers": [cid for cid, _ in found]}, buttons=True)
    return True


def _notify_admin_waiting(db: Session, tg: TelegramBotConnector, report_date: str) -> bool:
    """1 tin gom/ngày cho Admin về NO_YESTERDAY_ROW. Từ D-128 trạng thái này chỉ còn nghĩa là tab sai cấu trúc
    (không nhận diện được cột), KHÔNG phải nhân viên chưa cập nhật."""
    if _has_marker(db, DAILY_REPORT_ADMIN_NOTICE_ACTION, [report_date]):
        return False
    entries = _waiting_by_status(db, report_date, SHEET_NO_YESTERDAY_ROW)
    admin = str(getattr(tg, "admin_chat_id", "") or "").strip()
    if not entries or not admin:
        return False
    ids = [cid for cid, _ in entries]
    text = ("⚠️ <b>LỖI CẤU TRÚC SHEET KHÁCH</b>\n"
            "Không nhận diện được các cột (vd. ID TK) trên Sheet khách xem của các khách sau nên chưa xác định được chi tiêu hôm qua. "
            f"Hãy kiểm tra hàng tiêu đề; hệ thống tự thử lại ở lượt gửi bù đến {RETRY_END}:\n"
            + "\n".join(f"• {html.escape(_customer_name(db, cid))}" for cid in ids))
    _send_admin_notice(db, tg, DAILY_REPORT_ADMIN_NOTICE_ACTION, report_date, text, {"customers": ids}, buttons=True)
    return True


def _notify_admin_sheet_problem(db: Session, tg: TelegramBotConnector, report_date: str, status: str) -> bool:
    """D-124: 1 tin/ngày/loại cho Admin về READ_ERROR (kèm nguyên nhân) hoặc NO_MONTH_TAB; khách vẫn được thử lại ở lượt bù."""
    action = DAILY_REPORT_READ_ERROR_NOTICE_ACTION if status == SHEET_READ_ERROR else DAILY_REPORT_NO_MONTH_TAB_NOTICE_ACTION
    if _has_marker(db, action, [report_date]):
        return False
    entries = _waiting_by_status(db, report_date, status)
    admin = str(getattr(tg, "admin_chat_id", "") or "").strip()
    if not entries or not admin:
        return False
    lines = "\n".join(
        f"• {html.escape(_customer_name(db, cid))}" + (f" — {html.escape(str(err))}" if err else "") for cid, err in entries)
    if status == SHEET_READ_ERROR:
        text = ("⚠️ <b>LỖI ĐỌC SHEET KHÁCH</b>\n"
                "Không đọc được Sheet khách xem của các khách sau (đây KHÔNG phải do chưa cập nhật số liệu). "
                f"Hệ thống tự thử lại ở lượt gửi bù đến {RETRY_END}:\n{lines}")
    else:
        text = ("🗂 <b>THIẾU TAB THÁNG TRÊN SHEET KHÁCH</b>\n"
                "Sheet khách xem của các khách sau không có tab đúng tháng hiện tại (T12, T12/2026, Tháng 12…). "
                f"Hãy tạo/đặt tên tab; hệ thống tự thử lại ở lượt gửi bù đến {RETRY_END}:\n{lines}")
    _send_admin_notice(db, tg, action, report_date, text, {"customers": [cid for cid, _ in entries], "status": status}, buttons=True)
    return True


def _notify_admin_balance_unknown(db: Session, tg: TelegramBotConnector, report_date: str) -> bool:
    """1 tin/ngày cho Admin: khách không đọc được số dư và hôm qua chi tiêu 0 (không gửi khách, tránh sót khách nợ)."""
    if _has_marker(db, DAILY_REPORT_BALANCE_NOTICE_ACTION, [report_date]):
        return False
    names: list[str] = []
    for row in db.scalars(select(AuditLog).where(
            AuditLog.action == DAILY_REPORT_SKIPPED_ACTION, AuditLog.entity_type == "customer",
            AuditLog.entity_id.like(report_date + ":%")).order_by(AuditLog.id)):
        if (row.detail or {}).get("reason") != "BALANCE_UNKNOWN_NO_SPEND":
            continue
        cust = db.get(Customer, int(row.entity_id.split(":")[1]))
        if cust is not None and cust.is_active and not cust.daily_report_paused and cust.name not in names:
            names.append(cust.name)
    admin = str(getattr(tg, "admin_chat_id", "") or "").strip()
    if not names or not admin:
        return False
    text = ("⚠️ <b>KHÔNG ĐỌC ĐƯỢC SỐ DƯ NGÂN SÁCH</b>\n"
            "Các khách sau có chi tiêu hôm qua = 0 nhưng Sheet không có số dư đọc được, nên báo cáo không gửi cho khách. "
            "Hãy kiểm tra ô số dư trên Sheet:\n" + "\n".join(f"• {html.escape(n)}" for n in names))
    _mark(db, DAILY_REPORT_BALANCE_NOTICE_ACTION, "customer", report_date, {"customers": names})
    db.flush()
    try:
        tg.send_message(admin, text, parse_mode="HTML")
    except (TelegramAPIError, TelegramDeliveryPaused):
        db.add(TelegramOutbox(chat_id=admin, message=text, last_error="admin balance notice"))
    return True


# ---------------------------------------------------------------------------------------------------------------
# D-126: tin tổng kết báo cáo chi tiêu từng khách gửi riêng cho Admin (1 lần/ngày, không đọc lại Sheet)
# ---------------------------------------------------------------------------------------------------------------
TELEGRAM_SAFE_LEN = 3800  # chừa biên so với giới hạn 4096 ký tự của Telegram (đã escape HTML)
_WAITING_TEXT = {
    SHEET_NO_YESTERDAY_ROW: "Lỗi cấu trúc Sheet",
    SHEET_READ_ERROR: "Lỗi đọc Sheet",
    SHEET_NO_MONTH_TAB: "Thiếu tab tháng",
    POSSIBLE_MISSING_INPUT: "Nghi quên nhập, chờ nhân viên cập nhật Sheet",
}


def _vn_amount(value: Decimal, currency: str = "VND") -> str:
    """Số tiền kiểu VN (dấu chấm nghìn): VND làm tròn ROUND_HALF_UP về đồng + " đ"; tiền tệ khác 2 số lẻ (dấu phẩy). Giữ dấu âm."""
    cur = (currency or "VND").upper()
    if cur == "VND":
        q = value.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        return f"{q:,.0f}".replace(",", ".") + " đ"
    q = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{q:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".") + f" {cur}"


def _positive_spend(totals: dict[str, Any]) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for cur, raw in (totals or {}).items():
        dec = _dec(raw)
        if dec is not None and dec.is_finite() and dec > 0:
            out[str(cur).upper()] = dec
    return out


def _collect_summary_entries(db: Session, report_date: str) -> list[dict[str, Any]]:
    """Kết quả trong ngày của từng khách, đọc từ AuditLog, không đụng Sheet.

    Kết quả: đã gửi > đã lọc > đang chờ. Số liệu: bản MỚI NHẤT có lưu `summary` (D-130: nhân viên nhập trễ thì tổng kết theo số mới);
    lần đọc lỗi sau đó không đè lên số đã đọc được.
    """
    by_cid: dict[int, dict[str, Any]] = {}
    rows = db.scalars(select(AuditLog).where(
        AuditLog.action.in_((DAILY_REPORT_WAITING_ACTION, DAILY_REPORT_SKIPPED_ACTION, DAILY_REPORT_AUDIT_ACTION,
                             DAILY_REPORT_MANUAL_RESEND_ACTION, DAILY_REPORT_REFRESH_ACTION)),
        AuditLog.entity_type == "customer", AuditLog.entity_id.like(report_date + ":%")).order_by(AuditLog.id)).all()
    for row in rows:
        detail = row.detail or {}
        snap = detail.get("summary") if isinstance(detail.get("summary"), dict) else None
        if row.action in (DAILY_REPORT_SKIPPED_ACTION, DAILY_REPORT_REFRESH_ACTION) and snap is None:
            continue  # NO_SHEET/không có số liệu lưu: không thuộc phạm vi báo cáo
        try:
            cid = int(row.entity_id.split(":")[1])
        except (IndexError, ValueError):
            continue
        current = by_cid.get(cid)
        waiting = row.action == DAILY_REPORT_WAITING_ACTION or (
            row.action == DAILY_REPORT_REFRESH_ACTION and snap["outcome"] == "WAITING")
        if waiting:
            if current is None or current["outcome"] == "WAITING":  # trạng thái chờ MỚI NHẤT của khách
                status = detail.get("sheet_status") or (snap or {}).get("sheet_status") or SHEET_NO_YESTERDAY_ROW
                by_cid[cid] = {**(snap or {}), "outcome": "WAITING", "sheet_status": status}
            continue
        sent = row.action in (DAILY_REPORT_AUDIT_ACTION, DAILY_REPORT_MANUAL_RESEND_ACTION) or (
            current is not None and current["outcome"] == "SENT")
        if snap is None:  # gửi tay/bản ghi cũ không lưu số liệu: giữ số đã có, không đoán
            snap = current if current is not None and current["outcome"] != "WAITING" else {}
        by_cid[cid] = {**snap, "outcome": "SENT" if sent else "SKIPPED_FILTERED"}
    reportable = _reportable_ids(db)
    by_cid = {cid: e for cid, e in by_cid.items() if cid in reportable or e["outcome"] == "SENT"}
    for cid, entry in by_cid.items():
        entry["customer_id"] = cid
        entry.setdefault("name", _customer_name(db, cid))
    return list(by_cid.values())


def _summary_line(entry: dict[str, Any]) -> tuple[str, Decimal, int]:
    """(dòng hiển thị, chi tiêu VND để sắp xếp, nhóm 0=có chi tiêu / 1=không chi tiêu / 2=chưa có số liệu hoặc lỗi)."""
    name = html.escape(str(entry.get("name") or f"#{entry.get('customer_id')}"))
    outcome = entry.get("outcome")
    if outcome == "WAITING":
        label = _WAITING_TEXT.get(str(entry.get("sheet_status")), _WAITING_TEXT[SHEET_NO_YESTERDAY_ROW])
        return f"• {name}: {label}", Decimal(0), 2
    spend = _positive_spend(entry.get("yesterday_totals") or {})
    balance = _dec(entry.get("balance"))
    balance_text = _vn_amount(balance, entry.get("currency") or "VND") if balance is not None and balance.is_finite() else "—"
    if spend:
        spend_text = " · ".join(_vn_amount(v, c) for c, v in sorted(spend.items(), key=lambda kv: (kv[0] != "VND", kv[0])))
        return f"• {name}: Tiêu: {spend_text} - Còn: {balance_text}", spend.get("VND", Decimal(0)), 0
    if "yesterday_totals" not in entry:  # gửi tay/bản ghi cũ không lưu số liệu: không đoán
        return f"• {name}: Đã gửi", Decimal(0), 1
    if entry.get("reason") == HOLD_NO_ROW:
        return f"• {name}: Chưa có dòng số liệu hôm qua", Decimal(0), 2
    if outcome == "SENT" or str(entry.get("reason")) == "BALANCE_UNKNOWN_NO_SPEND":
        return f"• {name}: Không có chi tiêu - Còn: {balance_text}", Decimal(0), 1
    return f"• {name}: Không có chi tiêu", Decimal(0), 1


def build_admin_summary_messages(db: Session, report_date: str, *, updated: bool = False) -> tuple[list[str], dict[str, Any]]:
    """Dựng tin tổng kết (đã tách ≤ TELEGRAM_SAFE_LEN ký tự/tin) và thống kê; rỗng nếu chưa có khách nào trong phạm vi."""
    entries = _collect_summary_entries(db, report_date)
    if not entries:
        return [], {"customers": 0}
    rows = sorted(((*_summary_line(e), e) for e in entries),
                  key=lambda r: (r[2], -r[1] if r[2] == 0 else Decimal(0), str(r[3].get("name") or "").casefold()))
    spend_date = (datetime.fromisoformat(report_date).date() - timedelta(days=1)).strftime("%d/%m")
    totals: dict[str, Decimal] = {}
    for e in entries:
        if e.get("outcome") == "WAITING":
            continue
        for cur, v in _positive_spend(e.get("yesterday_totals") or {}).items():
            totals[cur] = totals.get(cur, Decimal(0)) + v
    sent = sum(1 for e in entries if e.get("outcome") == "SENT")
    unresolved = sum(1 for e in entries if e.get("outcome") == "WAITING")
    total_text = " + ".join(_vn_amount(v, c) for c, v in sorted(totals.items(), key=lambda kv: (kv[0] != "VND", kv[0]))) or "0 đ"
    footer = f"Tổng chi tiêu ngày {spend_date}: {total_text} · Đã gửi: {sent}/{len(entries)} khách"
    if unresolved:
        footer += f" · Chưa xong: {unresolved}"
    header = f"Báo cáo chi tiêu ngày {spend_date}" + (" (Cập nhật)" if updated else "")
    lines = [r[0] for r in rows]
    chunks: list[list[str]] = [[]]
    size = len(header) + 12
    for line in lines:
        if size + len(line) + 1 > TELEGRAM_SAFE_LEN - len(footer) - 2 and chunks[-1]:
            chunks.append([])
            size = len(header) + 12
        chunks[-1].append(line)
        size += len(line) + 1
    total = len(chunks)
    messages = []
    for i, chunk in enumerate(chunks, 1):
        title = header if total == 1 else f"{header} ({i}/{total})"
        body = f"{title}\n" + "\n".join(chunk)
        if i == total:
            body += f"\n{footer}"
        messages.append(body)
    return messages, {"customers": len(entries), "sent": sent, "unresolved": unresolved, "messages": total,
                      "total_spend": {c: str(v) for c, v in totals.items()}}


def _early_summary_key(report_date: str) -> str:
    """Tổng kết gửi tay TRƯỚC giờ gửi chính: không được khóa mất tin tổng kết tự động của ngày."""
    return f"{report_date}:early"


def _send_admin_summary(db: Session, tg: TelegramBotConnector, report_date: str, *, key: str, meta: dict[str, Any],
                        actor: str = "daily_customer_report_job", force_updated: bool = False) -> tuple[str, dict[str, Any]]:
    """Dựng và gửi tin tổng kết → ("SENT" | "QUEUED" (gửi lỗi, chờ outbox) | "NO_ADMIN" | "EMPTY", thống kê)."""
    updated = force_updated or _has_marker(db, DAILY_REPORT_ADMIN_SUMMARY_ACTION, [report_date, _early_summary_key(report_date)])
    messages, stats = build_admin_summary_messages(db, report_date, updated=updated)
    admin = str(getattr(tg, "admin_chat_id", "") or "").strip()
    if not messages:
        return "EMPTY", stats
    if not admin:
        return "NO_ADMIN", stats
    _mark(db, DAILY_REPORT_ADMIN_SUMMARY_ACTION, "customer", key, {**stats, **meta, "updated": updated}, actor=actor)
    db.flush()
    status = "SENT"
    for text in messages:
        try:
            tg.send_message(admin, text, parse_mode="HTML")
        except (TelegramAPIError, TelegramDeliveryPaused):
            db.add(TelegramOutbox(chat_id=admin, message=text, last_error="admin summary"))
            status = "QUEUED"
    logger.info("daily_report_admin_summary %s: customers=%s sent=%s unresolved=%s messages=%s updated=%s",
                report_date, stats["customers"], stats["sent"], stats["unresolved"], stats["messages"], updated)
    return status, stats


def _send_admin_summary_if_due(db: Session, tg: TelegramBotConnector, now_vn: datetime) -> bool:
    """D-126: gửi tin tổng kết cho Admin đúng 1 lần/ngày khi (a) không còn khách chờ, hoặc (b) lần đầu chạm/qua RETRY_END (17:00 VN).

    D-127: nếu cấu hình `admin_summary_time` thì chỉ gửi khi chạm/qua giờ đó (dùng dữ liệu đã lưu, không đọc lại Sheet)."""
    report_date = now_vn.date().isoformat()
    if _has_marker(db, DAILY_REPORT_ADMIN_SUMMARY_ACTION, [report_date]):
        return False
    if _gate_state(db, report_date) == GATE_HOLD:  # D-131: đang tạm hoãn, Admin đã nhận cảnh báo riêng
        return False
    now_min = now_vn.hour * 60 + now_vn.minute
    # D-127: Admin đặt giờ riêng → chỉ gửi khi tick chạm/qua giờ đó (thay cho "hết khách chờ"/chốt 17:00); để trống = D-126.
    scheduled = get_telegram_daily_report_config(db).get("admin_summary_time") or ""
    closing = now_min >= _hhmm_to_min(RETRY_END)
    waiting = _waiting_customer_ids(db, report_date)
    if scheduled:
        if now_min < _hhmm_to_min(scheduled):
            return False
    elif waiting and not closing:
        return False
    status, _ = _send_admin_summary(db, tg, report_date, key=report_date, meta={
        "trigger": "SCHEDULED" if scheduled else ("DAY_CLOSE" if waiting or closing else "ALL_DONE"),
        "scheduled_time": scheduled or None, "still_waiting": len(waiting)})
    return status in ("SENT", "QUEUED")


def _new_stats() -> dict[str, Any]:
    return {"skipped_duplicate": 0, "waiting": 0, "skipped_filtered": 0, "no_sheet": 0,
            "row_missing": []}  # khách thiếu dòng hôm qua trong lượt này, để đối chiếu nội bộ (D-132)


@contextmanager
def _sheet_batch(customers: list[Customer], current: datetime) -> Iterator[None]:
    """Đọc Sheet theo lượt gộp (D-094): mỗi workbook ~1 request metadata + 1 request gộp nhiều tab, tránh 429."""
    from app.services.customer_sheets import prefetch_direct_sheet_tabs

    now_vn = current.astimezone(VN_TZ)
    with sheets_read_batch():
        for period in dict.fromkeys([now_vn.strftime("%Y-%m"), (now_vn - timedelta(days=1)).strftime("%Y-%m")]):
            prefetch_direct_sheet_tabs(customers, period=period, strict_month=True)
        yield


def _open_customers(db: Session, customers: list[Customer], report_date: str, *, skip_waiting: bool) -> list[Customer]:
    """Khách còn việc hôm nay (chưa gửi đủ chat, chưa bị lọc). Khách WAITING chỉ được kiểm tra lại ở lượt gửi bù."""
    out = []
    for cust in customers:
        key = f"{report_date}:{cust.id}"
        if _has_marker(db, DAILY_REPORT_SKIPPED_ACTION, [key]) or (skip_waiting and _has_marker(db, DAILY_REPORT_WAITING_ACTION, [key])):
            continue
        if _pending_chats(db, cust, report_date):
            out.append(cust)
    return out


# ---------------------------------------------------------------------------------------------------------------
# D-131: tới giờ gửi mà gần như cả đội chưa có dòng hôm qua → tạm hoãn, không kết luận "không chi tiêu"
# ---------------------------------------------------------------------------------------------------------------
def _gate_state(db: Session, report_date: str) -> Optional[str]:
    row = db.scalar(select(AuditLog).where(
        AuditLog.action == DAILY_REPORT_GATE_ACTION, AuditLog.entity_type == "customer", AuditLog.entity_id == report_date)
        .order_by(AuditLog.id.desc()).limit(1))
    return None if row is None else str((row.detail or {}).get("status"))


def _below_ratio(updated: int, readable: int, min_pct: int) -> bool:
    return min_pct > 0 and readable > 0 and Decimal(updated) * 100 / Decimal(readable) < min_pct


def _update_ratio(customers: list[Customer], current: datetime) -> tuple[int, list[Customer], int, list[tuple[Customer, dict[str, Any]]]]:
    """(số khách có dòng hôm qua, khách thiếu dòng, số khách đọc được tab tháng, khách lỗi Sheet). Gọi trong `_sheet_batch`."""
    yesterday = (current.astimezone(VN_TZ) - timedelta(days=1)).date()
    updated = 0
    missing: list[Customer] = []
    problems: list[tuple[Customer, dict[str, Any]]] = []
    for cust in customers:
        tab, _, status, error = _load_tab(cust, yesterday.strftime("%Y-%m"))
        status, _, row_missing = _yesterday_state(tab, status, yesterday.isoformat())
        if status == SHEET_OK:
            updated += not row_missing
            if row_missing:
                missing.append(cust)
        elif status != SHEET_NO_SHEET:
            problems.append((cust, {"sheet_status": status, "sheet_error": error}))
    return updated, missing, updated + len(missing), problems


def _mark_gate(db: Session, report_date: str, status: str, updated: int, readable: int, min_pct: int,
               actor: str = "daily_customer_report_job") -> None:
    _mark(db, DAILY_REPORT_GATE_ACTION, "customer", report_date,
          {"status": status, "has_yesterday_row": updated, "eligible_readable": readable, "min_updated_ratio_pct": min_pct}, actor=actor)
    db.flush()


def _check_gate(db: Session, tg: TelegramBotConnector, customers: list[Customer], current: datetime, cfg: dict[str, Any]) -> bool:
    """Đánh giá tỷ lệ cập nhật; True = tạm hoãn. Chỉ báo 1 lần/ngày; lỗi Sheet thật vẫn báo riêng như cũ."""
    now_vn = current.astimezone(VN_TZ)
    report_date = now_vn.date().isoformat()
    previous, min_pct = _gate_state(db, report_date), cfg["min_updated_ratio_pct"]
    if min_pct == 0:
        if previous == GATE_HOLD:  # Admin vừa tắt cơ chế tạm hoãn
            _mark_gate(db, report_date, GATE_PASSED, 0, 0, 0)
        return False
    updated, missing, readable, problems = _update_ratio(customers, current)
    if not _below_ratio(updated, readable, min_pct):
        if readable:  # chưa đọc được khách nào thì để lượt bù đánh giá lại
            _mark_gate(db, report_date, GATE_PASSED, updated, readable, min_pct)
        return False
    for cust, data in problems:
        _mark_waiting(db, cust, data, f"{report_date}:{cust.id}")
    if previous != GATE_HOLD:
        _mark_gate(db, report_date, GATE_HOLD, updated, readable, min_pct)
        spend_date = (now_vn - timedelta(days=1)).strftime("%d/%m")
        text = (f"⚠️ Đã đến {cfg['send_time']} nhưng mới có {updated}/{readable} khách có số liệu ngày {spend_date}. "
                "Nghi ngờ nhân viên chưa cập nhật Sheet — bot tạm hoãn gửi báo cáo khách.")
        found = _missing_input_names(db, missing, current)
        admin_text = text
        if found:  # D-132: chỉ Admin thấy danh sách; đã nêu ở đây thì không gửi tin riêng nữa
            admin_text += "\n\n" + missing_input_section([name for _, name in found])
            _mark(db, DAILY_REPORT_MISSING_INPUT_NOTICE_ACTION, "customer", report_date, {"customers": [cid for cid, _ in found]})
        targets = [(str(getattr(tg, "admin_chat_id", "") or "").strip(), admin_text, {"reply_markup": action_keyboard(report_date)})]
        if cfg["notify_staff_chat_id"] != targets[0][0]:
            targets.append((cfg["notify_staff_chat_id"], text, {}))  # nhóm nhân viên: không gắn nút
        for chat_id, message, extra in targets:
            if not chat_id:
                continue
            try:
                tg.send_message(chat_id, message, parse_mode="HTML", **extra)
            except (TelegramAPIError, TelegramDeliveryPaused):
                db.add(TelegramOutbox(chat_id=chat_id, message=message, last_error="daily report hold"))
    logger.info("daily_report_gate %s: HOLD updated=%d readable=%d min_pct=%d", report_date, updated, readable, min_pct)
    _notify_admin_waiting(db, tg, report_date)
    _notify_admin_sheet_problem(db, tg, report_date, SHEET_READ_ERROR)
    _notify_admin_sheet_problem(db, tg, report_date, SHEET_NO_MONTH_TAB)
    return True


def _process_batch(db: Session, customers: list[Customer], current: datetime, report_date: str, stats: dict[str, Any],
                   queued_rows: list[TelegramOutbox], *, force: bool, skip_waiting: bool) -> None:
    # Lượt chính chạy mỗi phút: chỉ đọc trước Sheet của khách còn việc.
    to_read = customers if force else _open_customers(db, customers, report_date, skip_waiting=skip_waiting)
    with _sheet_batch(to_read, current):
        for cust in customers:
            if skip_waiting and not force and _has_marker(db, DAILY_REPORT_WAITING_ACTION, [f"{report_date}:{cust.id}"]):
                continue
            _process_customer(db, cust, current, report_date, stats, queued_rows, force=force)


@_single_run
def run_daily_customer_report_job(
    session: Optional[Session] = None,
    *,
    notifier: Optional[TelegramBotConnector] = None,
    now: Optional[datetime] = None,
    force: bool = False,
    sync_sheet: bool = False,  # giữ tương thích; không còn đồng bộ snapshot nội bộ (D-124)
) -> dict[str, Any]:
    """Lượt chính (từ `send_time`, mặc định cấu hình 11:20): lọc + kiểm tra độ mới số liệu, gửi qua TelegramOutbox.

    Chống gửi trùng theo (ngày VN, customer, chat). `force` (chạy tay) bỏ qua giờ/bộ lọc/kiểm tra độ mới.
    """
    own_session = session is None
    db = session or SessionLocal()
    try:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        now_vn = current.astimezone(VN_TZ)
        report_date = now_vn.date().isoformat()
        hhmm = now_vn.strftime("%H:%M")

        cfg = get_telegram_daily_report_config(db)
        if not force:
            if not cfg["enabled"]:
                return {"status": "disabled", "queued": 0, "sent": 0}
            if hhmm < cfg["send_time"]:
                return {"status": "before_schedule", "send_time": cfg["send_time"], "now": hhmm, "queued": 0, "sent": 0}

        if telegram_delivery_paused(db) and not force:
            return {"status": "paused", "queued": 0, "sent": 0}

        stats_no_sheet = 0
        customers = eligible_customers(db)
        # D-124: khách chưa có public_sheet_url → NO_SHEET, không gửi (không lấy số từ Sheet nội bộ/snapshot).
        for cust in ([] if force else customers_without_public_sheet(db)):
            key = f"{report_date}:{cust.id}"
            if not _has_marker(db, DAILY_REPORT_SKIPPED_ACTION, [key]):
                _mark(db, DAILY_REPORT_SKIPPED_ACTION, "customer", key, {"reason": SHEET_NO_SHEET, "name": cust.name})
                stats_no_sheet += 1

        tg = notifier or get_configured_telegram_connector(db)
        queued_rows: list[TelegramOutbox] = []
        stats = _new_stats()
        stats["no_sheet"] = stats_no_sheet
        gate = None if force else _gate_state(db, report_date)
        if gate == GATE_HOLD and cfg["min_updated_ratio_pct"] > 0:
            db.commit()  # đang tạm hoãn: lượt bù (30 phút/lần) hoặc Admin bấm tay sẽ đánh giá lại, không đọc Sheet mỗi phút
            return {"status": "held", "report_date": report_date, "queued": 0, "sent": 0}
        skip_waiting = gate != GATE_HOLD
        # Chỉ đánh giá tỷ lệ khi hôm nay chưa qua cổng và còn khách chưa xử lý.
        must_check = not force and gate != GATE_PASSED and bool(_open_customers(db, customers, report_date, skip_waiting=skip_waiting))
        with _sheet_batch(customers if must_check else [], current):
            if must_check and _check_gate(db, tg, customers, current, cfg):
                db.commit()
                return {"status": "held", "report_date": report_date, "queued": 0, "sent": 0}
            _process_batch(db, customers, current, report_date, stats, queued_rows, force=force, skip_waiting=skip_waiting)

        db.flush()
        admin_notified = False if force else _notify_admin_waiting(db, tg, report_date)
        read_error_notified = False if force else _notify_admin_sheet_problem(db, tg, report_date, SHEET_READ_ERROR)
        no_month_notified = False if force else _notify_admin_sheet_problem(db, tg, report_date, SHEET_NO_MONTH_TAB)
        balance_notified = False if force else _notify_admin_balance_unknown(db, tg, report_date)
        row_missing = stats.pop("row_missing")
        missing_input_notified = False if force else _notify_admin_missing_input(db, tg, report_date, row_missing, current)
        sent_count = _deliver(db, tg, queued_rows)
        summary_sent = False if force else _send_admin_summary_if_due(db, tg, now_vn)
        db.commit()
        return {
            "status": "completed",
            "report_date": report_date,
            "eligible": len(customers),
            "queued": len(queued_rows),
            "sent": sent_count,
            "admin_notified": admin_notified,
            "read_error_notified": read_error_notified,
            "no_month_tab_notified": no_month_notified,
            "balance_notified": balance_notified,
            "missing_input_notified": missing_input_notified,
            "admin_summary_sent": summary_sent,
            **stats,
        }
    finally:
        if own_session:
            db.close()


def _hhmm_to_min(value: str) -> int:
    hh, mm = value.split(":")
    return int(hh) * 60 + int(mm)


def retry_window_start(send_time: str) -> str:
    """Giờ bắt đầu gửi bù = send_time + 30 phút (D-125)."""
    total = _hhmm_to_min(send_time) + RETRY_INTERVAL_MIN
    return f"{total // 60:02d}:{total % 60:02d}"


def current_retry_slot(send_time: str, now_vn: datetime) -> Optional[int]:
    """Khe gửi bù hiện tại (1 = send_time+30', 2 = +60', …); None nếu chưa tới khung hoặc quá RETRY_END."""
    try:
        start = _hhmm_to_min(send_time)
    except ValueError:
        return None
    now_min = now_vn.hour * 60 + now_vn.minute
    if now_min > _hhmm_to_min(RETRY_END):
        return None
    slot = (now_min - start) // RETRY_INTERVAL_MIN
    return slot if slot >= 1 else None


@_single_run
def run_daily_report_retry_tick(
    session: Optional[Session] = None,
    *,
    notifier: Optional[TelegramBotConnector] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Scheduler gọi mỗi phút (D-125): tới khe `send_time+30'·k` thì chạy ĐÚNG MỘT lượt bù cho khe đó.

    Không phụ thuộc cron cứng/`misfire_grace_time`: tick nào đầu tiên lọt vào khe chưa chạy sẽ chạy (bù cả khi lỡ vài phút),
    ghi AuditLog `telegram_daily_report_retry_run` (`{ngày}:{khe}`) kèm kết quả và log INFO. Lỗi không làm hỏng scheduler.
    """
    own_session = session is None
    db = session or SessionLocal()
    try:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        now_vn = current.astimezone(VN_TZ)
        report_date = now_vn.date().isoformat()
        cfg = get_telegram_daily_report_config(db)
        if not cfg["enabled"]:
            return {"status": "disabled", "sent": 0}
        slot = current_retry_slot(cfg["send_time"], now_vn)
        if slot is None:
            result: dict[str, Any] = {"status": "outside_retry_window", "sent": 0}
            if now_vn.hour * 60 + now_vn.minute >= _hhmm_to_min(RETRY_END):
                # D-126: tick đầu tiên chạm/qua 17:00 chốt ngày — gửi tổng kết dù còn khách chờ/lỗi (1 lần/ngày nhờ marker).
                tg = notifier or get_configured_telegram_connector(db)
                result["admin_summary_sent"] = _send_admin_summary_if_due(db, tg, now_vn)
                db.commit()
            return result
        key = f"{report_date}:{slot}"
        if _has_marker(db, DAILY_REPORT_RETRY_RUN_ACTION, [key]):
            result = {"status": "slot_already_run", "slot": slot, "sent": 0}
            if now_vn.hour * 60 + now_vn.minute >= _hhmm_to_min(RETRY_END):  # đúng 17:00 vẫn thuộc khe đã chạy: vẫn chốt ngày
                tg = notifier or get_configured_telegram_connector(db)
                result["admin_summary_sent"] = _send_admin_summary_if_due(db, tg, now_vn)
                db.commit()
            return result
        try:
            result = run_daily_report_retry_job(db, notifier=notifier, now=current)
        except Exception as exc:  # noqa: BLE001 — không nuốt im lặng: log + marker để khe sau thử lại
            db.rollback()
            logger.exception("daily_report_retry: lỗi ở khe %s (%s)", slot, key)
            result = {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:300], "sent": 0}
        if result.get("status") in ("paused", "disabled", "busy"):
            return result  # chưa tính là đã chạy: tick sau thử lại khi hết tạm dừng
        _mark(db, DAILY_REPORT_RETRY_RUN_ACTION, "customer", key,
              {"slot": slot, "send_time": cfg["send_time"], "at": now_vn.strftime("%H:%M"), **result})
        db.commit()
        return {"slot": slot, **result}
    finally:
        if own_session:
            db.close()


def _send_pass(db: Session, tg: TelegramBotConnector, customers: list[Customer], current: datetime, report_date: str,
               *, checked: int) -> dict[str, Any]:
    """Một lượt gửi bù: lọc lại, gửi, báo lỗi Sheet mới phát sinh, chốt tổng kết nếu đủ điều kiện."""
    now_vn = current.astimezone(VN_TZ)
    hhmm = now_vn.strftime("%H:%M")
    queued_rows: list[TelegramOutbox] = []
    stats = _new_stats()
    _process_batch(db, customers, current, report_date, stats, queued_rows,
                   force=False, skip_waiting=False)
    db.flush()
    sent = _deliver(db, tg, queued_rows)
    # D-124: lỗi đọc/thiếu tab mới phát sinh ở lượt bù vẫn được báo (mỗi loại tối đa 1 tin/ngày).
    _notify_admin_sheet_problem(db, tg, report_date, SHEET_READ_ERROR)
    _notify_admin_sheet_problem(db, tg, report_date, SHEET_NO_MONTH_TAB)
    _notify_admin_balance_unknown(db, tg, report_date)
    _notify_admin_missing_input(db, tg, report_date, stats.pop("row_missing"), current)
    summary_sent = _send_admin_summary_if_due(db, tg, now_vn)
    db.commit()
    still = _waiting_customer_ids(db, report_date)
    by_status = {st: len(_waiting_by_status(db, report_date, st))
                 for st in (SHEET_NO_YESTERDAY_ROW, SHEET_READ_ERROR, SHEET_NO_MONTH_TAB, POSSIBLE_MISSING_INPUT)}
    logger.info("daily_report_retry %s %s: waiting=%d queued=%d sent=%d still_waiting=%d by_status=%s",
                report_date, hhmm, checked, len(queued_rows), sent, len(still), by_status)
    return {"status": "completed", "report_date": report_date, "checked": checked, "queued": len(queued_rows),
            "sent": sent, "still_waiting": len(still), "still_waiting_by_status": by_status,
            "admin_summary_sent": summary_sent, **stats}


@_single_run
def run_daily_report_retry_job(
    session: Optional[Session] = None,
    *,
    notifier: Optional[TelegramBotConnector] = None,
    now: Optional[datetime] = None,
    sync_sheet: bool = True,  # giữ tương thích; không còn đồng bộ snapshot nội bộ (D-124)
) -> dict[str, Any]:
    """Gửi bù (D-120/D-125): chỉ khách WAITING_SHEET_UPDATE của hôm nay, trong khung `send_time`+30' → 17:00 giờ VN.

    Có số liệu hôm qua → áp lại bộ lọc; đủ điều kiện thì gửi (đã khóa 1 tin/chat/ngày). Hết 17:00 → dừng, không báo lỗi.
    """
    own_session = session is None
    db = session or SessionLocal()
    try:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        now_vn = current.astimezone(VN_TZ)
        report_date = now_vn.date().isoformat()
        hhmm = now_vn.strftime("%H:%M")
        cfg = get_telegram_daily_report_config(db)
        if not cfg["enabled"]:
            return {"status": "disabled", "sent": 0}
        if hhmm < retry_window_start(cfg["send_time"]):
            return {"status": "before_retry_window", "now": hhmm, "sent": 0}
        if hhmm > RETRY_END:
            return {"status": "retry_window_closed", "now": hhmm, "sent": 0}
        if telegram_delivery_paused(db):
            return {"status": "paused", "sent": 0}
        ids = _waiting_customer_ids(db, report_date)
        gate = _gate_state(db, report_date)
        if gate == GATE_HOLD or (gate is None and ids and cfg["min_updated_ratio_pct"] > 0):
            everyone = eligible_customers(db)
            tg = notifier or get_configured_telegram_connector(db)
            with _sheet_batch(everyone, current):
                if _check_gate(db, tg, everyone, current, cfg):
                    db.commit()
                    return {"status": "held", "report_date": report_date, "sent": 0}
                if gate == GATE_HOLD:  # đủ số liệu: chạy lượt gửi đầy đủ, không chỉ khách đang chờ
                    return _send_pass(db, tg, everyone, current, report_date, checked=len(everyone))
        if not ids:
            logger.info("daily_report_retry %s %s: nothing_waiting", report_date, hhmm)
            tg = notifier or get_configured_telegram_connector(db)
            summary_sent = _send_admin_summary_if_due(db, tg, now_vn)
            db.commit()
            return {"status": "nothing_waiting", "sent": 0, "admin_summary_sent": summary_sent}

        eligible = {c.id: c for c in eligible_customers(db)}
        tg = notifier or get_configured_telegram_connector(db)
        return _send_pass(db, tg, [eligible[cid] for cid in ids if cid in eligible], current, report_date, checked=len(ids))
    finally:
        if own_session:
            db.close()


# ---------------------------------------------------------------------------------------------------------------
# D-130: Admin kiểm tra số liệu / gửi lại bằng tay khi nhân viên nhập trễ
# ---------------------------------------------------------------------------------------------------------------
_PUBLIC_STATUS = {SHEET_NO_YESTERDAY_ROW: "STRUCTURE_ERROR"}  # D-128: thiếu dòng chỉ còn là lỗi khi tab sai cấu trúc
_STATUS_ERROR = {
    SHEET_NO_SHEET: "Chưa gắn link Sheet khách xem",
    SHEET_NO_YESTERDAY_ROW: "Không nhận diện được cấu trúc cột trên Sheet (vd. cột ID TK)",
}


def _utc(now: Optional[datetime]) -> datetime:
    current = now or datetime.now(timezone.utc)
    return current if current.tzinfo is not None else current.replace(tzinfo=timezone.utc)


def _pending_chats(db: Session, cust: Customer, report_date: str) -> list[str]:
    return [c for c in _valid_chat_ids(cust) if not _already_queued_today(db, report_date, cust.id, c)]


def _check_item(cust: Customer, data: dict[str, Any], *, pending: list[str]) -> dict[str, Any]:
    status = data["sheet_status"]
    ok = status == SHEET_OK
    totals = {cur: str(value) for cur, value in (data["yesterday_totals"] or {}).items()} if ok else {}
    # Một tiền tệ → trả đúng tiền tệ đó; nhiều tiền tệ → ưu tiên VND, đủ chi tiết ở `yesterday_totals` (không quy đổi/cộng chéo).
    currency = next(iter(totals)) if len(totals) == 1 else "VND"
    matches, reason = should_send_report(cust, data) if ok else (False, None)
    held = ok and _hold_for_input(cust, data, data.get("missing_input_check"))
    matches = matches and not held
    balance = _dec(data["month_balance_value"])
    error = None if ok else str(data["sheet_error"] or _STATUS_ERROR.get(status) or status)
    if reason == "BALANCE_UNKNOWN_NO_SPEND":
        error = "Không đọc được số dư trên Sheet"
    return {
        "customer_id": cust.id, "name": cust.name,
        "sheet_status": _PUBLIC_STATUS.get(status, status),
        "yesterday_row_missing": data["yesterday_row_missing"],
        "yesterday_spend": totals.get(currency, "0") if ok else None,
        "currency": currency, "yesterday_totals": totals,
        "balance": str(balance) if balance is not None else None, "balance_currency": "VND",
        "already_sent_today": not pending,
        "matches_filter": matches,
        "will_send": matches and bool(pending),
        "error_detail": error,
        "held_for_input": held,
        "missing_input_check": data.get("missing_input_check"),  # D-132: chỉ là nhãn, không có số tiền nội bộ
    }


def _check_counts(items: list[dict[str, Any]]) -> dict[str, int]:
    ok = [i for i in items if i["sheet_status"] == SHEET_OK]
    with_spend = sum(1 for i in ok if _positive_spend(i["yesterday_totals"]))
    return {
        "total": len(items), "with_spend": with_spend, "zero_spend": len(ok) - with_spend,
        "already_sent": sum(i["already_sent_today"] for i in items),
        "pending_send": sum(i["will_send"] for i in items),
        "resendable": sum(i["matches_filter"] for i in items),  # số khách nhận nếu gửi lại cả khách đã nhận
        "issues": len(items) - len(ok),
        "possible_missing_input": sum(i["missing_input_check"] == POSSIBLE_MISSING_INPUT for i in items),
    }


def _read_manual_batch(db: Session, current: datetime) -> list[tuple[Customer, dict[str, Any]]]:
    customers = eligible_customers(db)
    with _sheet_batch(customers, current):
        batch = [(cust, build_customer_daily_report(db, cust, now=current)) for cust in customers + customers_without_public_sheet(db)]
    checks = cross_check_spend(db, [c for c, data in batch if data["yesterday_row_missing"]],
                               (current.astimezone(VN_TZ) - timedelta(days=1)).date())
    for cust, data in batch:
        data["missing_input_check"] = checks.get(cust.id)
    return batch


def _manual_payload(current: datetime, items: list[dict[str, Any]]) -> dict[str, Any]:
    now_vn = current.astimezone(VN_TZ)
    readable = [i for i in items if i["sheet_status"] == SHEET_OK]
    return {"has_yesterday_row": sum(not i["yesterday_row_missing"] for i in readable), "eligible_readable": len(readable),
            "report_date": now_vn.date().isoformat(), "spend_date": (now_vn - timedelta(days=1)).date().isoformat(),
            "checked_at": now_vn.isoformat(), "counts": _check_counts(items), "customers": items}


def check_daily_report_sheets(db: Session, *, now: Optional[datetime] = None) -> dict[str, Any]:
    """Đọc mới Sheet khách xem của mọi khách có Telegram. CHỈ ĐỌC: không gửi Telegram, không ghi DB."""
    current = _utc(now)
    report_date = current.astimezone(VN_TZ).date().isoformat()
    return _manual_payload(current, [_check_item(cust, data, pending=_pending_chats(db, cust, report_date))
                                     for cust, data in _read_manual_batch(db, current)])


def resend_updated_daily_report(
    db: Session, *, actor: str, include_already_sent: bool = False, force_updated_label: bool = False,
    notifier: Optional[TelegramBotConnector] = None, now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Nút tay: đọc mới Sheet, áp bộ lọc D-120/D-128, gửi khách rồi gửi Admin tin tổng kết theo số mới nhất.

    Đánh giá lại cả khách đã bị lọc buổi sáng. Khách đã nhận chỉ được cập nhật số liệu, trừ khi `include_already_sent`.
    """
    if not _RUN_LOCK.acquire(blocking=False):
        raise DailyReportBusy("Đang có lượt gửi báo cáo ngày khác chạy. Vui lòng thử lại sau ít phút.")
    try:
        if telegram_delivery_paused(db):
            raise TelegramDeliveryPaused("Đang tạm dừng gửi Telegram. Hãy bật lại trước khi gửi số liệu cho khách.")
        current = _utc(now)
        now_vn = current.astimezone(VN_TZ)
        report_date = now_vn.date().isoformat()
        cfg = get_telegram_daily_report_config(db)
        # Bấm trước giờ gửi chính: không khóa khách "không tiêu"/"chờ", để lượt tự động vẫn xét lại khi có số.
        early = cfg["enabled"] and now_vn.strftime("%H:%M") < cfg["send_time"]
        tg = notifier or get_configured_telegram_connector(db)
        batch = _read_manual_batch(db, current)
        # D-131: chưa đủ khách có số liệu thì vẫn gửi khách đã có số, nhưng không chốt "không chi tiêu" cho khách còn lại.
        gate, held = _gate_state(db, report_date), False
        if gate != GATE_PASSED:
            readable = [data for _, data in batch if data["sheet_status"] == SHEET_OK]
            updated = sum(not data["yesterday_row_missing"] for data in readable)
            min_pct = cfg["min_updated_ratio_pct"]
            held = _below_ratio(updated, len(readable), min_pct) or (gate == GATE_HOLD and not readable)
            if gate == GATE_HOLD and not held:  # đủ số liệu: mở cổng, lượt tự động chạy bình thường trở lại
                _mark_gate(db, report_date, GATE_PASSED, updated, len(readable), min_pct, actor=actor)
        provisional = early or held
        queued: list[tuple[int, TelegramOutbox]] = []
        prepared: list[tuple[Customer, dict[str, Any]]] = []
        already_only = filtered = held_input = 0

        for cust, data in batch:
            key = f"{report_date}:{cust.id}"
            pending = _pending_chats(db, cust, report_date)
            item = _check_item(cust, data, pending=pending)
            prepared.append((cust, data))
            if data["sheet_status"] == SHEET_NO_SHEET:
                continue
            hold_input = item["held_for_input"] and bool(pending)
            if not data["sheet_fresh"] or hold_input:
                held_input += hold_input
                state = {**data, "sheet_status": POSSIBLE_MISSING_INPUT} if hold_input else data
                if provisional:
                    _mark(db, DAILY_REPORT_REFRESH_ACTION, "customer", key,
                          {"summary": _summary_snapshot(cust, state, "WAITING")}, actor=actor)
                else:
                    _mark_waiting(db, cust, state, key, actor=actor)
                continue
            _, reason = should_send_report(cust, data)
            targets = (_valid_chat_ids(cust) if include_already_sent else pending) if item["matches_filter"] else []
            if targets:
                html_msg = format_customer_daily_report_html(data)
                for chat_id in targets:
                    outbox = TelegramOutbox(chat_id=chat_id, message=html_msg)
                    db.add(outbox)
                    queued.append((cust.id, outbox))
                    repeated = chat_id not in pending
                    _mark(db, DAILY_REPORT_MANUAL_RESEND_ACTION if repeated else DAILY_REPORT_AUDIT_ACTION, "customer",
                          f"{key}:{chat_id}", {"period": data["period"], "chat_id": chat_id, "manual": True,
                                               "resend": repeated, "summary": _summary_snapshot(cust, data, "SENT")}, actor=actor)
                continue
            if not pending:
                already_only += 1
                action, snapshot = DAILY_REPORT_REFRESH_ACTION, _summary_snapshot(cust, data, "SENT")
            else:
                filtered += 1
                action = DAILY_REPORT_REFRESH_ACTION if provisional else DAILY_REPORT_SKIPPED_ACTION
                if held and data["yesterday_row_missing"]:
                    reason = HOLD_NO_ROW
                snapshot = _summary_snapshot(cust, data, "SKIPPED_FILTERED", reason)
            _mark(db, action, "customer", key, {"reason": reason, "manual": True, "summary": snapshot}, actor=actor)

        db.flush()
        _deliver(db, tg, [row for _, row in queued])
        db.commit()  # giữ khóa chống gửi đúp dù bước tổng kết phía sau lỗi
        sent_ids = {cid for cid, row in queued if row.status == OUTBOX_SENT}
        failed_ids = {cid for cid, row in queued if row.status != OUTBOX_SENT}
        if not provisional:
            _notify_admin_waiting(db, tg, report_date)
            _notify_admin_sheet_problem(db, tg, report_date, SHEET_READ_ERROR)
            _notify_admin_sheet_problem(db, tg, report_date, SHEET_NO_MONTH_TAB)
            _notify_admin_balance_unknown(db, tg, report_date)
        summary_status, _ = _send_admin_summary(
            db, tg, report_date, key=_early_summary_key(report_date) if provisional else report_date, force_updated=force_updated_label,
            meta={"trigger": "MANUAL_RESEND", "include_already_sent": include_already_sent}, actor=actor)
        db.commit()

        items = [_check_item(cust, data, pending=_pending_chats(db, cust, report_date)) for cust, data in prepared]
        issues = sum(item["sheet_status"] != SHEET_OK for item in items)
        logger.info("daily_report_manual_resend %s: actor=%s include_sent=%s sent=%d failed=%d filtered=%d already=%d issues=%d summary=%s",
                    report_date, actor, include_already_sent, len(sent_ids), len(failed_ids), filtered, already_only, issues, summary_status)
        return {
            **_manual_payload(current, items),
            "sent": len(sent_ids),
            "skipped": filtered + already_only + held_input, "skipped_filtered": filtered, "held_for_input": held_input, "skipped_already_sent": already_only,
            "errors": issues + len(failed_ids), "sheet_issues": issues, "delivery_failed": len(failed_ids),
            "admin_summary": summary_status,
        }
    except BaseException:
        db.rollback()
        raise
    finally:
        _RUN_LOCK.release()
