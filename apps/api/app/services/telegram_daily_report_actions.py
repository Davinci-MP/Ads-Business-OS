"""Nút thao tác báo cáo ngày trên Telegram cho Admin (D-131): `dr:chk:<ngày>` kiểm tra Sheet, `dr:snd:<ngày>` gửi khách chưa nhận."""
from __future__ import annotations

import html
import logging
import re
import threading
import time
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any, Callable, Optional

from sqlalchemy.orm import Session

from app.connectors.telegram import TelegramAPIError, TelegramBotConnector
from app.models.telegram import TelegramActivityLog
from app.services import daily_customer_report as report
from app.services.app_settings import telegram_delivery_paused
from app.services.telegram_bm_shares import approval_actor

logger = logging.getLogger(__name__)
CALLBACK_PREFIX = "dr:"
_DATA_RE = re.compile(r"dr:(chk|snd):(\d{4}-\d{2}-\d{2})")
_COOLDOWN_SEC = {"chk": 10, "snd": 60}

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
    if not is_admin_sender(db, sender, tg):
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
        tg.answer_callback_query(callback.get("id"), denial or ("Đang đọc Sheet…" if match[1] == "chk" else "Đang gửi cho khách chưa nhận…"))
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


def _run(db: Session, action: str, day: str, chat_id: Any, message_id: Any, actor: str, tg: TelegramBotConnector,
         now: Optional[datetime]) -> None:
    done = False
    try:
        try:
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
                tg.edit_message_reply_markup(chat_id, message_id, {"inline_keyboard": []})
        except TelegramAPIError:
            logger.warning("Không gửi được kết quả nút báo cáo ngày", exc_info=True)
    finally:
        _release(action, done=done)


def _check_text(result: dict[str, Any]) -> str:
    counts = result["counts"]
    return (f"🔍 <b>Kiểm tra số liệu ngày {date.fromisoformat(result['spend_date']):%d/%m}</b> "
            f"(lúc {datetime.fromisoformat(result['checked_at']):%H:%M})\n"
            f"• Có dòng số liệu: {result['has_yesterday_row']}/{result['eligible_readable']} khách\n"
            f"• Có chi tiêu: {counts['with_spend']}\n• Không chi tiêu: {counts['zero_spend']}\n• Lỗi Sheet: {counts['issues']}\n"
            f"• Đã gửi hôm nay: {counts['already_sent']}\n• Sẽ gửi: {counts['pending_send']}")


_SUMMARY_NOTE = {"SENT": "Đã gửi báo cáo tổng hợp về bot Admin.", "QUEUED": "Báo cáo tổng hợp chưa gửi được, hệ thống sẽ tự thử lại."}


def _send_text(result: dict[str, Any]) -> str:
    return (f"📤 Đã gửi {result['sent']} · Bỏ qua {result['skipped']} · Lỗi {result['errors']}\n"
            + _SUMMARY_NOTE.get(result["admin_summary"], "Chưa có báo cáo tổng hợp để gửi."))
