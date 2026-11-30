"""Dịch vụ xử lý lệnh Telegram Bot Agent cho Ads Business OS (Báo cáo & Chiến dịch Meta Ads).

Tuân thủ nghiêm ngặt:
- Phân quyền Whitelist (chỉ chat ID được cấp phép mới được thực thi).
- Safe Write Guardrails (Tạo camp luôn ở trạng thái PAUSED, kiểm soát hạn mức ngân sách).
- Phản hồi 100% bằng Tiếng Việt (HTML formatting).
- Ghi nhật ký hoạt động (TelegramActivityLog) cho mọi lệnh nhận được.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import html
import logging
import re
import shlex
from typing import Any, Optional

from sqlalchemy import desc, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.connectors.meta import MetaAPIError, MetaAdsConnector, decrypt_token_if_encrypted
from app.connectors.telegram import TelegramBotConnector, TelegramDeliveryPaused
from app.core.config import settings
from app.models.customer import Customer, utcnow
from app.models.via import SyncedAdAccount
from app.models.telegram import TelegramActivityLog, TelegramBotConfig
from app.services.app_settings import telegram_delivery_paused
from app.services.remote_commands import enqueue_set_camp

logger = logging.getLogger(__name__)

# Khách hàng đã liên kết chỉ được dùng các lệnh này.
# Các lệnh còn lại (/status, /khoatk, /set_bm, /lencamp...) chỉ dành cho nhân viên.
CUSTOMER_COMMANDS = {
    "/start", "/help", "/myid", "/ai", "/copilot", "/hoi",
    "/setcamp", "/set_camp", "/autocamp",
    "/tk", "/accounts", "/taikhoan", "/baocao", "/report",
}
PUBLIC_COMMANDS = {"/myid"}
ACCOUNT_LIST_COMMANDS = {"/tk", "/accounts", "/taikhoan"}
REPORT_COMMANDS = {"/baocao", "/report"}
ACCOUNTS_PER_PAGE = 6
_MYID_REPLY_MARKUP = {
    "inline_keyboard": [[{"text": "🆔 Lấy Chat ID & Username", "callback_data": "/myid"}]],
}

_ACCOUNT_STATUS_VI = {
    1: ("🟢", "Hoạt động"), 2: ("🔴", "Bị vô hiệu hóa"), 3: ("🟡", "Chưa thanh toán (nợ)"),
    7: ("🟡", "Đang xét duyệt"), 8: ("🟡", "Chờ thanh toán"), 9: ("🟡", "Đang gia hạn nợ"),
    100: ("🔴", "Chờ đóng"), 101: ("🔴", "Đã đóng"),
}


def get_configured_telegram_connector(db: Optional[Session] = None) -> TelegramBotConnector:
    """Khởi tạo TelegramBotConnector từ DB cấu hình (nếu có) hoặc từ env/settings."""
    if db is not None:
        try:
            cfg = db.execute(
                select(TelegramBotConfig)
                .where(TelegramBotConfig.is_active == True)
                .order_by(desc(TelegramBotConfig.id))
                .limit(1)
            ).scalar_one_or_none()
            if cfg:
                raw_tok = cfg.encrypted_bot_token or ""
                tok = decrypt_token_if_encrypted(raw_tok) or raw_tok
                allowed = [c.strip() for c in (cfg.allowed_chat_ids or "").split(",") if c.strip()]
                return TelegramBotConnector(
                    bot_token=tok or None,
                    admin_chat_id=cfg.admin_chat_id or None,
                    allowed_chat_ids=allowed,
                )
        except Exception as exc:
            logger.warning("Không thể đọc telegram_bot_configs từ DB: %s", exc)

    return TelegramBotConnector()


class TelegramBotAgent:
    """Agent tiếp nhận và điều phối các yêu cầu từ Telegram chat."""

    def __init__(
        self,
        meta_connector: Optional[MetaAdsConnector] = None,
        telegram_connector: Optional[TelegramBotConnector] = None,
    ) -> None:
        self._meta_injected = meta_connector is not None
        self.meta = meta_connector or MetaAdsConnector()
        self.telegram = telegram_connector or TelegramBotConnector()

    def _bind_meta(self, session: Session) -> None:
        """Trên server token Meta nằm trong VIA đã cấp quyền (không có trong env): dùng nguồn đó thay vì
        MetaAdsConnector() chỉ đọc env — cái sẽ rơi vào dữ liệu giả lập. Connector được truyền vào giữ nguyên."""
        if self._meta_injected:
            return
        from app.services.meta_tokens import build_job_connector

        self.meta = build_job_connector(session)

    def _meta_unavailable(self, customer: Optional[Customer] = None) -> Optional[str]:
        """Thông báo khi chỉ có dữ liệu giả lập (ngoài local) — không bao giờ trả dữ liệu giả cho người dùng."""
        from app.services.meta_tokens import mock_blocked

        if not (mock_blocked(self.meta) or (self.telegram.mode == "live" and self.meta.mode == "mock")):
            return None
        if customer is not None:
            return "ℹ️ Hệ thống chưa lấy được dữ liệu báo cáo lúc này. Vui lòng thử lại sau hoặc liên hệ nhân viên."
        return "ℹ️ Máy chủ chưa có token Meta thật. Hãy vào Dàn VIA → Cấp quyền Facebook cho ít nhất một VIA."

    def process_update(self, session: Session, update: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Tiếp nhận Telegram Update object từ webhook hoặc polling."""
        try:
            return self._process_update(session, update)
        except TelegramDeliveryPaused:
            message = update.get("message") or update["edited_message"]
            return self._record_paused_update(session, message, update.get("update_id"))

    @staticmethod
    def _record_paused_update(session: Session, message: dict[str, Any], raw_update_id: Any) -> dict[str, Any]:
        chat_id = message["chat"]["id"]
        sender = message.get("from", {})
        update_id = str(raw_update_id) if raw_update_id is not None else None
        session.add(TelegramActivityLog(update_id=update_id, chat_id=str(chat_id),
                                        username=sender.get("username") or sender.get("first_name") or str(chat_id),
                                        command=message["text"].strip()[:255], status="PAUSED"))
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            if not update_id or not session.scalar(select(TelegramActivityLog.id).where(TelegramActivityLog.update_id == update_id)):
                raise
        return {"status": "paused", "chat_id": chat_id}

    @staticmethod
    def _format_myid_reply(chat_id: Any, from_user: dict[str, Any]) -> str:
        """Tạo phản hồi /myid chỉ từ payload update Telegram, tuyệt đối không truy vấn DB."""
        cid = html.escape(str(chat_id))
        raw_username = (from_user.get("username") or "").strip().lstrip("@")
        username_line = (
            f"<code>@{html.escape(raw_username)}</code>"
            if raw_username
            else "Chưa có (bạn cần đặt Username trong Cài đặt Telegram)"
        )
        lines = [
            "🆔 <b>Thông tin Telegram của bạn</b>",
            "",
            f"• Chat ID: <code>{cid}</code>",
            f"• Username: {username_line}",
        ]
        user_id = from_user.get("id")
        if user_id is not None and str(user_id) != str(chat_id):
            lines.append(f"• User ID của bạn: <code>{html.escape(str(user_id))}</code>")
        lines.append("")
        lines.append("<i>Chạm vào mã để sao chép và gửi cho nhân viên hỗ trợ.</i>")
        return "\n".join(lines)

    def _process_update(self, session: Session, update: dict[str, Any]) -> Optional[dict[str, Any]]:
        callback = update.get("callback_query")
        if callback:
            cb_data = (callback.get("data") or "").strip()
            cb_cmd = cb_data.split()[0].lower().split("@")[0] if cb_data else ""
            cb_msg = callback.get("message") or {}
            cb_chat = cb_msg.get("chat") or {}
            cb_chat_id = cb_chat.get("id")
            cb_from = callback.get("from") or {}
            if not cb_chat_id or cb_cmd not in ("/myid", "myid"):
                return None
            update_id = str(update.get("update_id")) if update.get("update_id") is not None else None
            if update_id and session.scalar(
                select(TelegramActivityLog.id).where(TelegramActivityLog.update_id == update_id)
            ):
                return {"status": "duplicate", "chat_id": cb_chat_id}
            if telegram_delivery_paused(session):
                return self._record_paused_update(
                    session,
                    {"chat": cb_chat, "from": cb_from, "text": "/myid"},
                    update_id,
                )
            self.telegram.answer_callback_query(callback.get("id"))
            reply_text = self._format_myid_reply(cb_chat_id, cb_from)
            self.telegram.send_message(cb_chat_id, reply_text)
            cb_username = cb_from.get("username") or cb_from.get("first_name") or str(cb_chat_id)
            try:
                session.add(
                    TelegramActivityLog(
                        update_id=update_id,
                        chat_id=str(cb_chat_id),
                        username=cb_username,
                        command="/myid",
                        response_summary=reply_text[:250],
                        status="SUCCESS",
                    )
                )
                session.commit()
            except Exception:
                session.rollback()
            return {"status": "processed", "chat_id": cb_chat_id, "text": reply_text}

        message = update.get("message") or update.get("edited_message")
        if not message:
            return None

        chat = message.get("chat", {})
        chat_id = chat.get("id")
        text = (message.get("text") or "").strip()
        from_user = message.get("from", {})
        username = from_user.get("username") or from_user.get("first_name") or str(chat_id)

        if not chat_id or not text:
            return None

        update_id = str(update.get("update_id")) if update.get("update_id") is not None else None
        if update_id and session.scalar(
            select(TelegramActivityLog.id).where(TelegramActivityLog.update_id == update_id)
        ):
            return {"status": "duplicate", "chat_id": chat_id}

        if telegram_delivery_paused(session):
            return self._record_paused_update(session, message, update_id)

        # 1. Kiểm tra Whitelist Security Gate & Admin Policy trên BM/Khóa TK
        ADMIN_COMMANDS = {"/khoatkn", "/khoatk", "/set_bm", "/setbm", "/bm_pref"}
        cmd_first = text.split()[0].lower().split("@")[0]

        # Lệnh công khai (/myid): mọi người dùng đều dùng được, không truy vấn dữ liệu nội bộ.
        if cmd_first in PUBLIC_COMMANDS:
            reply_text = self._format_myid_reply(chat_id, from_user)
            self.telegram.send_message(chat_id, reply_text)
            try:
                session.add(
                    TelegramActivityLog(
                        update_id=update_id,
                        chat_id=str(chat_id),
                        username=username,
                        command=text[:255],
                        response_summary=reply_text[:250],
                        status="SUCCESS",
                    )
                )
                session.commit()
            except Exception:
                session.rollback()
            return {"status": "processed", "chat_id": chat_id, "text": reply_text}

        account_list_command = cmd_first in ACCOUNT_LIST_COMMANDS
        admin_command = cmd_first in ADMIN_COMMANDS
        natural_setcamp = re.match(
            r"^\s*set\s+ads\s+tài\s+khoản\s+(?:id\s*:?\s*)?([0-9a-zA-Z_]+)\s+theo\s+(.+)$",
            text,
            flags=re.IGNORECASE,
        )
        is_setcamp = cmd_first in {"/setcamp", "/set_camp", "/autocamp"} or natural_setcamp is not None
        from app.services.task_dispatcher import get_verified_customer

        private_sender = chat.get("type") == "private" and from_user.get("id") == chat_id
        linked_customer = (
            get_verified_customer(session, str(chat_id), from_user.get("username")) if private_sender else None
        )
        is_staff = self.telegram.is_chat_allowed(chat_id)
        if is_staff:
            # Hồ sơ khách vẫn phải qua xác thực khách nếu ID bị đưa nhầm vào danh sách nhân viên.
            customer_id = session.scalar(select(Customer.id).where(
                Customer.telegram_chat_id == str(chat_id), Customer.is_active.is_(True),
            ).limit(1))
            is_staff = customer_id is None
        is_admin = is_staff and str(chat_id) == str(self.telegram.admin_chat_id)

        if is_setcamp and linked_customer is None:
            reject_msg = "⛔ Lỗi: Telegram của bạn chưa được liên kết với khách hàng nào trên hệ thống."
            self.telegram.send_message(chat_id, reject_msg)
            session.add(
                TelegramActivityLog(
                    update_id=update_id,
                    chat_id=str(chat_id),
                    username=username,
                    command=text[:255],
                    response_summary=reject_msg,
                    status="REJECTED",
                )
            )
            session.commit()
            return {"status": "rejected", "chat_id": chat_id, "reason": "customer_not_linked", "text": reject_msg}

        if not is_setcamp and not is_staff and linked_customer is None:
            if cmd_first == "/start":
                welcome_msg = (
                    "👋 <b>Chào mừng bạn đến với Ads Business OS!</b>\n\n"
                    "Tài khoản Telegram của bạn chưa được liên kết với hồ sơ khách hàng.\n"
                    "Hãy bấm nút bên dưới hoặc gõ <code>/myid</code> để lấy <b>Chat ID</b> và <b>Username</b> gửi cho nhân viên hỗ trợ."
                )
                self.telegram.send_message(chat_id, welcome_msg, reply_markup=_MYID_REPLY_MARKUP)
                try:
                    session.add(
                        TelegramActivityLog(
                            update_id=update_id,
                            chat_id=str(chat_id),
                            username=username,
                            command=text[:255],
                            response_summary=welcome_msg[:250],
                            status="SUCCESS",
                        )
                    )
                    session.commit()
                except Exception:
                    session.rollback()
                return {"status": "processed", "chat_id": chat_id, "text": welcome_msg}

            reject_msg = "⛔ <b>Từ chối truy cập</b>\n\nVui lòng nhắn riêng cho bot để tra cứu thông tin khách hàng."
            if private_sender:
                reject_msg = (
                    f"⛔ <b>Từ chối truy cập</b>\n\n"
                    f"Chưa xác minh được hồ sơ khách hàng cho Chat ID <code>{chat_id}</code>.\n"
                    "Vui lòng gửi Chat ID và @username hiện tại cho nhân viên để kiểm tra liên kết."
                )
            if account_list_command:
                return self._send_account_page(session, update_id, chat_id, username, text, reject_msg, rejected=True)
            self.telegram.send_message(chat_id, reject_msg)
            try:
                log = TelegramActivityLog(
                    update_id=update_id,
                    chat_id=str(chat_id),
                    username=username,
                    command=text[:255],
                    response_summary=reject_msg[:250],
                    status="REJECTED",
                )
                session.add(log)
                session.commit()
            except Exception:
                session.rollback()
            return {"status": "rejected", "chat_id": chat_id, "reason": "unauthorized"}

        if admin_command and not is_admin:
            reject_msg = (
                f"⛔ <b>Từ chối thực thi lệnh quản trị</b>\n\n"
                f"Lệnh <code>{cmd_first}</code> chỉ dành riêng cho Quản trị viên (Admin).\n"
                f"Chat ID <code>{chat_id}</code> không có quyền cấu hình BM hoặc khóa tài khoản."
            )
            self.telegram.send_message(chat_id, reject_msg)
            try:
                log = TelegramActivityLog(
                    update_id=update_id,
                    chat_id=str(chat_id),
                    username=username,
                    command=text[:255],
                    response_summary=reject_msg[:250],
                    status="REJECTED",
                )
                session.add(log)
                session.commit()
            except Exception:
                session.rollback()
            return {"status": "rejected", "chat_id": chat_id, "reason": "admin_only"}

        # Khách hàng bị giới hạn bộ lệnh và chỉ thấy dữ liệu của mình.
        customer_scope = linked_customer
        if customer_scope is not None and text.startswith("/") and cmd_first not in CUSTOMER_COMMANDS:
            reject_msg = "⛔ Lệnh này chỉ dành cho nhân viên. Gõ /help để xem các lệnh bạn dùng được."
            self.telegram.send_message(chat_id, reject_msg)
            try:
                session.add(
                    TelegramActivityLog(
                        update_id=update_id,
                        chat_id=str(chat_id),
                        username=username,
                        command=text[:255],
                        response_summary=reject_msg,
                        status="REJECTED",
                    )
                )
                session.commit()
            except Exception:
                session.rollback()
            return {"status": "rejected", "chat_id": chat_id, "reason": "staff_only"}

        # 2. Điều phối lệnh Bot hoặc Tự động phân loại tác vụ khách hàng
        sender_name = from_user.get("first_name") or username
        verified_username = from_user.get("username") if linked_customer is not None else None

        # Kiểm tra mẫu lệnh tự nhiên: "set ads tài khoản ID: <act_id> theo <draft>"
        nat_match = natural_setcamp
        if nat_match:
            act_arg = nat_match.group(1).strip()
            draft_arg = nat_match.group(2).strip()
            reply_text = self._handle_remote_setcamp(
                session=session,
                act_id_input=act_arg,
                draft_input=draft_arg,
                chat_id=str(chat_id),
                username=verified_username,
            )
        elif text.startswith("/"):
            reply_text = self.dispatch_command(
                session,
                text,
                actor=f"tg_{username}",
                chat_id=str(chat_id),
                username=verified_username,
                customer=customer_scope,
            )
        else:
            from app.services.task_dispatcher import classify_client_message, dispatch_client_message
            task_type, _, _ = classify_client_message(text)
            if task_type in (
                "ADD_MAIL_TO_BM",
                "ADD_AD_ACCOUNT",
                "SETTLE_DEBT",
                "TOPUP_BUDGET",
            ):
                res = dispatch_client_message(
                    session=session,
                    chat_id=str(chat_id),
                    username=verified_username,
                    sender_name=sender_name,
                    message_text=text,
                    telegram_connector=self.telegram,
                )
                reply_text = res["reply_text"]
            else:
                # AI dùng cùng định danh Telegram đã xác thực như các lệnh của khách.
                from app.services.ai.orchestrator import AIOrchestrator
                ai_res = AIOrchestrator().process_chat(
                    db=session,
                    message=text,
                    role="customer",
                    telegram_chat_id=str(chat_id),
                    telegram_username=verified_username,
                )
                reply_text = ai_res.get("reply") or ""
                if not reply_text:
                    res = dispatch_client_message(
                        session=session,
                        chat_id=str(chat_id),
                        username=verified_username,
                        sender_name=sender_name,
                        message_text=text,
                        telegram_connector=self.telegram,
                    )
                    reply_text = res["reply_text"]
        if reply_text:
            if account_list_command:
                return self._send_account_page(session, update_id, chat_id, username, text, reply_text)
            if cmd_first in REPORT_COMMANDS:
                # Các dòng do formatter sinh đều cân bằng thẻ HTML.
                chunk = ""
                for line in reply_text.splitlines(keepends=True):
                    if chunk and len(chunk) + len(line) > 3800:
                        self.telegram.send_message(chat_id, chunk.rstrip())
                        chunk = ""
                    chunk += line
                if chunk.strip():
                    self.telegram.send_message(chat_id, chunk.rstrip())
            else:
                self.telegram.send_message(
                    chat_id,
                    reply_text,
                    reply_markup=_MYID_REPLY_MARKUP if cmd_first == "/start" else None,
                )
            # Ghi Activity Log
            try:
                log = TelegramActivityLog(
                    update_id=update_id,
                    chat_id=str(chat_id),
                    username=username,
                    command=text[:255],
                    response_summary=reply_text[:250],
                    status="SUCCESS",
                )
                session.add(log)
                session.commit()
            except Exception:
                session.rollback()
            return {"status": "processed", "chat_id": chat_id, "text": reply_text}

        return {"status": "ignored", "chat_id": chat_id}

    def _send_account_page(self, session: Session, update_id: str | None, chat_id: int, username: str,
                           command: str, reply: str, *, rejected: bool = False) -> dict[str, Any]:
        if len(reply) > 3800:
            reply = "Danh sách vượt giới hạn tin nhắn Telegram. Bạn có thể xem đầy đủ tại mục Tài khoản quảng cáo trên AdsOS."
        log = TelegramActivityLog(update_id=update_id, chat_id=str(chat_id), username=username,
                                  command=command[:255], status="PROCESSING")
        session.add(log)
        try:
            # Giữ chỗ trước khi gửi để lần giao trùng không gửi lại, kể cả khi Telegram trả lỗi giữa chừng.
            session.commit()
        except IntegrityError:
            session.rollback()
            if update_id and session.scalar(select(TelegramActivityLog.id).where(TelegramActivityLog.update_id == update_id)):
                return {"status": "duplicate", "chat_id": chat_id}
            raise

        try:
            self.telegram.send_message(chat_id, reply)
        except TelegramDeliveryPaused:
            log.status = "PAUSED"
            result: dict[str, Any] = {"status": "paused", "chat_id": chat_id}
        except Exception as exc:
            logger.warning("Không gửi được trang TKQC qua Telegram (%s)", type(exc).__name__)
            log.status = "ERROR"
            log.response_summary = "Telegram chưa xác nhận đã nhận phản hồi."
            result = {"status": "delivery_failed", "chat_id": chat_id}
        else:
            log.status = "REJECTED" if rejected else "SUCCESS"
            log.response_summary = reply[:250]
            result = {"status": "rejected", "reason": "unauthorized", "chat_id": chat_id} if rejected else {
                "status": "processed", "chat_id": chat_id, "text": reply,
            }
        session.commit()
        return result

    def dispatch_command(
        self,
        session: Session,
        command_line: str,
        actor: str = "telegram_bot",
        chat_id: Optional[str] = None,
        username: Optional[str] = None,
        customer: Optional[Customer] = None,
    ) -> str:
        """Phân tích cú pháp và thực thi lệnh bằng Tiếng Việt.

        ``customer`` khác None = người gửi là khách hàng: chỉ thấy dữ liệu của chính họ và nhận lỗi chung chung.
        """
        cmd_line = command_line.strip()
        if not cmd_line:
            return ""
        parts = cmd_line.split()
        cmd = parts[0].lower().split("@", 1)[0]
        args = parts[1:]

        try:
            if cmd in ("/start", "/help", "tro-giup", "help"):
                return self._cmd_help_customer(customer) if customer is not None else self._cmd_help()
            elif cmd == "/myid":
                return self._format_myid_reply(chat_id or "0", {"id": chat_id, "username": username})
            elif cmd in ("/setcamp", "/set_camp", "/autocamp"):
                if len(args) >= 2:
                    return self._handle_remote_setcamp(
                        session=session,
                        act_id_input=args[0],
                        draft_input=" ".join(args[1:]),
                        chat_id=chat_id or "0",
                        username=username,
                    )
                return "⚠️ Cú pháp: <code>/setcamp &lt;act_id&gt; &lt;tên_chiến_dịch&gt;</code>"
            elif cmd in ACCOUNT_LIST_COMMANDS:
                if args and (len(args) != 1 or not re.fullmatch(r"[1-9][0-9]{0,5}", args[0])):
                    return "Cú pháp: <code>/tk</code> hoặc <code>/tk 2</code> để xem trang 2."
                return self._cmd_accounts(session, customer, int(args[0]) if args else 1)
            elif cmd in ("/baocao", "/report"):
                return self._cmd_report(args, session, customer)
            elif cmd in ("/lencamp", "/createcamp"):
                return "⚠️ Backend không tạo chiến dịch trực tiếp. Hãy dùng <code>/setcamp &lt;act_id&gt; &lt;tên_chiến_dịch&gt;</code>."
            elif cmd in ("/batcamp", "/startcamp", "/activate"):
                return "⛔ Không hỗ trợ bật chiến dịch từ backend. Mọi chiến dịch mới luôn ở trạng thái PAUSED."
            elif cmd in ("/tatcamp", "/pausecamp", "/deactivate"):
                return "⚠️ Lệnh thay đổi Meta phải được xếp hàng cho Chrome Extension; backend không gọi Meta trực tiếp."
            elif cmd in ("/khoatkn", "/khoatk"):
                if len(args) != 1:
                    return "Cú pháp: /khoatk &lt;mã_tài_khoản&gt; (hoặc /khoatkn &lt;mã_tài_khoản&gt;)"
                from app.services.meta_risk import lock_account
                self._bind_meta(session)
                result = lock_account(session, self.meta, args[0], actor)
                return result["message"]
            elif cmd in ("/set_bm", "/setbm", "/bm_pref"):
                return self._cmd_set_bm(session, args, actor=actor)
            elif cmd in ("/ai", "/copilot", "/hoi"):
                prompt = " ".join(args).strip()
                if not prompt:
                    return "⚠️ Cú pháp: <code>/ai &lt;câu hỏi của bạn&gt;</code> (vd: <code>/ai số dư của tôi</code>)"
                from app.services.ai.orchestrator import AIOrchestrator
                res = AIOrchestrator().process_chat(
                    db=session,
                    message=prompt,
                    role="customer",
                    telegram_chat_id=chat_id,
                    telegram_username=username,
                )
                return res.get("reply") or "Không có phản hồi từ AI."
            elif cmd in ("/status", "/trangthai"):
                self._bind_meta(session)
                return self._cmd_status()
            else:
                return (
                    f"❓ Lệnh không hợp lệ: <code>{cmd}</code>\n"
                    f"Gõ <code>/help</code> để xem danh sách các câu lệnh được hỗ trợ."
                )
        except Exception as exc:
            logger.error("Lỗi thực thi lệnh Telegram [%s]: %s", cmd_line, exc, exc_info=True)
            if customer is not None:  # không để lộ chi tiết lỗi nội bộ cho khách
                return "❌ Hệ thống đang bận, vui lòng thử lại sau ít phút hoặc liên hệ nhân viên."
            return f"❌ <b>Thực thi thất bại:</b>\n<i>{html.escape(str(exc))}</i>"

    def _cmd_help(self) -> str:
        max_budget = settings.meta_max_daily_budget
        return (
            "🤖 <b>ADS BUSINESS OS — TRỢ LÝ ĐIỀU KHIỂN & BÁO CÁO</b>\n\n"
            "Danh sách lệnh được hỗ trợ:\n"
            "• <code>/tk</code> hoặc <code>/accounts</code>: Xem danh sách tài khoản quảng cáo và tình trạng cước.\n"
            "• <code>/baocao [account_id] [preset]</code>: Báo cáo hiệu suất (preset: <i>today, yesterday, last_7d, this_month</i>).\n"
            "• <code>/ai &lt;câu hỏi&gt;</code>: Trợ lý AI Copilot (tra cứu số dư ví, chiến dịch, hướng dẫn nạp tiền).\n"
            "• <code>set ads tài khoản ID: &lt;act_id&gt; theo &lt;tên_chiến_dịch&gt;</code> hoặc <code>/setcamp &lt;act_id&gt; &lt;tên_chiến_dịch&gt;</code>:\n"
            "  Xác thực quyền sở hữu rồi xếp lệnh cho Chrome Extension; chiến dịch mới luôn là <b>PAUSED</b>.\n"
            "• <code>/status</code>: Kiểm tra trạng thái hệ thống.\n\n"
            "• <code>/set_bm &lt;client_id&gt; &lt;BM_01|BM_02|BM_03&gt; [EMPLOYEE|ADMIN] [FULL|PARTIAL]</code>: Cấu hình phân quyền và định tuyến BM tự động.\n"
            "• <code>/khoatk &lt;account_id&gt;</code> (hoặc <code>/khoatkn</code>): Khóa an toàn và dừng khẩn cấp mọi chiến dịch của tài khoản.\n"
            f"🛡️ <i>Rào chắn an toàn: Backend không ghi Meta; hạn mức tối đa {max_budget:,.0f} đ/ngày; trạng thái khởi tạo luôn là PAUSED.</i>"
        )

    def _cmd_help_customer(self, customer: Customer) -> str:
        return (
            f"🤖 <b>Xin chào {html.escape(customer.name or 'quý khách')}!</b>\n\n"
            "Bạn có thể dùng:\n"
            "• <code>/tk</code>: Xem các tài khoản quảng cáo của bạn và tình trạng cước.\n"
            "• <code>/baocao [account_id] [today|yesterday|last_7d|this_month]</code>: Báo cáo hiệu suất.\n"
            "• <code>/ai &lt;câu hỏi&gt;</code>: Hỏi trợ lý (số dư, chiến dịch, hướng dẫn nạp tiền).\n"
            "• <code>/setcamp &lt;act_id&gt; &lt;tên_chiến_dịch&gt;</code>: Yêu cầu tạo chiến dịch (luôn ở trạng thái tạm dừng).\n\n"
            "Hoặc nhắn trực tiếp yêu cầu của bạn (nạp tiền, thêm mail vào BM, xử lý nợ...) — nhân viên sẽ hỗ trợ."
        )

    def _cmd_status(self) -> str:
        mode_meta = self.meta.mode
        mode_tg = self.telegram.mode
        telemetry = getattr(self.meta, "telemetry", None)
        util = telemetry.max_util_pct if telemetry else 0.0

        return (
            "⚙️ <b>TRẠNG THÁI HỆ THỐNG ADS BUSINESS OS</b>\n\n"
            f"• Meta Ads Connector: <b>{mode_meta.upper()}</b> (v{self.meta.api_version})\n"
            f"• Rate-limit Usage: <b>{util:.1f}%</b> {'(⚠️ Đang làm chậm chủ động)' if util >= 80 else '(Bình thường)'}\n"
            f"• Telegram Agent: <b>{mode_tg.upper()}</b> ({len(self.telegram.allowed_chat_ids)} chats được phép)\n"
            f"• Hạn mức ngân sách ngày tối đa: <b>{settings.meta_max_daily_budget:,.0f} đ</b>"
        )

    @staticmethod
    def _decimal_money(value: Decimal | float | str | None) -> Decimal | None:
        if value is None:
            return None
        try:
            amount = Decimal(str(value))
        except InvalidOperation:
            return None
        return amount if amount.is_finite() else None

    @staticmethod
    def _fmt_money(value: Decimal | float | str | None, currency: str | None) -> str:
        """Tiền theo đúng đơn vị của từng tài khoản (VND/JPY... không lẻ; còn lại 2 số lẻ). Không cộng chéo tiền tệ."""
        from app.services.via_manager import META_OFFSET_ONE_CURRENCIES

        cur = (currency or "").upper()
        amount = TelegramBotAgent._decimal_money(value)
        if amount is None or not cur:
            return "—"
        digits = 0 if cur in META_OFFSET_ONE_CURRENCIES else 2
        rounded = amount.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
        return f"{rounded:,.{digits}f} {html.escape(cur)}"

    def _account_rows(self, session: Session, customer: Customer | None) -> list[dict[str, Any]]:
        """Đọc ảnh đồng bộ, thêm phân công từ hệ cũ khi trả lời khách hàng."""
        from app.models.ad_account import AdAccount, AdAccountAssignment

        rows: dict[str, dict[str, Any]] = {}
        query = select(SyncedAdAccount).order_by(SyncedAdAccount.name, SyncedAdAccount.act_id)
        if customer is not None:
            query = query.where(SyncedAdAccount.customer_id == customer.id)
        for acc in session.scalars(query):
            act = str(acc.act_id).removeprefix("act_")
            if not act.isdecimal():
                continue
            rows[act] = {
                "act_id": act, "name": acc.name, "currency": acc.currency, "status": acc.account_status,
                "spent": acc.amount_spent or acc.total_spend, "debt": acc.balance,
                "as_of": acc.last_scanned_at or acc.updated_at,
            }
        if customer is None:
            return list(rows.values())
        for asg in session.scalars(
            select(AdAccountAssignment).where(
                AdAccountAssignment.customer_id == customer.id, AdAccountAssignment.valid_to.is_(None)
            ).order_by(AdAccountAssignment.id)
        ).all():
            legacy = session.get(AdAccount, asg.ad_account_id)
            act = str(getattr(legacy, "meta_ad_account_id", "") or "").replace("act_", "")
            if legacy is not None and act.isdecimal() and act not in rows:
                rows[act] = {"act_id": act, "name": legacy.name, "currency": None, "status": None,
                             "spent": None, "debt": None, "as_of": None}
        return list(rows.values())

    def _customer_accounts_text(self, session: Session, customer: Customer, page: int) -> str:
        rows = self._account_rows(session, customer)
        if not rows:
            return "ℹ️ Chưa có tài khoản quảng cáo nào được gán cho bạn. Vui lòng liên hệ nhân viên."
        return self._format_saved_accounts(rows, "TÀI KHOẢN QUẢNG CÁO CỦA BẠN", page)

    @staticmethod
    def _account_page(rows: list[dict[str, Any]], page: int) -> tuple[list[dict[str, Any]], str]:
        total_pages = (len(rows) + ACCOUNTS_PER_PAGE - 1) // ACCOUNTS_PER_PAGE
        if page > total_pages:
            return [], f"Không có trang {page}. Danh sách có {total_pages} trang. Gõ /tk để về trang đầu."
        if total_pages == 1:
            return rows, ""
        footer = f"Trang {page}/{total_pages} · {len(rows)} TKQC."
        if page < total_pages:
            footer += f" Gõ <code>/tk {page + 1}</code> để xem tiếp."
        if page > 1:
            footer += f" Gõ <code>/tk {page - 1}</code> để quay lại."
        start = (page - 1) * ACCOUNTS_PER_PAGE
        return rows[start:start + ACCOUNTS_PER_PAGE], footer

    @staticmethod
    def _account_name(value: Any) -> str:
        name = " ".join(str(value).split())
        if len(name) > 64:
            name = name[:63] + "…"
        return html.escape(name, quote=False)

    def _format_saved_accounts(self, rows: list[dict[str, Any]], title: str, page: int) -> str:
        rows, footer = self._account_page(rows, page)
        if not rows:
            return footer
        lines = [f"📊 <b>{title}</b>\n", "Nguồn: dữ liệu đồng bộ đã lưu.\n"]
        newest = None
        for row in rows:
            emoji, label = _ACCOUNT_STATUS_VI.get(row["status"], ("⚪", "Chưa rõ"))
            lines.append(
                f"{emoji} <b>{self._account_name(row['name'])}</b> (<code>act_{html.escape(row['act_id'])}</code>)\n"
                f"   • Trạng thái: {label}\n"
                f"   • Đã chi tiêu: {self._fmt_money(row['spent'], row['currency'])} | "
                f"Dư nợ cước: {self._fmt_money(row['debt'], row['currency'])}\n"
            )
            if row["as_of"] is not None and (newest is None or row["as_of"] > newest):
                newest = row["as_of"]
        if newest is not None:
            from zoneinfo import ZoneInfo

            stamp = newest.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%H:%M %d/%m/%Y")
            lines.append(f"🕒 <i>Lần cập nhật mới nhất: {stamp}</i>")
        return "\n".join(line for line in [*lines, footer] if line)

    def _cmd_accounts(self, session: Session | None = None, customer: Customer | None = None, page: int = 1) -> str:
        if customer is not None and session is not None:
            return self._customer_accounts_text(session, customer, page)
        if session is not None:
            self._bind_meta(session)
            if self.meta.mode != "mock" or settings.app_env != "local" or self.telegram.mode == "live":
                saved = self._account_rows(session, None)
                if saved:
                    return self._format_saved_accounts(saved, "DANH SÁCH TÀI KHOẢN QUẢNG CÁO", page)
        unavailable = self._meta_unavailable()
        if unavailable:
            return unavailable
        try:
            accounts = self.meta.get_ad_accounts()
        except MetaAPIError as exc:
            self._log_meta_read_error("danh sách TKQC", None, exc)
            return "⚠️ Chưa đọc được danh sách TKQC từ Meta. Kiểm tra VIA và quyền đọc trong AdsOS."
        if not accounts:
            return "ℹ️ Không tìm thấy tài khoản quảng cáo nào được liên kết."

        accounts, footer = self._account_page(sorted(accounts, key=lambda row: row["meta_ad_account_id"]), page)
        if not accounts:
            return footer
        lines = ["📊 <b>DANH SÁCH TÀI KHOẢN QUẢNG CÁO</b>\n"]
        for acc in accounts:
            act_id = acc["meta_ad_account_id"]
            name = acc.get("name") or act_id
            curr = acc.get("currency", "USD")

            try:
                health = self.meta.get_ad_account_billing_health(act_id)
            except MetaAPIError as exc:
                self._log_meta_read_error("thông tin TKQC", act_id, exc)
                lines.append(f"• <b>{self._account_name(name)}</b> (<code>{html.escape(act_id)}</code>): Chưa đọc được trạng thái và số liệu.")
                continue
            status_label = health.get("account_status_label", "Hoạt động")
            status_emoji = "🟢" if health.get("account_status") == 1 else "🔴"
            spent = self._fmt_money(health.get("amount_spent"), curr)
            balance = self._fmt_money(health.get("balance"), curr)

            lines.append(
                f"{status_emoji} <b>{self._account_name(name)}</b> (<code>{html.escape(act_id)}</code>)\n"
                f"   • Trạng thái: {status_label}\n"
                f"   • Đã chi tiêu: {spent} | Nợ cước: {balance}\n"
            )

        return "\n".join(line for line in [*lines, footer] if line)

    @staticmethod
    def _log_meta_read_error(action: str, act_id: str | None, exc: MetaAPIError) -> None:
        logger.warning("Telegram không đọc được %s từ Meta: account=%s HTTP=%s code=%s",
                       action, act_id, exc.status_code, exc.error_code)

    def _cmd_report(self, args: list[str], session: Session | None = None, customer: Customer | None = None) -> str:
        preset_names = {"today": "Hôm nay", "yesterday": "Hôm qua", "last_7d": "7 ngày qua", "this_month": "Tháng này"}
        account_id = None
        preset = " ".join(args).lower() or "today"
        if preset == "to day":
            preset = "today"
        if preset not in preset_names:
            account_id = "act_" + args[0].lower().removeprefix("act_")
            preset = " ".join(args[1:]).lower() or "today"
            if preset == "to day":
                preset = "today"
            if preset not in preset_names or not re.fullmatch(r"act_(?:[0-9]+|mock_[0-9]+)", account_id):
                return "⚠️ Cú pháp: <code>/baocao [mã TKQC] [today|yesterday|last_7d|this_month]</code>."

        allowed: set[str] = set()
        if customer is not None:
            if session is not None:
                allowed = {f"act_{row['act_id']}" for row in self._account_rows(session, customer)}
            if account_id and account_id not in allowed:
                return "⛔ Tài khoản này không thuộc quyền của bạn."
            if not allowed:
                return "ℹ️ Chưa có tài khoản quảng cáo nào được gán cho bạn để lập báo cáo."
        if session is not None:
            self._bind_meta(session)
        unavailable = self._meta_unavailable(customer)
        if unavailable:
            return unavailable
        if not allowed and not account_id and session is not None and self.meta.mode != "mock":
            allowed = {f"act_{row['act_id']}" for row in self._account_rows(session, None)}
        if not allowed and not account_id:
            try:
                allowed = {row["meta_ad_account_id"] for row in self.meta.get_ad_accounts()}
            except MetaAPIError as exc:
                self._log_meta_read_error("danh sách TKQC báo cáo", None, exc)
                return "⚠️ Chưa đọc được danh sách TKQC từ Meta. Bạn có thể thử báo cáo theo mã TKQC."
        target_accounts = [account_id] if account_id else sorted(allowed)
        if not target_accounts:
            return "ℹ️ Không có tài khoản nào để lập báo cáo."

        blocks = [f"📈 <b>BÁO CÁO HIỆU SUẤT ({preset_names[preset].upper()})</b>\n"]
        spend_by_currency: dict[str, Decimal] = {}
        total_clicks = total_impressions = total_conv = total_msgs = 0
        accounts_with_rows = unavailable_accounts = 0

        from app.services.meta_account_policy import validate_account_policy

        for act_id in target_accounts:
            safe_id = html.escape(act_id)
            try:
                health = validate_account_policy(session, self.meta, act_id) if session is not None else {}
                insights = self.meta.get_performance_insights(act_id, date_preset=preset)
            except MetaAPIError as exc:
                self._log_meta_read_error("báo cáo TKQC", act_id, exc)
                blocks.append(f"• <code>{safe_id}</code>: Chưa đọc được dữ liệu Meta. Kiểm tra VIA và quyền đọc.")
                unavailable_accounts += 1
                continue
            except ValueError:
                blocks.append(f"• <code>{safe_id}</code>: Chưa đủ điều kiện lấy báo cáo. Kiểm tra trạng thái TKQC trong AdsOS.")
                unavailable_accounts += 1
                continue
            if not insights:
                blocks.append(f"• <code>{safe_id}</code>: Chưa có dữ liệu phát sinh trong kỳ.")
                continue

            accounts_with_rows += 1
            for row in insights:
                currency = str(row.get("account_currency") or health.get("currency") or "").strip().upper()
                spend = self._decimal_money(row.get("spend"))
                imp = row.get("impressions", 0)
                clicks = row.get("clicks", 0)
                ctr = row.get("ctr", 0.0)
                conv = row.get("conversions", 0)
                msg = row.get("messages", 0)
                if currency and spend is not None:
                    spend_by_currency[currency] = spend_by_currency.get(currency, Decimal(0)) + spend
                total_clicks += clicks
                total_impressions += imp
                total_conv += conv
                total_msgs += msg

                cname = html.escape(" ".join(str(row.get("campaign_name") or row.get("campaign_id") or "Chiến dịch").split()))
                blocks.append(
                    f"🎯 <b>{cname}</b> (<code>{safe_id}</code>)\n"
                    f"   • Chi phí: <b>{self._fmt_money(spend, currency)}</b>\n"
                    f"   • Lượt hiển thị: {imp:,} | Click: {clicks:,} (CTR: {ctr:.2f}%)\n"
                    f"   • CPC: {self._fmt_money(row.get('cpc'), currency)} | CPM: {self._fmt_money(row.get('cpm'), currency)}\n"
                    f"   • Chuyển đổi / Tin nhắn: <b>{conv}</b> / <b>{msg}</b>\n"
                )

        if accounts_with_rows:
            totals = " · ".join(self._fmt_money(value, cur) for cur, value in sorted(spend_by_currency.items()))
            blocks.append(
                "━━━━━━━━━━━━━━━━━━━\n"
                "💰 <b>TỔNG PHẦN DỮ LIỆU ĐÃ ĐỌC</b>\n"
                f"• Chi tiêu: <b>{totals or '—'}</b>\n"
                f"• Lượt click: <b>{total_clicks:,}</b> | Hiển thị: <b>{total_impressions:,}</b>\n"
                f"• Chuyển đổi: <b>{total_conv:,}</b> | Tin nhắn: <b>{total_msgs:,}</b>"
            )
        if unavailable_accounts:
            blocks.append(f"⚠️ {unavailable_accounts}/{len(target_accounts)} TKQC chưa đọc được báo cáo.")
        return "\n".join(blocks)

    def _handle_remote_setcamp(
        self,
        session: Session,
        act_id_input: str,
        draft_input: str,
        chat_id: str,
        username: Optional[str] = None,
    ) -> str:
        """Xác thực danh tính Telegram rồi xếp lệnh vào hàng đợi."""
        try:
            command = enqueue_set_camp(
                session,
                chat_id=str(chat_id),
                username=username,
                act_id=act_id_input,
                campaign_name=draft_input,
            )
        except PermissionError as exc:
            if str(exc) == "TELEGRAM_NOT_LINKED":
                return "⛔ Lỗi: Telegram của bạn chưa được liên kết với khách hàng nào trên hệ thống."
            clean_act = act_id_input.strip()
            return f"⛔ Lỗi: Bạn không có quyền điều khiển tài khoản {clean_act}."
        except ValueError as exc:
            return f"⚠️ Lỗi: {exc}"

        return (
            f"✅ Đã tiếp nhận lệnh Set Camp cho tài khoản {command.act_id}. "
            "Đang đưa vào hàng đợi để Extension xử lý..."
        )

    def _cmd_set_bm(self, session: Session, args: list[str], actor: str = "admin") -> str:
        """Cấu hình và ghi nhớ phân quyền BM cho khách hàng (/set_bm <client_id> <bm_id> [role] [access_type])."""
        if len(args) < 2:
            return (
                "⚠️ <b>Cú pháp lệnh chưa đầy đủ:</b>\n"
                "<code>/set_bm &lt;client_id&gt; &lt;BM_01|BM_02|BM_03&gt; [EMPLOYEE|ADMIN] [FULL|PARTIAL]</code>\n\n"
                "<i>Ví dụ:</i> <code>/set_bm 1 BM_01 EMPLOYEE FULL</code>"
            )
        try:
            client_id = int(args[0])
        except ValueError:
            return "❌ ID khách hàng phải là một số nguyên (ví dụ: 1, 2, 3)."

        preferred_bm_id = args[1].upper()
        bm_role = args[2].upper() if len(args) > 2 else "EMPLOYEE"
        access_type = args[3].upper() if len(args) > 3 else "FULL"

        from app.services.auto_fulfillment import (
            ACCESS_TYPE_LABELS,
            AVAILABLE_BMS,
            BM_ROLE_LABELS,
            apply_admin_bm_selection,
        )

        if preferred_bm_id not in AVAILABLE_BMS:
            valid_bms = ", ".join(AVAILABLE_BMS.keys())
            return f"❌ Mã BM <code>{preferred_bm_id}</code> không hợp lệ. Các BM khả dụng: {valid_bms}"

        try:
            res = apply_admin_bm_selection(
                session=session,
                client_id=client_id,
                preferred_bm_id=preferred_bm_id,
                bm_role=bm_role,
                ad_account_access_type=access_type,
                actor=actor,
            )
            bm_name = AVAILABLE_BMS.get(preferred_bm_id, {}).get("full_name", preferred_bm_id)
            return (
                "✅ <b>ĐÃ THIẾT LẬP & GHI NHỚ CẤU HÌNH PHÂN QUYỀN BM!</b>\n\n"
                f"• Khách hàng: <b>{res['client_name']}</b> (ID: <code>{client_id}</code>)\n"
                f"• BM tiếp nhận: <b>{bm_name}</b>\n"
                f"• Vai trò BM: <b>{BM_ROLE_LABELS.get(res['bm_role'], res['bm_role'])}</b>\n"
                f"• Quyền TKQC: <b>{ACCESS_TYPE_LABELS.get(res['ad_account_access_type'], res['ad_account_access_type'])}</b>\n"
                f"• Số tác vụ liên quan đã cập nhật: <b>{res['updated_tasks_count']}</b>\n\n"
                "⚡ <i>Hệ thống sẽ tự động ghi nhớ và áp dụng cấu hình này cho mọi yêu cầu sau của khách hàng!</i>"
            )
        except Exception as exc:
            return f"❌ Không thể lưu cấu hình BM: {str(exc)}"
