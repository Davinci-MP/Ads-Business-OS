"""Báo cáo ngân sách hàng ngày qua Telegram cho khách hàng (đọc từ Google Sheet snapshot)."""

from __future__ import annotations

import html
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.sheets import SheetsAPIError, SheetsAuthError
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
from app.services.sheet_report_store import SyncBusy, latest_snapshot, sync_source
from app.services.telegram_bot import get_configured_telegram_connector

logger = logging.getLogger(__name__)
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
DAILY_REPORT_AUDIT_ACTION = "telegram_daily_customer_report"
# D-120: trạng thái trong ngày lưu bằng AuditLog (không thêm bảng/migration), khóa `{ngày VN}:{customer_id}`.
DAILY_REPORT_WAITING_ACTION = "telegram_daily_report_waiting"      # WAITING_SHEET_UPDATE
DAILY_REPORT_SKIPPED_ACTION = "telegram_daily_report_skipped"      # lọc: không cần báo
DAILY_REPORT_ADMIN_NOTICE_ACTION = "telegram_daily_report_admin_notice"  # khóa `{ngày VN}`
DAILY_REPORT_BALANCE_NOTICE_ACTION = "telegram_daily_report_balance_notice"  # khóa `{ngày VN}`
RETRY_START, RETRY_END = "11:50", "17:00"  # khung gửi bù (giờ VN)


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
    return next((value.strip() for value in (customer.public_sheet_url, customer.sheet_url)
                 if value and value.strip()), None)


def eligible_customers(session: Session, period: Optional[str] = None) -> list[Customer]:
    """Khách active có Telegram hợp lệ và nguồn Sheet mà renderer báo cáo đọc được."""
    from app.models.customer import get_customer_telegram_contacts

    rows = session.scalars(
        select(Customer)
        .where(Customer.is_active.is_(True))
        .order_by(Customer.id)
    ).all()
    source = _resolve_current_source(session, period or datetime.now(VN_TZ).strftime("%Y-%m"))
    linked_ids = set(session.scalars(select(SheetReportCustomerLink.customer_id).where(
        SheetReportCustomerLink.source_id == source.id, SheetReportCustomerLink.active.is_(True),
    ))) if source and (source.spreadsheet_id or "").strip() else set()
    out: list[Customer] = []
    for c in rows:
        contacts = get_customer_telegram_contacts(c)
        if (report_sheet_url(c) or c.id in linked_ids) and any(ct["chat_id"] and ct["username"] for ct in contacts):
            out.append(c)
    return out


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


def _load_tab(session: Session, customer: Customer, period: str, sync_sheet: bool) -> tuple[Optional[dict[str, Any]], Optional[str], Optional[str]]:
    """(tab, sheet_url, lỗi quyền) của tab tháng `period` — ưu tiên link riêng, sau đó snapshot nội bộ."""
    tab: Optional[dict[str, Any]] = None
    direct_url_raw = report_sheet_url(customer)
    sheet_url = (customer.public_sheet_url or "").strip() or None
    auth_error_msg: Optional[str] = None

    # Ưu tiên 1: Đọc trực tiếp từ link Sheet Team/Khách (public_sheet_url hoặc sheet_url riêng)
    if direct_url_raw:
        from app.services.customer_sheets import read_customer_direct_sheet_tab

        try:
            direct_res = read_customer_direct_sheet_tab(customer, period=period)
            tab = direct_res.get("tab")
            sheet_url = ((customer.public_sheet_url or "").strip()
                         or (direct_res.get("public_sheet_url") or "").strip() or direct_url_raw)
        except SheetsAuthError as exc:
            logger.warning("Thiếu quyền Service Account khi đọc Sheet khách %s: %s", customer.id, exc)
            auth_error_msg = "Lỗi quyền Service Account (chưa share file Sheet)"
        except (SheetsAPIError, ValueError) as exc:
            logger.warning("Không đọc trực tiếp được Sheet khách %s: %s", customer.id, exc)

    # Ưu tiên 2: Nếu khách chưa có link riêng -> lấy số liệu từ SheetReportSource (KHÔNG lộ link Sheet Nội bộ)
    if tab is None and not direct_url_raw:
        source = _resolve_current_source(session, period)
        if sync_sheet and source is not None:
            try:
                sync_source(session, source.id, "DAILY_REPORT")
            except (SheetsAPIError, SyncBusy, ValueError):
                logger.warning("Không sync lại được Sheet trước giờ gửi báo cáo (source=%s)", source.id)

        tab = linked_snapshot_tab(session, customer.id, period)

    return tab, sheet_url, auth_error_msg


def build_customer_daily_report(
    session: Session,
    customer: Customer,
    *,
    now: Optional[datetime] = None,
    sync_sheet: bool = False,
) -> dict[str, Any]:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    now_vn = current.astimezone(VN_TZ)
    period = now_vn.strftime("%Y-%m")
    yesterday_vn = (now_vn - timedelta(days=1)).date()
    yesterday_iso = yesterday_vn.isoformat()
    yesterday_ddmmyyyy = yesterday_vn.strftime("%d/%m/%Y")

    tab, sheet_url, auth_error_msg = _load_tab(session, customer, period, sync_sheet)

    totals = (tab or {}).get("tab_source_totals") or {}
    month_spend_val = (totals.get("spend_vnd") or {}).get("value")
    month_balance_val = (totals.get("current_balance") or {}).get("value")

    month_spend_text = _fmt_vnd(month_spend_val) or auth_error_msg or "Chưa có số liệu"
    month_balance_text = _fmt_vnd(month_balance_val) or auth_error_msg or "Chưa có số liệu"
    yesterday_tab = tab
    if yesterday_vn.strftime("%Y-%m") != period:  # ngày 1: "hôm qua" thuộc tab tháng trước
        yesterday_tab, _, _ = _load_tab(session, customer, yesterday_vn.strftime("%Y-%m"), False)
    yesterday_spend_text = _extract_yesterday_spend(yesterday_tab, yesterday_iso)
    yesterday_totals = _yesterday_totals(yesterday_tab, yesterday_iso)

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
        "sheet_error": auth_error_msg,
        # D-120: dữ liệu có cấu trúc để lọc/kiểm tra độ mới (Decimal dạng chuỗi)
        "sheet_fresh": yesterday_totals is not None,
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


def _mark(session: Session, action: str, entity_type: str, entity_id: str, detail: dict[str, Any]) -> None:
    session.add(AuditLog(actor="daily_customer_report_job", action=action, entity_type=entity_type,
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


def _valid_chat_ids(cust: Customer) -> list[str]:
    from app.models.customer import get_customer_telegram_contacts

    out: list[str] = []
    for ct in get_customer_telegram_contacts(cust):
        if ct["chat_id"] and ct["username"] and ct["chat_id"] not in out:
            out.append(ct["chat_id"])
    return out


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
    if not force:
        if not data["sheet_fresh"]:
            if not _has_marker(db, DAILY_REPORT_WAITING_ACTION, [key]):
                _mark(db, DAILY_REPORT_WAITING_ACTION, "customer", key,
                      {"status": "WAITING_SHEET_UPDATE", "sheet_error": data.get("sheet_error"), "name": cust.name})
                stats["waiting"] += 1
            return
        ok, reason = should_send_report(cust, data)
        if not ok:
            _mark(db, DAILY_REPORT_SKIPPED_ACTION, "customer", key, {"reason": reason})
            stats["skipped_filtered"] += 1
            return
    html_msg = format_customer_daily_report_html(data)
    for target_cid in pending:
        outbox = TelegramOutbox(chat_id=target_cid, message=html_msg)
        db.add(outbox)
        _mark(db, DAILY_REPORT_AUDIT_ACTION, "customer", f"{key}:{target_cid}", {"period": data["period"], "chat_id": target_cid})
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


def _waiting_customer_ids(db: Session, report_date: str) -> list[int]:
    """Khách có WAITING hôm nay mà CHƯA đã gửi/đã lọc."""
    ids: list[int] = []
    for entity_id in db.scalars(select(AuditLog.entity_id).where(
            AuditLog.action == DAILY_REPORT_WAITING_ACTION, AuditLog.entity_type == "customer",
            AuditLog.entity_id.like(report_date + ":%")).order_by(AuditLog.id)):
        cid = int(entity_id.split(":")[1])
        key = f"{report_date}:{cid}"
        if cid not in ids and not _has_marker(db, DAILY_REPORT_SKIPPED_ACTION, [key]) and not _any_sent_today(db, report_date, cid):
            ids.append(cid)
    return ids


def _notify_admin_waiting(db: Session, tg: TelegramBotConnector, report_date: str) -> bool:
    """1 tin gom/ngày cho Admin: các khách chưa cập nhật số liệu hôm qua."""
    if _has_marker(db, DAILY_REPORT_ADMIN_NOTICE_ACTION, [report_date]):
        return False
    ids = _waiting_customer_ids(db, report_date)
    admin = str(getattr(tg, "admin_chat_id", "") or "").strip()
    if not ids or not admin:
        return False
    names = [(db.get(Customer, cid).name if db.get(Customer, cid) else f"#{cid}") for cid in ids]
    text = ("⏳ <b>CHƯA CẬP NHẬT SỐ LIỆU HÔM QUA</b>\n"
            "Các khách sau chưa có dòng chi tiêu của ngày hôm qua trên Sheet, báo cáo ngân sách tạm hoãn "
            f"(hệ thống tự gửi bù đến {RETRY_END} khi Sheet có số liệu):\n"
            + "\n".join(f"• {html.escape(n)}" for n in names))
    _mark(db, DAILY_REPORT_ADMIN_NOTICE_ACTION, "customer", report_date, {"customers": ids})
    db.flush()
    try:
        tg.send_message(admin, text, parse_mode="HTML")
    except (TelegramAPIError, TelegramDeliveryPaused):
        db.add(TelegramOutbox(chat_id=admin, message=text, last_error="admin notice"))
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
        if cust is not None and cust.name not in names:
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


def _new_stats() -> dict[str, Any]:
    return {"skipped_duplicate": 0, "waiting": 0, "skipped_filtered": 0}


def run_daily_customer_report_job(
    session: Optional[Session] = None,
    *,
    notifier: Optional[TelegramBotConnector] = None,
    now: Optional[datetime] = None,
    force: bool = False,
    sync_sheet: bool = False,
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

        customers = eligible_customers(db, period=now_vn.strftime("%Y-%m"))
        if sync_sheet and customers:
            src = _resolve_current_source(db, now_vn.strftime("%Y-%m"))
            if src is not None:
                try:
                    sync_source(db, src.id, "DAILY_REPORT")
                except (SheetsAPIError, SyncBusy, ValueError):
                    pass

        tg = notifier or get_configured_telegram_connector(db)
        queued_rows: list[TelegramOutbox] = []
        stats = _new_stats()
        for cust in customers:
            # Khách WAITING chỉ được kiểm tra lại ở lượt gửi bù (tránh đọc Sheet mỗi phút).
            if not force and _has_marker(db, DAILY_REPORT_WAITING_ACTION, [f"{report_date}:{cust.id}"]):
                continue
            _process_customer(db, cust, current, report_date, stats, queued_rows, force=force)

        db.flush()
        admin_notified = False if force else _notify_admin_waiting(db, tg, report_date)
        balance_notified = False if force else _notify_admin_balance_unknown(db, tg, report_date)
        sent_count = _deliver(db, tg, queued_rows)
        db.commit()
        return {
            "status": "completed",
            "report_date": report_date,
            "eligible": len(customers),
            "queued": len(queued_rows),
            "sent": sent_count,
            "admin_notified": admin_notified,
            "balance_notified": balance_notified,
            **stats,
        }
    finally:
        if own_session:
            db.close()


def run_daily_report_retry_job(
    session: Optional[Session] = None,
    *,
    notifier: Optional[TelegramBotConnector] = None,
    now: Optional[datetime] = None,
    sync_sheet: bool = True,
) -> dict[str, Any]:
    """Gửi bù (D-120): chỉ khách WAITING_SHEET_UPDATE của hôm nay, trong khung 11:50–17:00 giờ VN.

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
        if hhmm < max(RETRY_START, cfg["send_time"]):
            return {"status": "before_retry_window", "now": hhmm, "sent": 0}
        if hhmm > RETRY_END:
            return {"status": "retry_window_closed", "now": hhmm, "sent": 0}
        if telegram_delivery_paused(db):
            return {"status": "paused", "sent": 0}
        ids = _waiting_customer_ids(db, report_date)
        if not ids:
            return {"status": "nothing_waiting", "sent": 0}

        eligible = {c.id: c for c in eligible_customers(db, period=now_vn.strftime("%Y-%m"))}
        if sync_sheet:
            src = _resolve_current_source(db, now_vn.strftime("%Y-%m"))
            if src is not None:
                try:
                    sync_source(db, src.id, "DAILY_REPORT")
                except (SheetsAPIError, SyncBusy, ValueError):
                    pass
        tg = notifier or get_configured_telegram_connector(db)
        queued_rows: list[TelegramOutbox] = []
        stats = _new_stats()
        for cid in ids:
            cust = eligible.get(cid)
            if cust is not None:
                _process_customer(db, cust, current, report_date, stats, queued_rows)
        sent = _deliver(db, tg, queued_rows)
        _notify_admin_balance_unknown(db, tg, report_date)
        db.commit()
        return {"status": "completed", "report_date": report_date, "checked": len(ids), "queued": len(queued_rows),
                "sent": sent, "still_waiting": len(_waiting_customer_ids(db, report_date)), **stats}
    finally:
        if own_session:
            db.close()
