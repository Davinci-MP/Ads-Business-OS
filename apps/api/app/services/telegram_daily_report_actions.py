"""Nút thao tác báo cáo ngày trên Telegram.

Admin (D-131): `dr:chk:<ngày>` kiểm tra Sheet, `dr:snd:<ngày>` gửi khách chưa nhận.
Nhóm nhân viên hoặc Admin (D-132): `dr:done:<ngày>` / lệnh `/done_sheet` báo đã cập nhật xong Sheet; job nhắc mỗi sáng.
"""
from __future__ import annotations

import html
import logging
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Callable, Optional

from sqlalchemy.orm import Session

from app.connectors.sheets import sheets_read_batch
from app.connectors.telegram import TelegramAPIError, TelegramBotConnector, TelegramDeliveryPaused
from app.db import SessionLocal
from app.models.finance import TelegramOutbox
from app.models.telegram import TelegramActivityLog
from app.services import daily_customer_report as report
from app.services.app_settings import get_telegram_daily_report_config, telegram_delivery_paused
from app.services.telegram_bm_shares import approval_actor

logger = logging.getLogger(__name__)
CALLBACK_PREFIX = "dr:"
_DATA_RE = re.compile(r"dr:(chk|snd|done):(\d{4}-\d{2}-\d{2})")
_COOLDOWN_SEC = {"chk": 10, "snd": 60, "done": 120}
_STARTED = {"chk": "Đang đọc Sheet…", "snd": "Đang gửi cho khách chưa nhận…", "done": "Đang kiểm tra Sheet…"}
STAFF_REMINDER_ACTION = "telegram_daily_report_staff_reminder"  # khóa `{ngày VN}`
REMINDER_WINDOW_MIN = 30  # hệ thống khởi động lại/bật muộn hơn khung này thì bỏ lượt nhắc hôm nay

_claim_lock = threading.Lock()
_running = False
_finished: dict[str, float] = {}


def _claim(action: str) -> Optional[str]:
    """Giữ lượt xử lý; trả lý do nếu đang có lượt khác hoặc vừa xong (bấm đúp)."""
    global _running
    with _claim_lock:
        if _running:
            return "Đang xử lý, vui lòng đợi kết quả."
        if time.monotonic() - _finished.get(action, float("-inf")) < _COOLDOWN_SEC[action]:
            return "Vừa xử lý xong, xem kết quả bên dưới."
        _running = True
        return None


def _release(action: str, *, done: bool) -> None:
    """done=False: thao tác lỗi, cho bấm lại ngay."""
    global _running
    with _claim_lock:
        _running = False
        if done:
            _finished[action] = time.monotonic()


def is_admin_sender(db: Session, sender: dict[str, Any], tg: TelegramBotConnector) -> bool:
    """Xét đúng NGƯỜI bấm (`from.id`), không xét chat: trùng Admin Chat ID, hoặc tài khoản OWNER/ADMIN đã gắn Telegram."""
    uid = str(sender.get("id") or "").strip()
    if not uid or sender.get("is_bot"):
        return False
    return uid == str(tg.admin_chat_id or "").strip() or approval_actor(db, uid, SimpleNamespace(team_id=None), tg) is not None


def _is_staff_chat(db: Session, chat_id: Any) -> bool:
    configured = get_telegram_daily_report_config(db)["notify_staff_chat_id"]
    return bool(configured) and str(chat_id) == configured


def handle_callback(db: Session, callback: dict[str, Any], update_id: Optional[str], tg: TelegramBotConnector,
                    defer: Callable[[Callable[[Session], None]], None], *, now: Optional[datetime] = None) -> dict[str, Any]:
    """Kiểm tra quyền, trả lời nút NGAY, rồi xếp phần đọc Sheet/gửi tin chạy sau (webhook trả 200 trước)."""
    data = str(callback.get("data") or "")
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    sender = callback.get("from") or {}
    username = str(sender.get("username") or sender.get("id") or "")
    match = _DATA_RE.fullmatch(data)
    today = report._utc(now).astimezone(report.VN_TZ).date().isoformat()

    status, denial = "SUCCESS", None
    if not is_admin_sender(db, sender, tg) and not (match and match[1] == "done" and _is_staff_chat(db, chat_id)):
        status, denial = "REJECTED", "⛔ Chỉ Admin mới có quyền dùng nút này."
    elif match is None or match[2] != today:
        status, denial = "ERROR", "Nút này của ngày khác, không còn dùng được."
    elif telegram_delivery_paused(db):
        status, denial = "PAUSED", "Đang tạm dừng gửi Telegram."
    else:
        denial = _claim(match[1])
        if denial:
            status = "DUPLICATE"
    try:
        tg.answer_callback_query(callback.get("id"), denial or _STARTED[match[1]])
        db.add(TelegramActivityLog(update_id=update_id, chat_id=str(chat_id), username=username, command=data[:255],
                                   response_summary=(denial or "Đã nhận")[:250], status=status))
        db.commit()
    except Exception:
        if denial is None:
            _release(match[1], done=False)
        raise
    if denial is None:
        action = match[1]
        defer(lambda session: _run(session, action, today, chat_id, message.get("message_id"), f"tg:{username}"[:64], tg, now))
    return {"status": "rejected" if status == "REJECTED" else status.lower() if denial else "processed", "chat_id": chat_id, "text": denial}


def handle_done_command(db: Session, message: dict[str, Any], update_id: Optional[str], tg: TelegramBotConnector,
                        defer: Callable[[Callable[[Session], None]], None], *, now: Optional[datetime] = None) -> Optional[dict[str, Any]]:
    """`/done_sheet`: chỉ nhận từ đúng nhóm nhân viên đã cấu hình hoặc từ Admin; còn lại trả None."""
    chat_id = (message.get("chat") or {}).get("id")
    sender = message.get("from") or {}
    if not is_admin_sender(db, sender, tg) and not _is_staff_chat(db, chat_id):
        return None
    username = str(sender.get("username") or sender.get("id") or "")
    today = report._utc(now).astimezone(report.VN_TZ).date().isoformat()
    denial = _claim("done")
    try:
        db.add(TelegramActivityLog(update_id=update_id, chat_id=str(chat_id), username=username, command="/done_sheet",
                                   response_summary=(denial or "Đã nhận")[:250], status="DUPLICATE" if denial else "SUCCESS"))
        db.commit()
    except Exception:
        if denial is None:
            _release("done", done=False)
        raise
    if denial:
        tg.send_message(chat_id, f"⏳ {denial}")
        return {"status": "duplicate", "chat_id": chat_id, "text": denial}
    defer(lambda session: _run(session, "done", today, chat_id, None, f"tg:{username}"[:64], tg, now))
    return {"status": "processed", "chat_id": chat_id, "text": None}


def _staff_done(db: Session, actor: str, tg: TelegramBotConnector, now: Optional[datetime]) -> tuple[str, bool]:
    """(tin trả lời nhóm nhân viên, đã gửi cho khách hay chưa). Kiểm tra và gửi dùng chung một lần đọc Sheet."""
    cfg = get_telegram_daily_report_config(db)
    if not cfg["enabled"]:
        return "ℹ️ Báo cáo ngày đang tắt nên bot chưa gửi cho khách. Hãy báo Admin.", False
    with sheets_read_batch():
        checked = report.check_daily_report_sheets(db, now=now)
        updated, readable = checked["has_yesterday_row"], checked["eligible_readable"]
        progress = f"{updated}/{readable} khách có số liệu ngày {date.fromisoformat(checked['spend_date']):%d/%m}"
        if not readable:
            return "⚠️ Bot chưa đọc được Sheet của khách nào nên chưa gửi báo cáo. Hãy báo Admin.", False
        if report._below_ratio(updated, readable, cfg["min_updated_ratio_pct"]):
            return (f"⚠️ Mới có {progress}, dưới mức tối thiểu {cfg['min_updated_ratio_pct']}%. Bot CHƯA gửi báo cáo cho khách. "
                    "Hãy kiểm tra lại Sheet rồi báo lại sau ít nhất 2 phút."), False
        result = report.resend_updated_daily_report(db, actor=actor, notifier=tg, now=now)
    failed = f", {result['delivery_failed']} khách gửi lỗi" if result["delivery_failed"] else ""
    issues = f"\n⚠️ {result['sheet_issues']} khách đang lỗi Sheet, chưa nhận được báo cáo." if result["sheet_issues"] else ""
    if result["held_for_input"]:
        issues += f"\n🟡 {result['held_for_input']} khách nghi còn thiếu số liệu nên bot giữ lại. Hãy kiểm tra và nhập nốt, bot sẽ gửi sau."
    return f"✅ Đã nhận xác nhận: {progress}. Đã gửi báo cáo cho {result['sent']} khách{failed}.{issues}", True


def run_staff_reminder_job(session: Optional[Session] = None, *, notifier: Optional[TelegramBotConnector] = None,
                           now: Optional[datetime] = None) -> dict[str, Any]:
    """Nhắc nhóm nhân viên cập nhật Sheet, đúng 1 tin/ngày từ `staff_reminder_time` (giờ VN)."""
    db = session or SessionLocal()
    try:
        cfg = get_telegram_daily_report_config(db)
        if not (cfg["enabled"] and cfg["staff_reminder_enabled"] and cfg["notify_staff_chat_id"]):
            return {"status": "disabled"}
        now_vn = (now or datetime.now(timezone.utc)).astimezone(report.VN_TZ)
        late = now_vn.hour * 60 + now_vn.minute - report._hhmm_to_min(cfg["staff_reminder_time"])
        if not 0 <= late <= REMINDER_WINDOW_MIN:
            return {"status": "outside_window"}
        day = now_vn.date().isoformat()
        if telegram_delivery_paused(db):
            return {"status": "paused"}
        if report._has_marker(db, STAFF_REMINDER_ACTION, [day]):
            return {"status": "already_sent"}
        tg = notifier or report.get_configured_telegram_connector(db)
        chat_id = cfg["notify_staff_chat_id"]
        text = (f"⏰ <b>Nhắc cập nhật Sheet</b>\nHãy nhập số liệu ngày {now_vn.date() - timedelta(days=1):%d/%m} vào Sheet của khách "
                f"trước {cfg['send_time']}. Nhập xong, bấm nút bên dưới hoặc gửi /done_sheet để bot kiểm tra và gửi báo cáo cho khách.")
        markup = {"inline_keyboard": [[{"text": "✅ Đã cập nhật xong", "callback_data": f"dr:done:{day}"}]]}
        report._mark(db, STAFF_REMINDER_ACTION, "customer", day, {"chat_id": chat_id})
        db.commit()  # chốt trước khi gửi: lỗi giữa chừng không được làm nhắc lặp mỗi phút
        try:
            tg.send_message(chat_id, text, parse_mode="HTML", reply_markup=markup)
        except (TelegramAPIError, TelegramDeliveryPaused):  # gửi bù từ outbox không có nút, vẫn dùng được /done_sheet
            db.add(TelegramOutbox(chat_id=chat_id, message=text, last_error="staff reminder"))
            db.commit()
            return {"status": "queued"}
        return {"status": "sent"}
    finally:
        if session is None:
            db.close()


def _run(db: Session, action: str, day: str, chat_id: Any, message_id: Any, actor: str, tg: TelegramBotConnector,
         now: Optional[datetime]) -> None:
    done = False
    try:
        try:
            if action == "done":
                text, sent = _staff_done(db, actor, tg, now)
                markup = None
                done = True
                if sent and message_id is not None:
                    _drop_buttons(tg, chat_id, message_id)
            else:
                result = (report.check_daily_report_sheets(db, now=now) if action == "chk" else
                          report.resend_updated_daily_report(db, actor=actor, notifier=tg, now=now, force_updated_label=True))
                text = _check_text(result) if action == "chk" else _send_text(result)
                markup = report.action_keyboard(day, can_send=result["counts"]["pending_send"] > 0)
                done = True
        except (report.DailyReportBusy, TelegramAPIError) as exc:
            text, markup = f"⚠️ {html.escape(str(exc))}", None
        except Exception:  # noqa: BLE001 - Admin phải biết thao tác không thành công
            db.rollback()
            logger.exception("Nút báo cáo ngày %s thất bại", action)
            text, markup = "⚠️ Thao tác không thành công. Hãy thử lại hoặc mở /telegram trên web để kiểm tra.", None
        try:
            tg.send_message(chat_id, text, parse_mode="HTML", **({"reply_markup": markup} if markup else {}))
            if markup and message_id is not None:  # nút chỉ còn ở tin mới nhất; nội dung cảnh báo cũ giữ nguyên
                _drop_buttons(tg, chat_id, message_id)
        except TelegramAPIError:
            logger.warning("Không gửi được kết quả nút báo cáo ngày", exc_info=True)
    finally:
        _release(action, done=done)


def _drop_buttons(tg: TelegramBotConnector, chat_id: Any, message_id: Any) -> None:
    try:
        tg.edit_message_reply_markup(chat_id, message_id, {"inline_keyboard": []})
    except TelegramAPIError:
        logger.warning("Không gỡ được nút cũ của tin báo cáo ngày", exc_info=True)


def _missing_input_text(result: dict[str, Any]) -> str:
    names = [c["name"] for c in result["customers"] if c["missing_input_check"] == report.POSSIBLE_MISSING_INPUT]
    return "\n\n" + report.missing_input_section(names) if names else ""


def _check_text(result: dict[str, Any]) -> str:
    counts = result["counts"]
    return (f"🔍 <b>Kiểm tra số liệu ngày {date.fromisoformat(result['spend_date']):%d/%m}</b> "
            f"(lúc {datetime.fromisoformat(result['checked_at']):%H:%M})\n"
            f"• Có dòng số liệu: {result['has_yesterday_row']}/{result['eligible_readable']} khách\n"
            f"• Có chi tiêu: {counts['with_spend']}\n• Không chi tiêu: {counts['zero_spend']}\n• Lỗi Sheet: {counts['issues']}\n"
            f"• Đã gửi hôm nay: {counts['already_sent']}\n• Sẽ gửi: {counts['pending_send']}" + _missing_input_text(result))


_SUMMARY_NOTE = {"SENT": "Đã gửi báo cáo tổng hợp về bot Admin.", "QUEUED": "Báo cáo tổng hợp chưa gửi được, hệ thống sẽ tự thử lại."}


def _send_text(result: dict[str, Any]) -> str:
    return (f"📤 Đã gửi {result['sent']} · Bỏ qua {result['skipped']} · Lỗi {result['errors']}\n"
            + _SUMMARY_NOTE.get(result["admin_summary"], "Chưa có báo cáo tổng hợp để gửi.") + _missing_input_text(result))
