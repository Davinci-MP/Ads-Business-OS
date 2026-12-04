"""Dịch vụ giám sát realtime: cảnh báo ngân sách khách hàng & phát hiện campaign mới / set trộm ads."""

from __future__ import annotations

import html
import logging
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.meta import MetaAPIError, MetaAdsConnector
from app.connectors.telegram import TelegramAPIError, TelegramBotConnector, TelegramDeliveryPaused
from app.models.ad_account import AdAccount
from app.models.campaign import Campaign
from app.models.customer import Customer, DEFAULT_FEE_RATE
from app.models.finance import AuditLog, TelegramOutbox
from app.models.realtime_monitor import CustomerAdHabitProfile, RealtimeAlertLog
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSettings, SheetReportSource
from app.services.sheet_report_store import latest_snapshot
from app.services.meta_sync import compute_drift, get_checkpoint_spend_snapshot, get_current_spend_snapshot

logger = logging.getLogger(__name__)
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
MIN_HABIT_SAMPLES = 5


def _fmt_vnd(amount: Decimal) -> str:
    rounded = amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return f"{rounded:,.0f} đ"


def extract_name_tokens(name: str) -> list[str]:
    """Trích xuất từ khóa chuẩn hóa từ tên chiến dịch để học mẫu đặt tên."""
    parts = re.split(r"[^0-9a-zA-ZÀ-ỹ]+", (name or "").lower())
    seen: list[str] = []
    for part in parts:
        token = part.strip()
        if len(token) < 2 or token.isdigit():
            continue
        if token not in seen:
            seen.append(token)
    return seen


def get_or_create_habit_profile(session: Session, customer_id: int) -> CustomerAdHabitProfile:
    profile = session.scalar(
        select(CustomerAdHabitProfile).where(CustomerAdHabitProfile.customer_id == customer_id)
    )
    if profile is None:
        profile = CustomerAdHabitProfile(
            customer_id=customer_id,
            usual_hours_json=[],
            known_name_tokens_json=[],
            sample_count=0,
            baseline_initialized=False,
        )
        session.add(profile)
        session.flush()
    return profile


def learn_campaign_habit(profile: CustomerAdHabitProfile, campaign_name: str, hour_vn: int) -> None:
    """Cập nhật khung giờ và từ khóa tên campaign quen thuộc của khách hàng."""
    hours = sorted({int(h) for h in (profile.usual_hours_json or [])} | {int(hour_vn)})
    profile.usual_hours_json = hours

    tokens = list(profile.known_name_tokens_json or [])
    for tok in extract_name_tokens(campaign_name):
        if tok not in tokens:
            tokens.append(tok)
    profile.known_name_tokens_json = tokens[:200]
    profile.sample_count = int(profile.sample_count or 0) + 1


def evaluate_campaign_anomaly(
    profile: CustomerAdHabitProfile,
    campaign_name: str,
    hour_vn: int,
) -> tuple[bool, list[str]]:
    """Đối chiếu giờ tạo & tên camp với thói quen khách hàng (chỉ cảnh báo khi đủ >= 5 camp)."""
    if int(profile.sample_count or 0) < MIN_HABIT_SAMPLES:
        return False, []
    reasons: list[str] = []
    usual_hours = {int(h) for h in (profile.usual_hours_json or [])}
    if usual_hours and int(hour_vn) not in usual_hours:
        reasons.append(f"trái giờ ({hour_vn:02d}:00 VN)")
    tokens = set(extract_name_tokens(campaign_name))
    known = set(profile.known_name_tokens_json or [])
    if known and tokens and tokens.isdisjoint(known):
        reasons.append("tên lạ")
    return len(reasons) > 0, reasons


def format_usual_hours_summary(hours: list[int] | None) -> str:
    if not hours:
        return "Chưa đủ dữ liệu"
    sorted_hours = sorted({int(h) for h in hours})
    ranges: list[str] = []
    start = prev = sorted_hours[0]
    for h in sorted_hours[1:]:
        if h == prev + 1:
            prev = h
        else:
            ranges.append(f"{start:02d}:00" if start == prev else f"{start:02d}:00–{prev:02d}:59")
            start = prev = h
    ranges.append(f"{start:02d}:00" if start == prev else f"{start:02d}:00–{prev:02d}:59")
    return ", ".join(ranges)


def _resolve_current_sheet_source(session: Session, period: str) -> Optional[SheetReportSource]:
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


def _extract_customer_sheet_balance(tab: dict[str, Any]) -> Optional[Decimal]:
    for key in ("balance_vnd", "remaining_vnd", "balance", "remaining"):
        raw = tab.get(key)
        if raw is None or str(raw).strip() == "":
            continue
        try:
            dec = Decimal(str(raw).strip())
            if dec.is_finite():
                return dec
        except InvalidOperation:
            continue
    return None


def _customer_meta_drift_with_fee(session: Session, customer: Customer, now: datetime) -> Decimal:
    """Tính tiền trôi Meta phát sinh trong ngày kèm phí dịch vụ (Decimal, ROUND_HALF_UP)."""
    campaigns = session.scalars(select(Campaign).where(Campaign.customer_id == customer.id)).all()
    drift_total = Decimal("0")
    for camp in campaigns:
        latest = get_current_spend_snapshot(session, camp.id)
        checkpoint = get_checkpoint_spend_snapshot(session, camp.id, now)
        if latest is None or checkpoint is None or latest.id == checkpoint.id:
            continue
        drift = compute_drift(Decimal(latest.spend_amount), Decimal(checkpoint.spend_amount))
        if drift > 0:
            drift_total += drift
    if drift_total <= 0:
        return Decimal("0")
    fee_rate = Decimal(str(customer.fee_rate if customer.fee_rate is not None else DEFAULT_FEE_RATE))
    return (drift_total * (Decimal("1") + fee_rate)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _send_or_queue(
    session: Session,
    notifier: TelegramBotConnector,
    chat_id: Optional[str],
    message: str,
    reply_markup: Optional[dict[str, Any]] = None,
) -> None:
    try:
        if chat_id:
            notifier.send_message(chat_id, message, reply_markup=reply_markup)
        else:
            notifier.send_admin_message(message, reply_markup=reply_markup)
    except (TelegramAPIError, TelegramDeliveryPaused) as exc:
        session.add(
            TelegramOutbox(
                chat_id=chat_id,
                message=message,
                last_error=f"{type(exc).__name__}: {exc}",
            )
        )


def build_topup_reminder_message(
    customer_name: str, title: str, remaining: Decimal, pay_cfg: dict[str, Any]
) -> str:
    """Nội dung nhắc nạp gửi cho khách: dùng chung cho cron cảnh báo và gửi tay."""
    payment_lines: list[str] = []
    if pay_cfg.get("usdt_trc20_address"):
        payment_lines.append(
            f"1️⃣ <b>USDT (TRC20)</b>: <code>{html.escape(pay_cfg['usdt_trc20_address'])}</code>"
        )
    if pay_cfg.get("bank_account_number") or pay_cfg.get("bank_name"):
        bank_parts = []
        if pay_cfg.get("bank_name"):
            bank_parts.append(html.escape(pay_cfg["bank_name"]))
        if pay_cfg.get("bank_account_number"):
            bank_parts.append(f"STK: <code>{html.escape(pay_cfg['bank_account_number'])}</code>")
        if pay_cfg.get("bank_account_holder"):
            bank_parts.append(f"Chủ TK: {html.escape(pay_cfg['bank_account_holder'])}")
        if pay_cfg.get("bank_transfer_note"):
            bank_parts.append(f"Nội dung: <code>{html.escape(pay_cfg['bank_transfer_note'])}</code>")
        payment_lines.append("2️⃣ <b>Ngân hàng</b>: " + " · ".join(bank_parts))

    message = (
        f"<b>{title}</b>\n"
        f"Kính gửi <b>{html.escape(customer_name)}</b>,\n"
        f"• Ngân sách còn lại ước tính: <b>{_fmt_vnd(remaining)}</b>\n"
        f"Vui lòng nạp thêm ngân sách để chiến dịch quảng cáo không bị gián đoạn."
    )
    if payment_lines:
        message += "\n\n<b>Thông tin thanh toán:</b>\n" + "\n".join(payment_lines)
    return message


def check_customer_budget_alerts(
    session: Session,
    notifier: Optional[TelegramBotConnector] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Kiểm tra ngân sách còn lại thực tế của từng khách và gửi cảnh báo Telegram (chống spam theo ngày)."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    vn_now = current.astimezone(VN_TZ)
    vn_date = vn_now.date()
    period = vn_now.strftime("%Y-%m")

    source = _resolve_current_sheet_source(session, period)
    if source is None:
        return {"checked": 0, "alerted": 0, "skipped": 0, "reason": "no_sheet_source"}
    snapshot = latest_snapshot(session, source.id)
    if snapshot is None:
        return {"checked": 0, "alerted": 0, "skipped": 0, "reason": "no_snapshot"}

    tabs_by_sheet_id = {
        t.get("sheet_id"): t for t in (snapshot.report.get("customers") or []) if t.get("sheet_id")
    }
    links = session.scalars(
        select(SheetReportCustomerLink).where(
            SheetReportCustomerLink.source_id == source.id,
            SheetReportCustomerLink.active.is_(True),
        )
    ).all()
    link_by_customer = {link.customer_id: link for link in links}

    notifier = notifier or TelegramBotConnector()
    customers = session.scalars(
        select(Customer).where(Customer.is_active.is_(True)).order_by(Customer.id)
    ).all()

    checked = 0
    alerted = 0
    skipped = 0
    for customer in customers:
        link = link_by_customer.get(customer.id)
        if not link:
            continue
        tab = tabs_by_sheet_id.get(link.sheet_id)
        if not tab:
            continue
        sheet_balance = _extract_customer_sheet_balance(tab)
        if sheet_balance is None:
            continue
        checked += 1

        drift_cost = _customer_meta_drift_with_fee(session, customer, current)
        actual_remaining = (sheet_balance - drift_cost).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        threshold = customer.budget_alert_threshold_vnd
        if actual_remaining <= Decimal("0"):
            level = "ZERO"
            severity = "CRITICAL"
        elif threshold is not None and actual_remaining <= Decimal(str(threshold)):
            level = "LOW"
            severity = "WARNING"
        else:
            continue

        idem_key = f"budget:{vn_date.isoformat()}:{customer.id}:{level}"
        if session.scalar(select(RealtimeAlertLog.id).where(RealtimeAlertLog.idempotency_key == idem_key)):
            skipped += 1
            continue

        session.add(
            RealtimeAlertLog(
                alert_type="BUDGET_ALERT",
                idempotency_key=idem_key,
                customer_id=customer.id,
                severity=severity,
                detail_json={
                    "sheet_balance": str(sheet_balance),
                    "drift_with_fee": str(drift_cost),
                    "actual_remaining": str(actual_remaining),
                    "threshold": str(threshold) if threshold is not None else None,
                    "level": level,
                },
            )
        )

        title = "🚨 HẾT NGÂN SÁCH QUẢNG CÁO" if level == "ZERO" else "⚠️ SẮP HẾT NGÂN SÁCH QUẢNG CÁO"
        admin_msg = (
            f"<b>{title}</b>\n"
            f"• Khách hàng: <b>{html.escape(customer.name)}</b>\n"
            f"• Số dư Sheet: <b>{_fmt_vnd(sheet_balance)}</b>\n"
            f"• Tiền trôi Meta (+phí): <b>{_fmt_vnd(drift_cost)}</b>\n"
            f"• Còn lại thực tế: <b>{_fmt_vnd(actual_remaining)}</b>"
        )
        if threshold is not None:
            admin_msg += f"\n• Ngưỡng cảnh báo: {_fmt_vnd(Decimal(str(threshold)))}"
        _send_or_queue(session, notifier, None, admin_msg)

        from app.models.customer import get_customer_telegram_contacts

        private_chat_ids: list[str] = []
        for ct in get_customer_telegram_contacts(customer):
            cid = ct["chat_id"]
            if cid and not cid.startswith("-") and ct["username"] and cid not in private_chat_ids:
                private_chat_ids.append(cid)

        if private_chat_ids:
            from app.services.app_settings import get_realtime_monitor_config

            cust_msg = build_topup_reminder_message(
                customer.name, title, actual_remaining, get_realtime_monitor_config(session)
            )
            for target_cid in private_chat_ids:
                _send_or_queue(session, notifier, target_cid, cust_msg)

        alerted += 1

    session.flush()
    return {"checked": checked, "alerted": alerted, "skipped": skipped}


def detect_new_campaigns_and_anomalies(
    session: Session,
    new_campaigns_info: list[tuple[Campaign, AdAccount, bool]],
    notifier: Optional[TelegramBotConnector] = None,
    now: Optional[datetime] = None,
    daily_budget_map: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Phát hiện campaign mới và kiểm tra dấu hiệu set trộm ads (trái giờ / tên lạ)."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    notifier = notifier or TelegramBotConnector()

    alerted = 0
    suspicious_count = 0
    baseline_learned = 0

    for campaign, account, had_existing_campaigns in new_campaigns_info:
        if campaign.customer_id is None:
            continue
        customer = session.get(Customer, campaign.customer_id)
        if customer is None:
            continue
        profile = get_or_create_habit_profile(session, customer.id)
        created_at = campaign.created_at or current
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        created_vn = created_at.astimezone(VN_TZ)
        hour_vn = created_vn.hour

        if not had_existing_campaigns:
            # Bỏ qua lần sync khởi tạo đầu tiên của TKQC để tránh báo giả hàng loạt; vẫn học thói quen.
            learn_campaign_habit(profile, campaign.name, hour_vn)
            profile.baseline_initialized = True
            baseline_learned += 1
            continue

        idem_key = f"campaign:{campaign.meta_campaign_id}"
        if session.scalar(select(RealtimeAlertLog.id).where(RealtimeAlertLog.idempotency_key == idem_key)):
            continue

        is_suspicious, reasons = evaluate_campaign_anomaly(profile, campaign.name, hour_vn)
        if is_suspicious:
            suspicious_count += 1
            assessment = f"🚨 Nghi ngờ bất thường: {', '.join(reasons)}"
            header = "🚨 CẢNH BÁO NGHI NGỜ SET TRỘM ADS"
        else:
            learn_campaign_habit(profile, campaign.name, hour_vn)
            assessment = "Bình thường"
            header = "📢 PHÁT HIỆN CHIẾN DỊCH MỚI"

        session.add(
            RealtimeAlertLog(
                alert_type="NEW_CAMPAIGN",
                idempotency_key=idem_key,
                customer_id=customer.id,
                meta_campaign_id=campaign.meta_campaign_id,
                ad_account_meta_id=account.meta_ad_account_id,
                severity="SUSPICIOUS" if is_suspicious else "NORMAL",
                detail_json={
                    "campaign_name": campaign.name,
                    "hour_vn": hour_vn,
                    "reasons": reasons,
                },
            )
        )

        daily_budget_val = (daily_budget_map or {}).get(campaign.meta_campaign_id)
        budget_line = (
            f"\n• Ngân sách ngày: <b>{html.escape(str(daily_budget_val))}</b>"
            if daily_budget_val not in (None, "", 0, "0")
            else ""
        )
        msg = (
            f"<b>{header}</b>\n"
            f"• Khách hàng: <b>{html.escape(customer.name)}</b>\n"
            f"• TKQC: <code>{html.escape(account.meta_ad_account_id)}</code>\n"
            f"• Tên chiến dịch: <b>{html.escape(campaign.name)}</b>\n"
            f"• Giờ tạo: <b>{created_vn.strftime('%H:%M %d/%m/%Y')}</b> (VN){budget_line}\n"
            f"• Đánh giá: <b>{html.escape(assessment)}</b>"
        )
        markup = {
            "inline_keyboard": [
                [
                    {
                        "text": "⏸️ Tạm dừng Camp ngay",
                        "callback_data": f"camp_pause:{campaign.meta_campaign_id}",
                    },
                    {
                        "text": "✅ Chính chủ (Lưu thói quen)",
                        "callback_data": f"camp_ok:{campaign.meta_campaign_id}",
                    },
                ]
            ]
        }
        _send_or_queue(session, notifier, None, msg, reply_markup=markup)
        alerted += 1

    session.flush()
    return {
        "alerted": alerted,
        "suspicious": suspicious_count,
        "baseline_learned": baseline_learned,
    }


def confirm_campaign_owner(session: Session, meta_campaign_id: str, actor: str = "telegram_admin") -> dict[str, Any]:
    """Admin xác nhận campaign mới là chính chủ -> cập nhật hồ sơ thói quen."""
    campaign = session.scalar(select(Campaign).where(Campaign.meta_campaign_id == meta_campaign_id))
    if campaign is None:
        return {"ok": False, "message": f"Không tìm thấy chiến dịch {meta_campaign_id}."}
    if campaign.customer_id is not None:
        profile = get_or_create_habit_profile(session, campaign.customer_id)
        created_at = campaign.created_at or datetime.now(timezone.utc)
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        hour_vn = created_at.astimezone(VN_TZ).hour
        learn_campaign_habit(profile, campaign.name, hour_vn)

    alert_log = session.scalar(
        select(RealtimeAlertLog).where(RealtimeAlertLog.idempotency_key == f"campaign:{meta_campaign_id}")
    )
    if alert_log is not None:
        alert_log.resolved_status = "CONFIRMED_OWNER"

    session.add(
        AuditLog(
            actor=actor,
            action="campaign_owner_confirmed",
            entity_type="campaign",
            entity_id=meta_campaign_id,
            detail={"name": campaign.name, "customer_id": campaign.customer_id},
        )
    )
    session.flush()
    return {
        "ok": True,
        "message": f"✅ Đã xác nhận chính chủ và ghi nhớ thói quen cho chiến dịch <code>{html.escape(campaign.name)}</code>.",
    }


def pause_campaign_from_alert(
    session: Session,
    meta_campaign_id: str,
    meta_connector: MetaAdsConnector,
    actor: str = "telegram_admin",
) -> dict[str, Any]:
    """Admin bấm tạm dừng campaign nghi ngờ set trộm -> gọi Meta API set status PAUSED."""
    campaign = session.scalar(select(Campaign).where(Campaign.meta_campaign_id == meta_campaign_id))
    if campaign is None:
        return {"ok": False, "message": f"Không tìm thấy chiến dịch {meta_campaign_id}."}
    try:
        meta_connector.update_campaign_status(meta_campaign_id, "PAUSED")
    except MetaAPIError as exc:
        return {"ok": False, "message": f"❌ Không thể tạm dừng trên Meta: {html.escape(str(exc))}"}

    campaign.meta_status = "PAUSED"
    if campaign.stopped_at is None:
        campaign.stopped_at = datetime.now(timezone.utc)

    alert_log = session.scalar(
        select(RealtimeAlertLog).where(RealtimeAlertLog.idempotency_key == f"campaign:{meta_campaign_id}")
    )
    if alert_log is not None:
        alert_log.resolved_status = "PAUSED"

    session.add(
        AuditLog(
            actor=actor,
            action="campaign_paused_from_alert",
            entity_type="campaign",
            entity_id=meta_campaign_id,
            detail={"name": campaign.name, "customer_id": campaign.customer_id},
        )
    )
    session.flush()
    return {
        "ok": True,
        "message": f"⏸️ Đã tạm dừng chiến dịch <code>{html.escape(campaign.name)}</code> (<code>{html.escape(meta_campaign_id)}</code>) trên Meta.",
    }


def stop_all_customer_campaigns(
    session: Session,
    customer: Customer,
    meta_connector: MetaAdsConnector,
    notifier: Optional[TelegramBotConnector] = None,
    actor: str = "telegram_customer",
) -> dict[str, Any]:
    """Khách hàng tự tắt khẩn cấp toàn bộ chiến dịch ACTIVE của riêng mình (PAUSED)."""
    active_camps = session.scalars(
        select(Campaign).where(
            Campaign.customer_id == customer.id,
            Campaign.meta_status == "ACTIVE",
        )
    ).all()
    if not active_camps:
        return {
            "ok": True,
            "paused_count": 0,
            "failed_count": 0,
            "message": "ℹ️ Hiện không có chiến dịch nào đang chạy (ACTIVE) để tắt.",
        }

    paused: list[str] = []
    failed: list[str] = []
    now = datetime.now(timezone.utc)
    for camp in active_camps:
        try:
            meta_connector.update_campaign_status(camp.meta_campaign_id, "PAUSED")
            camp.meta_status = "PAUSED"
            if camp.stopped_at is None:
                camp.stopped_at = now
            paused.append(camp.meta_campaign_id)
        except MetaAPIError as exc:
            failed.append(f"{camp.meta_campaign_id}: {exc}")

    session.add(
        AuditLog(
            actor=actor,
            action="customer_emergency_stop_all_ads",
            entity_type="customer",
            entity_id=str(customer.id),
            detail={"paused_campaigns": paused, "failed": failed},
        )
    )
    session.flush()

    if notifier is not None:
        admin_msg = (
            f"🛑 <b>KHÁCH HÀNG TẮT KHẨN CẤP QUẢNG CÁO</b>\n"
            f"• Khách hàng: <b>{html.escape(customer.name)}</b>\n"
            f"• Đã tạm dừng: <b>{len(paused)}</b> chiến dịch ACTIVE\n"
            f"• Lỗi (nếu có): <b>{len(failed)}</b>"
        )
        _send_or_queue(session, notifier, None, admin_msg)

    cust_msg = f"⏸️ Đã tạm dừng khẩn cấp <b>{len(paused)}</b> chiến dịch đang chạy của bạn."
    if failed:
        cust_msg += f"\n⚠️ Có {len(failed)} chiến dịch chưa tắt được, Admin đã được thông báo để hỗ trợ."
    return {
        "ok": True,
        "paused_count": len(paused),
        "failed_count": len(failed),
        "message": cust_msg,
    }


def notify_customer_ad_account_changes(
    session: Session,
    notifier: Optional[TelegramBotConnector] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Thông báo biến động TKQC tức thì cho Khách (DIE/Hạn chế hoặc mới được cấp TKQC)."""
    from app.models.via import SyncedAdAccount
    from app.services.app_settings import is_telegram_role_permitted

    if not is_telegram_role_permitted(session, "customer_linked", "customer_ad_account_alerts"):
        return {"checked": 0, "alerts": 0, "skipped_disabled": True}

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    vn_date = current.astimezone(VN_TZ).date()

    accounts = session.scalars(
        select(SyncedAdAccount).where(SyncedAdAccount.customer_id.isnot(None))
    ).all()
    if not accounts:
        return {"checked": 0, "alerts": 0}

    cust_ids = {int(a.customer_id) for a in accounts if a.customer_id is not None}
    customers = {
        c.id: c
        for c in session.scalars(select(Customer).where(Customer.id.in_(cust_ids), Customer.is_active.is_(True))).all()
    }

    alerted = 0
    for acc in accounts:
        cust = customers.get(acc.customer_id) if acc.customer_id is not None else None
        if cust is None:
            continue

        act_clean = str(acc.act_id or "").removeprefix("act_")
        is_die = (acc.account_status is not None and acc.account_status != 1) or (
            str(acc.status_dot or "").upper() == "DIE"
        )
        created_ts = getattr(acc, "created_at", None) or getattr(acc, "created_time", None)
        is_new_active = (
            not is_die
            and acc.account_status == 1
            and created_ts is not None
            and (current - (created_ts.replace(tzinfo=timezone.utc) if created_ts.tzinfo is None else created_ts)).total_seconds() <= 86400
        )

        event_type: Optional[str] = None
        if is_die:
            event_type = "DIE"
        elif is_new_active:
            event_type = "NEW"
        if event_type is None:
            continue

        vn_stamp = current.astimezone(VN_TZ).strftime("%H:%M %d/%m/%Y")
        status_map = {
            2: "Vô hiệu hóa (Disabled)",
            3: "Nợ chưa thanh toán (Unsettled)",
            7: "Đang xét duyệt rủi ro (Pending Risk Review)",
            8: "Chờ thanh toán (Pending Settlement)",
            9: "Đang ân hạn (In Grace Period)",
            101: "Đã đóng (Closed)",
        }
        status_label = status_map.get(
            int(acc.account_status) if acc.account_status is not None else -1,
            f"DIE / Vô hiệu hóa (Mã {acc.account_status})" if acc.account_status is not None else "DIE / Vô hiệu hóa",
        )
        act_display = act_clean

        if event_type == "DIE":
            text = (
                f"🚨 <b>CẢNH BÁO TÀI KHOẢN QUẢNG CÁO DIE / HẠN CHẾ</b>\n"
                f"• Khách hàng: <b>{html.escape(cust.name)}</b>\n"
                f"• TKQC: <b>{html.escape(acc.name or act_display)}</b> (<code>{html.escape(act_display)}</code>)\n"
                f"• Trạng thái: <b>{html.escape(status_label)}</b>\n"
                f"• Phát hiện lúc: <b>{vn_stamp}</b> (giờ VN)\n"
                f"💬 Vui lòng liên hệ CSKH / nhân viên phụ trách để kiểm tra hoặc đổi TKQC mới."
            )
        else:
            text = (
                f"🆕 <b>CẤP TÀI KHOẢN QUẢNG CÁO MỚI</b>\n"
                f"• Khách hàng: <b>{html.escape(cust.name)}</b>\n"
                f"• TKQC: <b>{html.escape(acc.name or act_display)}</b> (<code>{html.escape(act_display)}</code>)\n"
                f"• Trạng thái: <b>LIVE</b>\n"
                f"• Thời điểm: <b>{vn_stamp}</b> (giờ VN)"
            )

        from app.models.customer import get_customer_telegram_contacts

        target_cids: list[str] = []
        for ct in get_customer_telegram_contacts(cust):
            cid = ct["chat_id"]
            if cid and not cid.startswith("-") and ct["username"] and cid not in target_cids:
                target_cids.append(cid)
        grp_cid = (cust.group_chat_id or "").strip()
        if grp_cid and grp_cid not in target_cids:
            target_cids.append(grp_cid)

        sent_for_acc = 0
        for target_cid in target_cids:
            per_chat_idem = f"cust_acc:{vn_date.isoformat()}:{act_clean}:{event_type}:{cust.id}:{target_cid}"
            if session.scalar(select(RealtimeAlertLog.id).where(RealtimeAlertLog.idempotency_key == per_chat_idem)):
                continue
            session.add(
                RealtimeAlertLog(
                    alert_type=f"CUSTOMER_AD_ACCOUNT_{event_type}",
                    idempotency_key=per_chat_idem,
                    customer_id=cust.id,
                    severity="CRITICAL" if event_type == "DIE" else "INFO",
                    detail_json={"act_id": act_clean, "name": acc.name, "account_status": acc.account_status, "chat_id": target_cid},
                )
            )
            _send_or_queue(session, notifier, target_cid, text)
            sent_for_acc += 1
        if sent_for_acc > 0:
            alerted += 1

    session.flush()
    return {"checked": len(accounts), "alerts": alerted}
