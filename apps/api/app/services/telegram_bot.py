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
import json
import logging
import re
import shlex
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import desc, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.connectors.meta import MetaAPIError, MetaAdsConnector, decrypt_token_if_encrypted
from app.connectors.telegram import TelegramBotConnector, TelegramDeliveryPaused
from app.core.config import settings
from app.models.customer import Customer, utcnow
from app.models.via import SyncedAdAccount
from app.models.telegram import TelegramActivityLog, TelegramBotConfig, TelegramMessage
from app.services.app_settings import telegram_delivery_paused
from app.services.customer_campaign_spend import customer_account_filter, uses_campaign_spend, scoped_month_spend, member_ids, customer_campaign_spend
from app.services.remote_commands import enqueue_set_camp
from app.services.telegram_binding import ADMIN_CALLBACK_PREFIXES, handle_admin_callback
from app.services.telegram_groups import (
    GROUP_CALLBACK_PREFIXES,
    delete_menu_card,
    send_group_menu,
    handle_group_callback,
    handle_group_event,
    is_admin_or_staff,
    sync_group_command,
)
from app.services.telegram_menu import (
    ADMIN_TOOLS_ROW,
    GROUP_MENU_MARKUP,
    LIMITED_STAFF_MARKUP,
    MENU_CALLBACK_PREFIX,
    menu_button_denial,
)
from app.services.telegram_sync import (
    SYNC_BUTTON_ROW,
    SYNC_CALLBACK,
    SYNC_MARKUP,
    format_unsynced,
    remind_next,
    request_sync,
    welcome_new_member,
)

logger = logging.getLogger(__name__)

# Khách hàng đã liên kết chỉ được dùng các lệnh này.
# Các lệnh còn lại (/status, /khoatk, /set_bm, /lencamp...) chỉ dành cho nhân viên.
CUSTOMER_COMMANDS = {
    "/start", "/help", "/myid", "/balance", "/accounts",
    "/nap", "/stopads", "/ext", "/tk", "/taikhoan", "/baocao", "/report",
}
PUBLIC_COMMANDS = {"/myid"}
ACCOUNT_LIST_COMMANDS = {"/tk", "/accounts", "/taikhoan"}
REPORT_COMMANDS = {"/baocao", "/report"}
TREASURY_COMMANDS = {"/quy", "/treasury", "/binance", "/pingpong", "/tron"}
ACCOUNTS_PER_PAGE = 6
LIVE_CUSTOMERS_PER_PAGE = 8
LIVE_ACCOUNTS_PER_PAGE = 20
_NO_SCOPE_MSG = "⛔ Bạn chưa được phân công phụ trách khách hàng nào, vui lòng liên hệ Admin."
_MYID_REPLY_MARKUP = {
    "inline_keyboard": [[{"text": "🆔 Lấy Chat ID & Username", "callback_data": "/myid"}]],
}
_CUSTOMER_MENU_MARKUP = {
    "inline_keyboard": [
        [
            {"text": "🆔 Lấy Chat ID & Username", "callback_data": "/myid"},
            {"text": "💰 Kiểm tra ngân sách", "callback_data": "/balance"},
        ],
        [
            {"text": "📊 Tài khoản còn live", "callback_data": "/accounts"},
            {"text": "💳 Nạp tiền ngay", "callback_data": "/nap"},
        ],
        [
            {"text": "🧩 Tải Extension & Lấy Key", "callback_data": "/ext"},
            {"text": "📘 Hướng dẫn kết nối", "callback_data": "/start"},
        ],
    ]
}
_STAFF_MENU_MARKUP = {
    "inline_keyboard": [
        [{"text": "🚨 Cảnh báo DIE / Rủi ro / Tiền trôi", "callback_data": "staff:alerts"}],
        [{"text": "💰 Chi tiêu, Số dư & Sheet", "callback_data": "staff:spend"}],
        [{"text": "📊 TKQC LIVE theo khách", "callback_data": "staff:live"}],
        [{"text": "🧩 Tải Extension & Lấy Key", "callback_data": "/ext"}],
        [{"text": "📘 Hướng dẫn sử dụng", "callback_data": "staff:help"}],
    ]
}
_ADMIN_MENU_MARKUP = {"inline_keyboard": [*_STAFF_MENU_MARKUP["inline_keyboard"], ADMIN_TOOLS_ROW]}
_STAFF_BACK_MARKUP = {
    "inline_keyboard": [[{"text": "⬅️ Quay lại Menu", "callback_data": "staff:menu"}]],
}


def parse_staff_customer_scope(raw: Optional[str]) -> dict[str, dict[str, Any]]:
    """Chuẩn hóa JSON staff_customer_scope từ DB thành {chat_id: {'name': str, 'customer_ids': list[int]}}."""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for raw_cid, val in parsed.items():
        cid = str(raw_cid or "").strip()
        if not cid:
            continue
        name = ""
        ids_raw: Any = []
        if isinstance(val, list):
            ids_raw = val
        elif isinstance(val, dict):
            name = str(val.get("name") or "").strip()
            ids_raw = val.get("customer_ids") or []
        else:
            continue
        clean_ids: list[int] = []
        seen: set[int] = set()
        for item in ids_raw if isinstance(ids_raw, list) else []:
            try:
                num = int(item)
            except (TypeError, ValueError):
                continue
            if num > 0 and num not in seen:
                seen.add(num)
                clean_ids.append(num)
        out[cid] = {"name": name, "customer_ids": clean_ids}
    return out


def get_staff_allowed_customer_ids(
    session: Session,
    staff_chat_id: Any,
    *,
    is_admin: bool,
) -> Optional[list[int]]:
    """Trả về None nếu là Admin (toàn quyền), hoặc list[int] customer_ids được giao (fail-closed [] nếu chưa gán)."""
    if is_admin:
        return None
    cfg = session.execute(
        select(TelegramBotConfig)
        .where(TelegramBotConfig.is_active == True)
        .order_by(desc(TelegramBotConfig.id))
        .limit(1)
    ).scalar_one_or_none()
    scope = parse_staff_customer_scope(cfg.staff_customer_scope if cfg else None)
    entry = scope.get(str(staff_chat_id).strip())
    if not entry:
        return []
    return list(entry.get("customer_ids") or [])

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
                    admin_chat_id=(cfg.admin_chat_id or "").strip() or None,
                    allowed_chat_ids=allowed,
                )
        except Exception as exc:
            logger.warning("Không thể đọc telegram_bot_configs từ DB: %s", exc)

    return TelegramBotConnector()


class ExtensionKeyRevoked(Exception):
    pass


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

    def process_update(self, session: Session, update: dict[str, Any], defer_notifications: bool = False) -> Optional[dict[str, Any]]:
        """Tiếp nhận Telegram Update (webhook/polling).

        Thứ tự (D-103): lưu tin -> commit -> đẩy SSE /inbox NGAY -> việc phụ chậm (chuyển tiếp Telegram...).
        defer_notifications=True: việc phụ xếp vào self.deferred để webhook chạy nền sau khi trả 200.
        """
        from app.services import inbox_events

        self._inbox_mark = session.scalar(select(func.max(TelegramMessage.id))) or 0  # cho SSE và Web Push
        self.deferred: list[Any] = []
        self._inbox_seen: set[int] = set()
        try:
            result = self._process_update(session, update)
        except TelegramDeliveryPaused:
            message = update.get("message") or update["edited_message"]
            result = self._record_paused_update(session, message, update.get("update_id"))
        self._publish_new(session)  # lưới an toàn; sự kiện đã phát sớm sẽ không phát lại
        if not defer_notifications:
            self.run_deferred(session)
        return result

    def _publish_new(self, session: Session) -> None:
        """Phát SSE + Web Push cho mọi dòng mới (mỗi dòng đúng 1 lần mỗi update). Chỉ nội bộ, không gọi Telegram."""
        mark = getattr(self, "_inbox_mark", None)
        if mark is None:
            return
        try:
            rows = session.scalars(select(TelegramMessage).where(TelegramMessage.id > mark).order_by(TelegramMessage.id)).all()
            for row in rows:
                self._emit_row(row)
        except Exception:  # noqa: BLE001 - lỗi realtime không làm hỏng webhook
            logger.warning("Không phát được sự kiện hộp thư", exc_info=True)

    def _emit_row(self, row: TelegramMessage) -> None:
        from app.services import inbox_events, push_notify

        seen = getattr(self, "_inbox_seen", None)
        if seen is not None:
            if row.id in seen:
                return
            seen.add(row.id)
        inbox_events.publish_row(row)  # SSE trước (nhanh), Web Push sau ở thread riêng
        push_notify.notify_inbound(row)

    def _defer(self, fn: Any) -> None:
        if not hasattr(self, "deferred"):
            self.deferred = []
        self.deferred.append(fn)

    def run_deferred(self, session: Optional[Session] = None) -> None:
        """Chạy các việc phụ đã xếp hàng; session=None -> tự mở phiên riêng (dùng trong tác vụ nền của webhook)."""
        jobs, self.deferred = list(getattr(self, "deferred", [])), []
        if not jobs:
            return
        own = None
        if session is None:
            from app.db import SessionLocal
            own = session = SessionLocal()
        try:
            for job in jobs:
                try:
                    job(session)
                except Exception:  # noqa: BLE001 - thông báo phụ không được làm hỏng luồng chính
                    session.rollback()
                    logger.warning("Việc phụ sau webhook thất bại", exc_info=True)
        finally:
            if own is not None:
                own.close()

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
    def _check_role_permission(session: Session, role: str, perm_key: str) -> Optional[str]:
        """Kiểm tra quyền vai trò trong Ma trận Quyền Telegram; trả về thông báo từ chối nếu bị tắt."""
        from app.services.app_settings import is_telegram_role_permitted

        if is_telegram_role_permitted(session, role, perm_key):
            return None
        return "⛔ Tính năng này hiện đang được Admin tạm khóa cho nhóm tài khoản của bạn."

    @staticmethod
    def _strip_accents(text: str) -> str:
        import unicodedata

        nfkd = unicodedata.normalize("NFKD", (text or "").replace("đ", "d").replace("Đ", "D"))
        return "".join(ch for ch in nfkd if not unicodedata.combining(ch)).lower()

    @classmethod
    def _match_customer_in_caption(cls, customers: list[Customer], raw_text: str) -> Optional[Customer]:
        norm_text = re.sub(r"\s+", " ", cls._strip_accents(raw_text)).strip()
        if not norm_text:
            return None
        for cust in sorted(customers, key=lambda c: len(c.name or ""), reverse=True):
            norm_name = re.sub(r"\s+", " ", cls._strip_accents(cust.name or "")).strip()
            if not norm_name:
                continue
            if re.search(rf"(?<![a-z0-9]){re.escape(norm_name)}(?![a-z0-9])", norm_text):
                return cust
        return None

    def _send_nap_info(
        self,
        session: Session,
        chat_id: Any,
        customer: Optional[Customer],
        *,
        reply_markup: Optional[dict[str, Any]] = None,
    ) -> str:
        """Gửi thông tin nạp tiền USDT TRC20 + Ngân hàng + ảnh VietQR (nếu đã cấu hình bank_bin)."""
        from urllib.parse import quote
        from app.services.app_settings import get_realtime_monitor_config

        pay_cfg = get_realtime_monitor_config(session)
        cust_name = (customer.name if customer else "TEN_KHACH").strip()
        syntax = f"NAP {cust_name}"

        lines = [f"💳 <b>THÔNG TIN NẠP TIỀN{f' — {html.escape(cust_name)}' if customer else ''}</b>\n"]
        trc20 = (pay_cfg.get("usdt_trc20_address") or "").strip()
        if trc20:
            lines.append(f"• 💎 <b>USDT TRC20:</b> <code>{html.escape(trc20)}</code>")

        bank_bin = (pay_cfg.get("bank_bin") or "").strip()
        bank_name = (pay_cfg.get("bank_name") or "").strip()
        bank_acc = (pay_cfg.get("bank_account_number") or "").strip()
        bank_holder = (pay_cfg.get("bank_account_holder") or "").strip()
        if bank_acc:
            bank_title = f"{bank_name} ({bank_bin})" if (bank_name and bank_bin) else (bank_name or bank_bin or "Ngân hàng")
            lines.append(f"• 🏦 <b>{html.escape(bank_title)}:</b> <code>{html.escape(bank_acc)}</code>")
            if bank_holder:
                lines.append(f"• 👤 Chủ TK: <b>{html.escape(bank_holder)}</b>")
            lines.append(f"• 📝 Nội dung CK: <code>{html.escape(syntax)}</code>")

        if not trc20 and not bank_acc:
            lines.append("ℹ️ Admin chưa cấu hình ví TRC20 hoặc tài khoản ngân hàng trong Cài đặt.")

        nap_text = "\n".join(lines)
        if bank_bin and bank_acc:
            vietqr_url = (
                f"https://img.vietqr.io/image/{quote(bank_bin)}-{quote(bank_acc)}-compact2.png"
                f"?addInfo={quote(syntax)}&accountName={quote(bank_holder)}"
            )
            self.telegram.send_photo(chat_id, vietqr_url, caption=nap_text, reply_markup=reply_markup)
        else:
            self.telegram.send_message(chat_id, nap_text, reply_markup=reply_markup)
        return nap_text

    @staticmethod
    def review_topup_submission(
        session: Session,
        submission_id: int,
        *,
        approve: bool,
        actor: str,
        notifier: Optional[TelegramBotConnector] = None,
    ) -> dict[str, Any]:
        """Duyệt hoặc từ chối bill chuyển khoản từ Leader Team."""
        from datetime import datetime, timezone
        from app.models.telegram import TopupSubmission

        sub = session.get(TopupSubmission, submission_id)
        if sub is None:
            return {"ok": False, "message": f"Không tìm thấy phiếu bill #{submission_id}."}
        if sub.status != "PENDING":
            return {"ok": False, "message": f"Phiếu bill #{submission_id} đã được xử lý trước đó ({sub.status})."}
        if sub.source == "AI_GROUP":
            # D-099: bill AI cần Admin xác nhận số tiền/khách trên Web (sổ ngân sách) và không báo vào nhóm (D-081).
            return {"ok": False, "message": f"Phiếu #{submission_id} do AI bóc từ nhóm: duyệt hoặc từ chối trên Web Admin."}

        sub.status = "APPROVED" if approve else "REJECTED"
        sub.reviewed_by = actor
        sub.reviewed_at = datetime.now(timezone.utc)
        session.flush()

        cust = session.get(Customer, sub.customer_id) if sub.customer_id else None
        cust_label = cust.name if cust else "Chưa xác định"
        status_label = "✅ ĐÃ XÁC NHẬN NHẬN TIỀN" if approve else "❌ ĐÃ TỪ CHỐI BILL"
        group_msg = (
            f"{status_label} (Phiếu #{sub.id})\n"
            f"• Khách hàng: <b>{html.escape(cust_label)}</b>\n"
            f"• Xử lý bởi: <b>{html.escape(actor)}</b>"
        )
        if notifier is not None and sub.group_chat_id:
            try:
                notifier.send_message(sub.group_chat_id, group_msg)
            except TelegramAPIError:
                pass
        if notifier is not None and cust and cust.telegram_chat_id and not str(cust.telegram_chat_id).startswith("-"):
            if str(cust.telegram_chat_id) != str(sub.group_chat_id):
                try:
                    notifier.send_message(cust.telegram_chat_id, group_msg)
                except TelegramAPIError:
                    pass
        return {"ok": True, "status": sub.status, "message": group_msg}

    def _handle_group_message(
        self,
        *,
        session: Session,
        message: dict[str, Any],
        chat_id: Any,
        from_user: dict[str, Any],
        username: str,
        text: str,
        has_photo: bool,
        is_doc_image: bool,
        doc: dict[str, Any],
        is_admin: bool,
        update_id: Optional[str],
    ) -> Optional[dict[str, Any]]:
        """Xử lý tin nhắn trong Group của Team / Khách hàng (bill Leader & yêu cầu hỗ trợ lên Inbox)."""
        from app.models.team import Team
        from app.models.telegram import TopupSubmission
        from app.services.app_settings import is_telegram_role_permitted
        from app.services.teams import parse_partner_leader_ids

        cid_str = str(chat_id)
        team = session.scalar(select(Team).where(Team.group_chat_id == cid_str, Team.is_active.is_(True)))
        group_customer = session.scalar(select(Customer).where(Customer.group_chat_id == cid_str, Customer.is_active.is_(True)))
        if team is None and group_customer is None:
            return None

        txid_match = re.search(r"\b([a-fA-F0-9]{64})\b", text or "")
        txid = txid_match.group(1) if txid_match else None
        is_bill_payload = has_photo or is_doc_image or (txid is not None)

        team_customers = (
            session.scalars(select(Customer).where(Customer.team_id == team.id, Customer.is_active.is_(True)).order_by(Customer.id)).all()
            if team is not None
            else ([group_customer] if group_customer is not None else [])
        )
        matched_cust = self._match_customer_in_caption(team_customers, text) or group_customer

        if is_bill_payload:
            leaders = parse_partner_leader_ids(team.partner_leader_ids_json) if team is not None else []
            sender_uid = str(from_user.get("id") or "").strip()
            sender_uname = str(from_user.get("username") or "").strip().lstrip("@").lower()
            leader_uids = {l.strip() for l in leaders if not l.startswith("@")}
            leader_unames = {l.lstrip("@").lower() for l in leaders if l.startswith("@") or not l.isdigit()}
            is_leader = is_admin or (bool(sender_uid) and sender_uid in leader_uids) or (bool(sender_uname) and sender_uname in leader_unames)

            if not is_leader:
                return None
            if not is_telegram_role_permitted(session, "customer_linked", "partner_leader_bill"):
                return None

            file_id = None
            if has_photo and isinstance(message.get("photo"), list) and message["photo"]:
                file_id = message["photo"][-1].get("file_id")
            elif is_doc_image:
                file_id = doc.get("file_id")

            sub = TopupSubmission(
                team_id=team.id if team else None,
                customer_id=matched_cust.id if matched_cust else None,
                group_chat_id=cid_str,
                telegram_message_id=message.get("message_id") if isinstance(message.get("message_id"), int) else None,
                sender_user_id=sender_uid or None,
                sender_username=from_user.get("username"),
                caption=text or None,
                telegram_file_id=file_id,
                txid=txid,
                status="PENDING",
            )
            session.add(sub)
            session.flush()

            cust_label = matched_cust.name if matched_cust else "Chưa nhận diện khách"
            reply_msg = f"✅ Đã tiếp nhận bill cho khách <b>{html.escape(cust_label)}</b>, đang chờ Admin kiểm tra (Mã #{sub.id})."
            self.telegram.send_message(chat_id, reply_msg)

            admin_cid = str(self.telegram.admin_chat_id or "").strip()
            if admin_cid:
                admin_caption = (
                    f"🧾 <b>BILL CHUYỂN KHOẢN CHỜ DUYỆT (#{sub.id})</b>\n"
                    f"• Team: <b>{html.escape(team.name if team else 'Riêng')}</b>\n"
                    f"• Khách hàng: <b>{html.escape(cust_label)}</b>\n"
                    f"• Leader gửi: <b>@{html.escape(username)}</b>\n"
                    f"• Nội dung: {html.escape(text or '(Không có caption)')}"
                )
                if txid:
                    admin_caption += f"\n• TXID: <code>{html.escape(txid)}</code>"
                markup = {
                    "inline_keyboard": [
                        [
                            {"text": "✅ Xác nhận đã nhận", "callback_data": f"bill_approve:{sub.id}"},
                            {"text": "❌ Từ chối", "callback_data": f"bill_reject:{sub.id}"},
                        ]
                    ]
                }
                try:
                    if file_id:
                        self.telegram.send_photo(admin_cid, file_id, caption=admin_caption, reply_markup=markup)
                    else:
                        self.telegram.send_message(admin_cid, admin_caption, reply_markup=markup)
                except TelegramAPIError:
                    pass

            if update_id:
                session.add(
                    TelegramActivityLog(
                        update_id=update_id,
                        chat_id=cid_str,
                        username=username,
                        command="[BILL_SUBMISSION]",
                        response_summary=reply_msg[:250],
                        status="SUCCESS",
                    )
                )
            session.commit()
            return {"status": "processed", "chat_id": chat_id, "submission_id": sub.id, "text": reply_msg}

        # D-081/D-097: tin nhóm thường chỉ lưu Inbox, không tự gửi lại nội dung tới bất kỳ chat nào.
        if text and not text.startswith("/"):
            # Ghi lịch sử đã chạy trước mọi handler; không tạo bản sao Inbox thứ hai.
            return {"status": "processed", "chat_id": chat_id, "inbox_saved": True}

        return None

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

    def _staff_actor_context(
        self,
        session: Session,
        chat: dict[str, Any],
        from_user: dict[str, Any],
    ) -> tuple[bool, bool, Optional[list[int]]]:
        """Xác định (is_staff, is_admin, allowed_customer_ids).

        Ưu tiên số 1 tuyệt đối: admin_chat_id (không bao giờ bị hạ quyền bởi Customer hoặc scope nhân viên).
        """
        chat_id = chat.get("id")
        is_group = chat.get("type") in ("group", "supergroup")
        sender_id = from_user.get("id")
        actor_id = sender_id if (is_group and sender_id is not None) else chat_id

        admin_cid = str(self.telegram.admin_chat_id or "").strip()
        is_admin_actor = bool(admin_cid) and (
            (sender_id is not None and str(sender_id).strip() == admin_cid)
            or (not is_group and chat_id is not None and str(chat_id).strip() == admin_cid)
        )
        if is_admin_actor:
            return True, True, None

        is_staff = self.telegram.is_chat_allowed(chat_id) and (
            not is_group or (sender_id is not None and self.telegram.is_chat_allowed(sender_id))
        )
        if is_staff:
            check_ids = [str(chat_id)]
            if actor_id is not None and str(actor_id) != str(chat_id):
                check_ids.append(str(actor_id))
            customer_id = session.scalar(
                select(Customer.id).where(
                    Customer.telegram_chat_id.in_(check_ids),
                    Customer.is_active.is_(True),
                ).limit(1)
            )
            is_staff = customer_id is None
        staff_customer_ids = (
            get_staff_allowed_customer_ids(session, actor_id, is_admin=False)
            if is_staff
            else None
        )
        return is_staff, False, staff_customer_ids

    def _open_menu(self, session: Session, chat: dict[str, Any], from_user: dict[str, Any]) -> Any:
        """None: để luồng /menu hiện có xử lý (Admin/nhân viên whitelist ở chat riêng)."""
        chat_id = chat.get("id")
        trusted = is_admin_or_staff(session, self.telegram, str(from_user.get("id") or ""))
        if chat.get("type") in ("group", "supergroup"):
            if not trusted:
                return {"status": "ignored", "chat_id": chat_id}
            text, markup = "🎛 <b>BẢNG CHỨC NĂNG</b>\nChọn thao tác bên dưới:", GROUP_MENU_MARKUP
        else:
            role = self._public_role(session, chat, from_user)
            if role in ("admin", "staff"):
                return None
            if not trusted:
                return "as_start"
            # Nhân viên CRM chưa nằm trong whitelist: không mở dữ liệu, chỉ lấy ID và hướng dẫn đồng bộ nhóm.
            text = ("🎛 <b>BẢNG CHỨC NĂNG (Nhân viên)</b>\n"
                    "Trong nhóm khách, gõ <code>/sync_group</code> để đẩy nhóm về Admin.")
            markup = LIMITED_STAFF_MARKUP
        deny = self._check_role_permission(session, "staff", "cmd_start_menu")
        if deny:
            return {"status": "rejected", "chat_id": chat_id, "reason": "permission_denied", "text": deny}
        if chat.get("type") in ("group", "supergroup"):
            send_group_menu(session, self.telegram, chat, text, markup)
        else:
            self.telegram.send_message(chat_id, text, reply_markup=markup)
        return {"status": "processed", "chat_id": chat_id, "text": text}

    def _public_role(self, session: Session, chat: dict[str, Any], from_user: dict[str, Any]) -> str:
        from app.services.task_dispatcher import get_verified_customer

        is_staff, is_admin, _ = self._staff_actor_context(session, chat, from_user)
        if is_admin:
            return "admin"
        if is_staff:
            return "staff"
        linked = chat.get("type") == "private" and get_verified_customer(
            session, str(chat.get("id")), from_user.get("username")
        )
        return "customer_linked" if linked else "customer_guest"

    def _record_and_forward_inbound_message(
        self,
        session: Session,
        chat_id: Any,
        from_user: dict[str, Any],
        customer: Optional[Customer],
        text: str,
        message: Optional[dict[str, Any]] = None,
    ) -> None:
        """Lưu tin của khách rồi chuyển tiếp ngay cho Admin / Nhân viên phụ trách (đồng bộ)."""
        self._record_inbound_message(session, chat_id, from_user, customer, text, message)
        self._forward_inbound_message(session, chat_id, from_user, customer, text)

    def _record_inbound_message(
        self,
        session: Session,
        chat_id: Any,
        from_user: dict[str, Any],
        customer: Optional[Customer],
        text: str,
        message: Optional[dict[str, Any]] = None,
    ) -> Optional[TelegramMessage]:
        """Lưu tin (text/ảnh/tệp) của khách ở chat riêng, commit rồi đẩy SSE NGAY (D-103). Không gọi mạng ngoài."""
        from app.services import inbox_events
        from app.services.telegram_group_history import _media_info, _reply_info

        message = message or {}
        raw_username = (from_user.get("username") or "").strip().lstrip("@") or None
        display_name = customer.name if customer else (from_user.get("first_name") or raw_username or "Khách mới")
        mid = message.get("message_id") if isinstance(message.get("message_id"), int) else None
        existing = session.scalar(select(TelegramMessage).where(
            TelegramMessage.chat_id == str(chat_id), TelegramMessage.telegram_message_id == mid)) if mid is not None else None
        if existing is not None:  # tin được sửa hoặc Telegram giao lại: không tạo dòng/sự kiện mới
            if message.get("edit_date") is not None and text:
                existing.text = text
            session.commit()
            return existing
        media = _media_info(message)
        reply = _reply_info(message)
        row = TelegramMessage(
            chat_id=str(chat_id), username=raw_username, customer_id=customer.id if customer else None,
            direction="INBOUND", text=text, is_read=False, sender_display_name=display_name,
            sender_telegram_id=str(from_user.get("id")) if from_user.get("id") is not None else None,
            sender_username=raw_username, telegram_message_id=mid,
            sent_at=datetime.fromtimestamp(message["date"], tz=timezone.utc) if isinstance(message.get("date"), int) else None,
            media_type=media["media_type"], telegram_file_id=media["file_id"], media_mime=media["mime"],
            reply_to_message_id=reply["id"], reply_to_text=reply["text"], reply_to_sender_name=reply["name"],
            reply_to_sender_telegram_id=reply["sender_id"],
        )
        session.add(row)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return None
        self._emit_row(row)
        return row

    def _forward_inbound_message(
        self,
        session: Session,
        chat_id: Any,
        from_user: dict[str, Any],
        customer: Optional[Customer],
        text: str,
    ) -> None:
        """Chuyển tiếp thông báo phụ tới Admin/Nhân viên (HTTP Telegram, chậm): chạy SAU khi đã đẩy SSE."""
        raw_username = (from_user.get("username") or "").strip().lstrip("@") or None
        display_name = customer.name if customer else (from_user.get("first_name") or raw_username or "Khách mới")
        text = text or "[Ảnh/tệp]"

        user_tag = f"@{html.escape(raw_username)}" if raw_username else "Chưa có username"
        fwd_msg = (
            f"💬 <b>TIN NHẮN MỚI TỪ KHÁCH HÀNG</b>\n"
            f"• Khách hàng: <b>{html.escape(display_name)}</b>\n"
            f"• Username: {user_tag}\n"
            f"• Chat ID: <code>{html.escape(str(chat_id))}</code>\n"
            f"• Nội dung:\n{html.escape(text)}"
        )
        admin_cid = str(self.telegram.admin_chat_id or "").strip()
        markup = (
            {
                "inline_keyboard": [
                    [{"text": "✅ Đã xử lý / Đã xong", "callback_data": f"msg_read:{customer.id}"}]
                ]
            }
            if customer is not None
            else None
        )
        try:
            self.telegram.send_admin_message(fwd_msg, reply_markup=markup)
        except Exception:
            logger.warning("Không chuyển tiếp được tin nhắn khách tới Admin")

        if customer is not None:
            from app.models.staff import StaffCustomerAssignment, StaffMember
            from app.services.staff_crm import STATUS_ACTIVE

            staff_rows = session.scalars(
                select(StaffMember)
                .join(StaffCustomerAssignment, StaffCustomerAssignment.staff_id == StaffMember.id)
                .where(
                    StaffCustomerAssignment.customer_id == customer.id,
                    StaffCustomerAssignment.is_active.is_(True),
                    StaffMember.status == STATUS_ACTIVE,
                )
            ).all()
            for staff in staff_rows:
                scid = (staff.telegram_chat_id or "").strip()
                if not scid or scid == admin_cid or scid == str(chat_id):
                    continue
                try:
                    self.telegram.send_message(scid, fwd_msg)
                except Exception:
                    continue

    @staticmethod
    def _admin_menu_message() -> str:
        return (
            "👑 <b>MENU QUẢN TRỊ VIÊN (ADMIN) — ADS BUSINESS OS</b>\n\n"
            "Toàn quyền điều hành hệ thống (không giới hạn phạm vi khách hàng):\n"
            "1. 🚨 <b>Cảnh báo DIE / Rủi ro / Tiền trôi</b> — Toàn bộ hệ thống.\n"
            "2. 💰 <b>Chi tiêu, Số dư &amp; Sheet</b> — Tất cả khách hàng.\n"
            "3. 📊 <b>TKQC LIVE theo khách</b> — Toàn bộ TKQC.\n"
            "4. 🛡️ <b>Lệnh quản trị</b> — <code>/khoatk</code>, <code>/set_bm</code>, <code>/quy</code>, <code>/khach</code>, <code>/ext</code>.\n"
            "5. 📘 <b>Hướng dẫn sử dụng</b>."
        )

    @staticmethod
    def _staff_menu_message() -> str:
        return (
            "📋 <b>MENU NHÂN VIÊN — ADS BUSINESS OS</b>\n\n"
            "Chọn nhanh chức năng bên dưới:\n"
            "1. 🚨 <b>Cảnh báo DIE / Rủi ro / Tiền trôi</b> — Xem TKQC mới DIE, cảnh báo hoặc có tiền trôi bất thường hôm nay (chỉ trong phạm vi được giao).\n"
            "2. 💰 <b>Chi tiêu, Số dư &amp; Sheet</b> — Tra cứu chi tiêu, số dư và ngày cập nhật Google Sheet của khách hàng được giao.\n"
            "3. 📊 <b>TKQC LIVE theo khách</b> — Xem danh sách TKQC đang LIVE và khách hàng sở hữu trong phạm vi được giao.\n"
            "4. 🧩 <b>Tải Extension &amp; Lấy Key</b> — Tải file cài đặt Extension ADS và lấy Key cá nhân (<code>/ext</code>).\n"
            "5. 📘 <b>Hướng dẫn sử dụng</b> — Xem cú pháp lệnh nhanh và cách thao tác."
        )

    @staticmethod
    def _resolve_extension_zip_path() -> Optional[Path]:
        from app.core.extension_bundle import extension_zip_path

        return extension_zip_path()

    @staticmethod
    def _get_or_create_extension_key_for_telegram(
        session: Session,
        *,
        role: str,
        owner_name: str,
        customer_id: Optional[int] = None,
        staff_id: Optional[int] = None,
    ):
        from app.api.v1.extension_auth import generate_extension_key_value
        from app.models.extension_auth import ExtensionAccessKey

        q = select(ExtensionAccessKey).where(ExtensionAccessKey.is_active.is_(True))
        if customer_id is not None:
            q = q.where(ExtensionAccessKey.customer_id == customer_id)
        elif staff_id is not None:
            q = q.where(ExtensionAccessKey.staff_id == staff_id)
        else:
            q = q.where(
                ExtensionAccessKey.role == role,
                ExtensionAccessKey.customer_id.is_(None),
                ExtensionAccessKey.staff_id.is_(None),
            )
        existing = session.scalar(q.order_by(ExtensionAccessKey.id.desc()))
        if existing is not None:
            return existing
        owner_column = ExtensionAccessKey.customer_id if customer_id is not None else ExtensionAccessKey.staff_id
        owner_id = customer_id if customer_id is not None else staff_id
        if owner_id is not None and session.scalar(
            select(ExtensionAccessKey.id).where(owner_column == owner_id).limit(1)
        ):
            # Admin đã khóa key của người này: không được tự cấp key mới để lách.
            raise ExtensionKeyRevoked()

        new_key = ExtensionAccessKey(
            label=f"Key - {owner_name}",
            key_value=generate_extension_key_value(),
            role=role,
            customer_id=customer_id,
            staff_id=staff_id,
            is_active=True,
        )
        session.add(new_key)
        session.commit()
        session.refresh(new_key)
        return new_key

    def _send_extension_package_and_key(
        self,
        session: Session,
        chat_id: Any,
        *,
        role: str,
        owner_name: str,
        customer_id: Optional[int] = None,
        staff_id: Optional[int] = None,
        reply_markup: Optional[dict[str, Any]] = None,
    ) -> str:
        import hashlib
        from app.services.app_settings import (
            get_extension_distribution_config,
            save_extension_distribution_config,
        )

        key_obj = self._get_or_create_extension_key_for_telegram(
            session,
            role=role,
            owner_name=owner_name,
            customer_id=customer_id,
            staff_id=staff_id,
        )
        dist_cfg = get_extension_distribution_config(session)
        version = dist_cfg.get("latest_bridge_version") or "2.3.1"

        key_msg = (
            f"🧩 <b>EXTENSION ADSOS CHECK (v{html.escape(str(version))})</b>\n\n"
            f"• Chủ sở hữu: <b>{html.escape(owner_name)}</b> ({role})\n"
            f"• Key cá nhân (chạm để copy):\n<code>{html.escape(key_obj.key_value)}</code>\n\n"
            f"<b>Hướng dẫn cài đặt nhanh (3 bước):</b>\n"
            f"1️⃣ Giải nén file <code>adsos-ads-extension.zip</code> bên dưới.\n"
            f"2️⃣ Mở Chrome → <code>chrome://extensions</code> → Bật <b>Chế độ nhà phát triển (Developer mode)</b> → <b>Load unpacked</b> chọn thư mục vừa giải nén.\n"
            f"3️⃣ Bấm icon Extension trên trình duyệt (hoặc mở <code>https://app.vextech.vn/adscheck?ext=1</code>) và dán Key trên (1 Key dùng cho mọi Chrome Profile)."
        )
        self.telegram.send_message(chat_id, key_msg, reply_markup=reply_markup)

        zip_path = self._resolve_extension_zip_path()
        if zip_path is not None and zip_path.is_file():
            file_hash = hashlib.sha256(zip_path.read_bytes()).hexdigest()[:16]
            cached_id = dist_cfg.get("cached_telegram_file_id")
            cached_hash = dist_cfg.get("cached_file_hash")
            doc_arg: Any = cached_id if (cached_id and cached_hash == file_hash and self.telegram.mode == "live") else zip_path
            res = self.telegram.send_document(
                chat_id,
                doc_arg,
                caption=f"📦 Extension ADSOS Check v{version} (adsos-ads-extension.zip)",
            )
            new_fid = res.get("file_id")
            if new_fid and self.telegram.mode == "live" and new_fid != cached_id:
                try:
                    save_extension_distribution_config(
                        session,
                        {"cached_telegram_file_id": new_fid, "cached_file_hash": file_hash},
                    )
                except Exception:
                    pass
        else:
            self.telegram.send_message(
                chat_id,
                "⚠️ Hiện chưa tìm thấy file <code>adsos-ads-extension.zip</code> trên máy chủ. Vui lòng liên hệ Admin.",
            )
        return key_msg

    def _handle_ext_command(
        self,
        session: Session,
        chat_id: Any,
        chat: dict[str, Any],
        from_user: dict[str, Any],
        is_private: bool,
    ) -> tuple[str, str]:
        """Luôn trả lời người bấm, kể cả khi lỗi."""
        if not is_private:
            # Key là bí mật cá nhân: không bao giờ đăng vào nhóm.
            msg = "🔒 Vui lòng nhắn riêng cho bot rồi gõ <code>/ext</code> để nhận Extension và Key cá nhân."
            self.telegram.send_message(chat_id, msg)
            return "REJECTED", msg
        try:
            return self._issue_extension(session, chat_id, chat, from_user, is_private)
        except TelegramDeliveryPaused:
            raise
        except ExtensionKeyRevoked:
            session.rollback()
            msg = "⛔ Key Extension của bạn đã bị khóa. Vui lòng liên hệ Admin để được cấp lại."
        except Exception as exc:  # noqa: BLE001 - người bấm nút phải nhận được phản hồi
            session.rollback()
            logger.warning("Lỗi cấp Extension qua Telegram: %s", type(exc).__name__, exc_info=True)
            msg = "⚠️ Chưa gửi được Extension/Key do lỗi hệ thống. Vui lòng thử lại hoặc liên hệ Admin."
        self.telegram.send_message(chat_id, msg)
        return "ERROR", msg

    def _issue_extension(
        self,
        session: Session,
        chat_id: Any,
        chat: dict[str, Any],
        from_user: dict[str, Any],
        is_private: bool,
    ) -> tuple[str, str]:
        from app.models.staff import StaffMember
        from app.services.task_dispatcher import get_verified_customer

        is_staff, is_admin, _ = self._staff_actor_context(session, chat, from_user)
        if is_admin:
            msg = self._send_extension_package_and_key(
                session,
                chat_id,
                role="ADMIN",
                owner_name="ADMIN",
                reply_markup=_STAFF_MENU_MARKUP if is_private else None,
            )
            return "SUCCESS", msg

        # Nhân viên được xác minh bằng hồ sơ CRM đang hoạt động, không phụ thuộc whitelist chat.
        sender_id = str(from_user.get("id") or chat_id).strip()
        staff_obj = session.scalar(
            select(StaffMember).where(
                StaffMember.telegram_chat_id == sender_id,
                StaffMember.status == "ACTIVE",
            )
        )
        if is_staff or staff_obj is not None:
            deny_staff = self._check_role_permission(session, "staff", "cmd_extension_download")
            if deny_staff:
                self.telegram.send_message(chat_id, deny_staff)
                return "REJECTED", deny_staff
            owner_name = staff_obj.name if staff_obj else f"Nhân viên {sender_id}"
            msg = self._send_extension_package_and_key(
                session,
                chat_id,
                role="STAFF",
                owner_name=owner_name,
                staff_id=staff_obj.id if staff_obj else None,
                reply_markup=_STAFF_MENU_MARKUP if is_private else None,
            )
            return "SUCCESS", msg

        verified_cust = (
            get_verified_customer(session, str(chat_id), from_user.get("username"))
            if is_private
            else None
        )
        if verified_cust is None:
            reject_msg = (
                "⛔ Tài khoản Telegram của bạn chưa được liên kết với hồ sơ khách hàng.\n"
                "Hãy bấm nút <b>🆔 Lấy Chat ID &amp; Username</b> bên dưới gửi Admin gắn vào hệ thống trước khi tải Extension."
            )
            self.telegram.send_message(chat_id, reject_msg, reply_markup=_MYID_REPLY_MARKUP)
            return "REJECTED", reject_msg

        deny_cust = self._check_role_permission(session, "customer_linked", "cmd_extension_download")
        if deny_cust:
            self.telegram.send_message(chat_id, deny_cust)
            return "REJECTED", deny_cust

        msg = self._send_extension_package_and_key(
            session,
            chat_id,
            role="CUSTOMER",
            owner_name=verified_cust.name,
            customer_id=verified_cust.id,
            reply_markup=_CUSTOMER_MENU_MARKUP,
        )
        return "SUCCESS", msg

    def _handle_staff_callback(
        self,
        session: Session,
        cb_data: str,
        allowed_customer_ids: Optional[list[int]],
    ) -> tuple[str, dict[str, Any]]:
        if cb_data == "staff:menu":
            return self._staff_menu_message(), _STAFF_MENU_MARKUP
        if cb_data == "staff:help":
            msg = (
                "📘 <b>HƯỚNG DẪN SỬ DỤNG CHO NHÂN VIÊN</b>\n\n"
                "• <code>/menu</code> hoặc <code>/start</code>: Mở lại Menu nút bấm nhanh.\n"
                "• <code>/khach &lt;tên&gt;</code>: Tra cứu nhanh thông tin &amp; TKQC của khách hàng được giao.\n"
                "• <code>/tk [trang]</code>: Danh sách TKQC trong phạm vi phụ trách.\n"
                "• <code>/baocao [act_id] [today|yesterday|last_7d|this_month]</code>: Báo cáo hiệu suất.\n"
                "• <code>/myid</code>: Lấy Chat ID &amp; Username Telegram.\n\n"
                "🧭 <b>Hướng dẫn bước tiếp theo:</b> Bấm <b>Quay lại Menu</b> hoặc gõ <code>/khach &lt;tên&gt;</code> để tra cứu chi tiết."
            )
            return msg, _STAFF_BACK_MARKUP

        if allowed_customer_ids is not None and len(allowed_customer_ids) == 0:
            return _NO_SCOPE_MSG, _STAFF_BACK_MARKUP

        cust_query = select(Customer).where(Customer.is_active == True).order_by(Customer.name)
        if allowed_customer_ids is not None:
            cust_query = cust_query.where(Customer.id.in_(allowed_customer_ids))
        customers = session.scalars(cust_query).all()
        cust_map = {c.id: c for c in customers}

        if not customers:
            return "ℹ️ Không tìm thấy khách hàng hoạt động nào trong phạm vi phụ trách.", _STAFF_BACK_MARKUP

        if cb_data == "staff:alerts":
            acc_query = select(SyncedAdAccount).where(
                customer_account_filter(cust_map),
                SyncedAdAccount.status_dot.in_(("DIE", "WARNING")),
            ).order_by(SyncedAdAccount.status_dot, SyncedAdAccount.name)
            alert_accs = session.scalars(acc_query.limit(20)).all()
            lines = ["🚨 <b>CẢNH BÁO DIE / RỦI RO / TIỀN TRÔI</b>\n"]
            if not alert_accs:
                lines.append("🟢 Chưa ghi nhận TKQC nào ở trạng thái DIE hoặc WARNING trong phạm vi của bạn.")
            else:
                for acc in alert_accs:
                    cust = next((cust_map[cid] for cid in sorted(member_ids(acc)) if cid in cust_map), None)
                    dot = (acc.status_dot or "WARNING").upper()
                    icon = "🔴" if dot == "DIE" else "🟡"
                    lines.append(
                        f"{icon} <b>{self._account_name(acc.name)}</b> (<code>{html.escape(str(acc.act_id).removeprefix('act_'))}</code>) · <b>{dot}</b>\n"
                        f"   • Khách: {html.escape(cust.name if cust else '—')} · Chi tiêu: {self._fmt_money((scoped_month_spend(session, acc, cust_map) or {}).get(acc.currency) if uses_campaign_spend(session, acc) else acc.total_spend, acc.currency)}"
                    )
            lines.append(
                "\n🧭 <b>Hướng dẫn bước tiếp theo:</b> Gõ <code>/baocao &lt;act_id&gt; today</code> hoặc <code>/khach &lt;tên&gt;</code> để kiểm tra chi tiết."
            )
            return "\n".join(lines), _STAFF_BACK_MARKUP

        if cb_data == "staff:live" or cb_data.startswith("staff:live:"):
            return self._staff_live_step(session, cb_data, customers)

        if cb_data == "staff:spend":
            lines = ["💰 <b>CHI TIÊU, SỐ DƯ &amp; GOOGLE SHEET</b>\n"]
            keyboard_rows: list[list[dict[str, str]]] = []
            for cust in customers[:10]:
                accs = session.scalars(
                    select(SyncedAdAccount).where(customer_account_filter([cust.id]))
                ).all()
                sheet_note = f"Tab: {html.escape(cust.sheet_tab_name)}" if cust.sheet_tab_name else "Chưa gắn Sheet"
                sync_note = f" · {cust.sync_time}" if cust.sync_time else ""
                lines.append(
                    f"• <b>{html.escape(cust.name)}</b> (#{cust.id}) — {len(accs)} TKQC · {sheet_note}{sync_note}"
                )
                keyboard_rows.append([
                    {"text": f"👤 {cust.name}", "callback_data": f"staff:cust:{cust.id}"}
                ])
            keyboard_rows.append([{"text": "⬅️ Quay lại Menu", "callback_data": "staff:menu"}])
            lines.append(
                "\n🧭 <b>Hướng dẫn bước tiếp theo:</b> Bấm vào tên khách hàng bên dưới để xem chi tiết, hoặc gõ <code>/khach &lt;tên&gt;</code>."
            )
            return "\n".join(lines), {"inline_keyboard": keyboard_rows}

        if cb_data.startswith("staff:cust:"):
            raw_cid = cb_data.split(":", 2)[2]
            if not raw_cid.isdigit():
                return "⚠️ Mã khách hàng không hợp lệ.", _STAFF_BACK_MARKUP
            target_id = int(raw_cid)
            if allowed_customer_ids is not None and target_id not in allowed_customer_ids:
                return "⛔ Bạn không có quyền xem khách hàng ngoài phạm vi được phân công.", _STAFF_BACK_MARKUP
            cust = session.get(Customer, target_id)
            if not cust or not cust.is_active:
                return "ℹ️ Không tìm thấy khách hàng.", _STAFF_BACK_MARKUP
            return self._format_customer_scope_detail(session, cust), _STAFF_BACK_MARKUP

        return self._staff_menu_message(), _STAFF_MENU_MARKUP

    def _staff_live_step(
        self, session: Session, cb_data: str, customers: list[Customer]
    ) -> tuple[str, dict[str, Any]]:
        """Bước 1 `staff:live[:p:<trang>]`: chọn khách. Bước 2 `staff:live:c:<id>[:<trang>]`: TKQC LIVE từ DB.

        `customers` đã được lọc theo phạm vi của người bấm.
        """
        parts = cb_data.split(":")[2:]
        menu_row = [{"text": "⬅️ Quay lại Menu", "callback_data": "staff:menu"}]

        def pager(prefix: str, page: int, pages: int) -> list[dict[str, str]]:
            row = []
            if page > 1:
                row.append({"text": "◀️ Trước", "callback_data": f"{prefix}{page - 1}"})
            if page < pages:
                row.append({"text": "Sau ▶️", "callback_data": f"{prefix}{page + 1}"})
            return row

        def page_of(value: str, pages: int) -> int:
            return min(max(int(value), 1), pages) if value.isdigit() else 1

        if parts[:1] == ["c"]:
            raw_id = parts[1] if len(parts) > 1 else ""
            customer = next((c for c in customers if str(c.id) == raw_id), None)
            if customer is None:
                return "⛔ Khách hàng không thuộc phạm vi của bạn hoặc đã ngừng hoạt động.", _STAFF_BACK_MARKUP
            accounts = session.scalars(
                select(SyncedAdAccount)
                .where(customer_account_filter([customer.id]), SyncedAdAccount.status_dot == "LIVE")
                .order_by(SyncedAdAccount.name, SyncedAdAccount.id)
            ).all()
            pages = max(1, -(-len(accounts) // LIVE_ACCOUNTS_PER_PAGE))
            page = page_of(parts[2] if len(parts) > 2 else "1", pages)
            lines = [f"📊 <b>TKQC LIVE — {html.escape(customer.name)}</b> ({len(accounts)} tài khoản)\n"]
            if not accounts:
                lines.append("ℹ️ Khách này chưa có TKQC nào ở trạng thái LIVE.")
            for acc in accounts[(page - 1) * LIVE_ACCOUNTS_PER_PAGE: page * LIVE_ACCOUNTS_PER_PAGE]:
                lines.append(
                    f"🟢 <b>{self._account_name(acc.name)}</b> (<code>{html.escape(str(acc.act_id).removeprefix('act_'))}</code>)"
                    f" · Chi tiêu: {self._fmt_money((scoped_month_spend(session, acc, [customer.id]) or {}).get(acc.currency) if uses_campaign_spend(session, acc) else acc.total_spend, acc.currency)}"
                )
            if pages > 1:
                lines.append(f"\nTrang {page}/{pages}")
            rows = [pager(f"staff:live:c:{customer.id}:", page, pages),
                    [{"text": "👥 Chọn khách khác", "callback_data": "staff:live"}], menu_row]
            return "\n".join(lines), {"inline_keyboard": [r for r in rows if r]}

        pages = max(1, -(-len(customers) // LIVE_CUSTOMERS_PER_PAGE))
        page = page_of(parts[1] if parts[:1] == ["p"] and len(parts) > 1 else "1", pages)
        shown = customers[(page - 1) * LIVE_CUSTOMERS_PER_PAGE: page * LIVE_CUSTOMERS_PER_PAGE]
        rows = [[{"text": f"👤 {c.name}", "callback_data": f"staff:live:c:{c.id}"}] for c in shown]
        rows += [pager("staff:live:p:", page, pages), menu_row]
        title = "📊 <b>TKQC LIVE THEO KHÁCH</b>\nChọn khách hàng cần xem"
        if pages > 1:
            title += f" (trang {page}/{pages})"
        return title + ":", {"inline_keyboard": [r for r in rows if r]}

    def _format_customer_scope_detail(self, session: Session, cust: Customer) -> str:
        accs = session.scalars(
            select(SyncedAdAccount)
            .where(customer_account_filter([cust.id]))
            .order_by(SyncedAdAccount.name)
        ).all()
        live_cnt = sum(1 for a in accs if (a.status_dot or "").upper() == "LIVE")
        die_cnt = sum(1 for a in accs if (a.status_dot or "").upper() == "DIE")
        lines = [
            f"👤 <b>{html.escape(cust.name)}</b> (<code>#{cust.id}</code>)\n",
            f"• Phí dịch vụ: <b>{float(cust.fee_rate) * 100:.2f}%</b>",
            f"• TKQC đang gán: <b>{len(accs)}</b> ({live_cnt} LIVE · {die_cnt} DIE)",
            f"• Google Sheet: {html.escape(cust.sheet_tab_name or 'Chưa cấu hình')} {f'({cust.sync_time})' if cust.sync_time else ''}",
        ]
        for acc in accs[:8]:
            dot = (acc.status_dot or "—").upper()
            lines.append(
                f"  - <code>{html.escape(str(acc.act_id).removeprefix('act_'))}</code> ({dot}): {self._fmt_money((scoped_month_spend(session, acc, [cust.id]) or {}).get(acc.currency) if uses_campaign_spend(session, acc) else acc.total_spend, acc.currency)}"
            )
        lines.append(
            "\n🧭 <b>Hướng dẫn bước tiếp theo:</b> Gõ <code>/baocao &lt;act_id&gt; today</code> hoặc bấm <b>Quay lại Menu</b>."
        )
        return "\n".join(lines)

    def _cmd_khach(
        self,
        session: Session,
        args: list[str],
        allowed_customer_ids: Optional[list[int]],
    ) -> str:
        if allowed_customer_ids is not None and len(allowed_customer_ids) == 0:
            return _NO_SCOPE_MSG
        keyword = " ".join(args).strip()
        if not keyword:
            return "⚠️ Cú pháp: <code>/khach &lt;tên_khách_hàng&gt;</code>"
        all_active = session.scalars(
            select(Customer).where(Customer.is_active == True).order_by(Customer.name)
        ).all()
        matched_all = [c for c in all_active if keyword.lower() in (c.name or "").lower()]
        if allowed_customer_ids is not None:
            matched_scoped = [c for c in matched_all if c.id in allowed_customer_ids]
            if not matched_scoped:
                return "⛔ Không tìm thấy khách hàng phù hợp trong phạm vi được phân công cho bạn."
            matched_all = matched_scoped
        if not matched_all:
            return f"ℹ️ Không tìm thấy khách hàng nào khớp với <code>{html.escape(keyword)}</code>."
        return "\n\n".join(self._format_customer_scope_detail(session, c) for c in matched_all[:3])

    def _process_update(self, session: Session, update: dict[str, Any]) -> Optional[dict[str, Any]]:
        from app.services.telegram_group_watch import record_update
        from app.services.telegram_group_history import record_group_message

        try:
            record_group_message(session, update, self.telegram)
        except Exception:  # noqa: BLE001 - ghi lịch sử thụ động không được làm hỏng webhook (D-099)
            session.rollback()
            logger.warning("Không ghi được lịch sử nhóm", exc_info=True)
        self._publish_new(session)  # tin nhóm đã commit: đẩy /inbox trước mọi xử lý khác (D-103)
        record_update(session, update, self.telegram)  # nghe ngầm thành viên nhóm, không gửi gì
        if handle_group_event(session, update, self.telegram):  # bot vào/rời nhóm, nhóm đổi tên
            return {"status": "group_update"}
        if "chat_member" in update or "my_chat_member" in update:
            welcome_new_member(session, update, self.telegram)
            return {"status": "member_update"}

        callback = update.get("callback_query")
        if callback:
            cb_data = (callback.get("data") or "").strip()
            cb_cmd = cb_data.split()[0].lower().split("@")[0] if cb_data else ""
            cb_msg = callback.get("message") or {}
            cb_chat = cb_msg.get("chat") or {}
            cb_chat_id = cb_chat.get("id")
            cb_from = callback.get("from") or {}
            if not cb_chat_id:
                return None

            is_public_myid = cb_cmd in ("/myid", "myid")
            is_ext_cb = cb_cmd == "/ext"
            is_customer_menu_cb = cb_cmd in ("/balance", "/accounts", "/start", "/nap")
            is_staff_cb = cb_data.startswith("staff:")
            is_camp_cb = cb_data.startswith("camp_ok:") or cb_data.startswith("camp_pause:")
            is_stopads_cb = cb_data.startswith("stopads_confirm:") or cb_data.startswith("stopads_cancel:")
            is_bill_cb = cb_data.startswith("bill_approve:") or cb_data.startswith("bill_reject:")
            is_msg_read_cb = cb_data.startswith("msg_read:")
            is_sync_admin_cb = cb_data.startswith(ADMIN_CALLBACK_PREFIXES + GROUP_CALLBACK_PREFIXES)
            is_menu_cb = cb_data.startswith(MENU_CALLBACK_PREFIX)
            is_bmshare_cb = cb_data.startswith("bms:")
            is_daily_report_cb = cb_data.startswith("dr:")
            cb_chat_type = (cb_chat.get("type") or "").strip().lower()
            if is_public_myid and cb_chat_type in ("group", "supergroup"):
                return None
            # Chỉ chính chủ trong chat riêng mới gửi được thông tin của mình; ID lấy từ `from`, không từ callback_data.
            is_sync_cb = cb_data == SYNC_CALLBACK
            if is_sync_cb and (cb_chat_type != "private" or cb_from.get("id") != cb_chat_id):
                return None
            if not is_public_myid and not is_ext_cb and not is_customer_menu_cb and not is_staff_cb and not is_camp_cb and not is_stopads_cb and not is_bill_cb and not is_msg_read_cb and not is_bmshare_cb and not is_sync_cb and not is_sync_admin_cb and not is_menu_cb and not is_daily_report_cb:
                return None

            update_id = str(update.get("update_id")) if update.get("update_id") is not None else None
            if update_id and session.scalar(
                select(TelegramActivityLog.id).where(TelegramActivityLog.update_id == update_id)
            ):
                return {"status": "duplicate", "chat_id": cb_chat_id}
            if is_daily_report_cb:  # tự kiểm tra quyền/tạm dừng và luôn trả lời nút
                from app.services import telegram_daily_report_actions
                return telegram_daily_report_actions.handle_callback(session, callback, update_id, self.telegram, self._defer)
            if telegram_delivery_paused(session):
                return self._record_paused_update(
                    session,
                    {"chat": cb_chat, "from": cb_from, "text": cb_data or "/myid"},
                    update_id,
                )

            if is_bmshare_cb:
                from app.services.telegram_bm_shares import handle_callback
                return handle_callback(session, callback, update.get("update_id"), self.telegram)
            menu_denial = None
            if is_menu_cb:  # kiểm tra quyền tại thời điểm bấm, không tin nút đã gửi trước đó
                _, menu_is_admin, _ = self._staff_actor_context(session, cb_chat, cb_from)
                menu_denial = menu_button_denial(
                    cb_data, is_admin=menu_is_admin, chat_type=cb_chat_type,
                    is_trusted=is_admin_or_staff(session, self.telegram, str(cb_from.get("id") or "")),
                )
            self.telegram.answer_callback_query(callback.get("id"), menu_denial)
            cb_username = cb_from.get("username") or cb_from.get("first_name") or str(cb_chat_id)
            if is_public_myid:
                reply_text = self._format_myid_reply(cb_chat_id, cb_from)
                markup = _CUSTOMER_MENU_MARKUP if cb_chat_type == "private" else None
                if markup and self._public_role(session, cb_chat, cb_from) == "customer_guest":
                    markup = {"inline_keyboard": [*markup["inline_keyboard"], SYNC_BUTTON_ROW]}
                self.telegram.send_message(cb_chat_id, reply_text, reply_markup=markup)
                status_val = "SUCCESS"
            elif is_menu_cb:
                command = cb_data.removeprefix(MENU_CALLBACK_PREFIX)
                if menu_denial:
                    reply_text, status_val = menu_denial, "REJECTED"
                elif command == "sync_group":
                    reply_text = sync_group_command(session, self.telegram, {"chat": cb_chat, "from": cb_from})
                    delete_menu_card(session, self.telegram, str(cb_chat_id), cb_msg.get("message_id"))
                    status_val = "SUCCESS"
                else:
                    reply_text = (
                        format_unsynced(session, self.telegram) if command == "unsynced"
                        else f"ℹ️ {remind_next(session, self.telegram, manual=True)}"
                    )
                    self.telegram.send_message(cb_chat_id, reply_text)
                    status_val = "SUCCESS"
            elif is_sync_cb:
                deny_sync = self._check_role_permission(
                    session, self._public_role(session, cb_chat, cb_from), "cmd_myid_private"
                )
                sent_ok, reply_text = (False, deny_sync) if deny_sync else request_sync(session, self.telegram, cb_from)
                self.telegram.send_message(cb_chat_id, reply_text)
                status_val = "SUCCESS" if sent_ok else "REJECTED"
            elif is_ext_cb:
                status_val, reply_text = self._handle_ext_command(
                    session,
                    cb_chat_id,
                    cb_chat,
                    cb_from,
                    is_private=(cb_chat_type == "private"),
                )
            elif is_customer_menu_cb:
                from app.services.task_dispatcher import get_verified_customer

                verified_cust = (
                    get_verified_customer(session, str(cb_chat_id), cb_from.get("username"))
                    if cb_chat_type == "private"
                    else None
                )
                if cb_cmd == "/start":
                    if verified_cust is not None:
                        reply_text = self._cmd_help_customer(verified_cust)
                        self.telegram.send_message(cb_chat_id, reply_text, reply_markup=_CUSTOMER_MENU_MARKUP)
                    else:
                        reply_text = (
                            "👋 <b>Chào mừng bạn đến với Ads Business OS!</b>\n\n"
                            "Tài khoản Telegram của bạn chưa được liên kết với hồ sơ khách hàng.\n"
                            "Hãy bấm nút bên dưới hoặc gõ <code>/myid</code> để lấy <b>Chat ID</b> và <b>Username</b> gửi cho nhân viên hỗ trợ."
                        )
                        self.telegram.send_message(cb_chat_id, reply_text, reply_markup=_MYID_REPLY_MARKUP)
                    status_val = "SUCCESS"
                elif verified_cust is None:
                    reply_text = (
                        "ℹ️ Tài khoản Telegram của bạn chưa được liên kết hoặc chưa đúng chat riêng.\n"
                        "Vui lòng bấm nút <b>🆔 Lấy Chat ID &amp; Username</b> bên dưới gửi CSKH gắn vào hệ thống."
                    )
                    self.telegram.send_message(cb_chat_id, reply_text, reply_markup=_MYID_REPLY_MARKUP)
                    status_val = "REJECTED"
                elif cb_cmd == "/balance":
                    reply_text = self._customer_balance_text(session, verified_cust)
                    self.telegram.send_message(cb_chat_id, reply_text, reply_markup=_CUSTOMER_MENU_MARKUP)
                    status_val = "SUCCESS"
                elif cb_cmd == "/nap":
                    deny_nap = self._check_role_permission(session, "customer_linked", "cmd_nap")
                    if deny_nap:
                        reply_text = deny_nap
                        self.telegram.send_message(cb_chat_id, reply_text)
                        status_val = "REJECTED"
                    else:
                        reply_text = self._send_nap_info(session, cb_chat_id, verified_cust, reply_markup=_CUSTOMER_MENU_MARKUP)
                        status_val = "SUCCESS"
                else:
                    reply_text = self._customer_accounts_text(session, verified_cust, 1)
                    self.telegram.send_message(cb_chat_id, reply_text, reply_markup=_CUSTOMER_MENU_MARKUP)
                    status_val = "SUCCESS"
            elif is_sync_admin_cb:
                _is_staff, is_admin, _staff_customer_ids = self._staff_actor_context(session, cb_chat, cb_from)
                if not is_admin:
                    reply_text = "⛔ Chỉ Admin mới có quyền gắn Telegram hoặc nhóm vào khách hàng."
                    self.telegram.send_message(cb_chat_id, reply_text)
                    status_val = "REJECTED"
                else:
                    handler = handle_group_callback if cb_data.startswith(GROUP_CALLBACK_PREFIXES) else handle_admin_callback
                    ok, reply_text = handler(
                        session, self.telegram, cb_data, cb_chat_id, cb_msg.get("message_id"), f"tg:{cb_username}"
                    )
                    status_val = "SUCCESS" if ok else "ERROR"
            elif is_bill_cb:
                _is_staff, is_admin, _staff_customer_ids = self._staff_actor_context(session, cb_chat, cb_from)
                if not is_admin:
                    reply_text = "⛔ Chỉ Admin mới có quyền duyệt / từ chối bill nạp tiền."
                    self.telegram.send_message(cb_chat_id, reply_text)
                    status_val = "REJECTED"
                else:
                    approve = cb_data.startswith("bill_approve:")
                    try:
                        sub_id = int(cb_data.split(":", 1)[1].strip())
                    except ValueError:
                        sub_id = 0
                    res = self.review_topup_submission(
                        session,
                        sub_id,
                        approve=approve,
                        actor=f"tg:{cb_username}",
                        notifier=self.telegram,
                    )
                    reply_text = res["message"]
                    status_val = "SUCCESS" if res.get("ok") else "ERROR"
                    self.telegram.send_message(cb_chat_id, reply_text)
            elif is_msg_read_cb:
                is_staff_cb_actor, is_admin_cb_actor, _ = self._staff_actor_context(session, cb_chat, cb_from)
                if not is_admin_cb_actor and not is_staff_cb_actor:
                    reply_text = "⛔ Chỉ Admin hoặc Nhân viên mới có quyền đánh dấu đã xong."
                    self.telegram.send_message(cb_chat_id, reply_text)
                    status_val = "REJECTED"
                else:
                    try:
                        target_cust_id = int(cb_data.split(":", 1)[1].strip())
                    except ValueError:
                        target_cust_id = 0
                    unread_rows = session.scalars(
                        select(TelegramMessage).where(
                            TelegramMessage.customer_id == target_cust_id,
                            TelegramMessage.direction == "INBOUND",
                            TelegramMessage.is_read.is_(False),
                        )
                    ).all()
                    for row in unread_rows:
                        row.is_read = True
                    session.commit()
                    reply_text = f"✅ Đã đánh dấu đã xử lý toàn bộ tin nhắn của khách #{target_cust_id}."
                    self.telegram.send_message(cb_chat_id, reply_text)
                    status_val = "SUCCESS"
            elif is_camp_cb:
                _is_staff, is_admin, _staff_customer_ids = self._staff_actor_context(session, cb_chat, cb_from)
                if not is_admin:
                    reply_text = "⛔ Chỉ Admin mới có quyền xử lý cảnh báo chiến dịch."
                    self.telegram.send_message(cb_chat_id, reply_text)
                    status_val = "REJECTED"
                else:
                    from app.services.realtime_monitor import confirm_campaign_owner, pause_campaign_from_alert

                    if cb_data.startswith("camp_ok:"):
                        camp_id = cb_data.split(":", 1)[1].strip()
                        res = confirm_campaign_owner(session, camp_id, actor=f"tg:{cb_username}")
                        reply_text = res["message"]
                        status_val = "SUCCESS" if res.get("ok") else "ERROR"
                    else:
                        camp_id = cb_data.split(":", 1)[1].strip()
                        self._bind_meta(session)
                        res = pause_campaign_from_alert(session, camp_id, self.meta, actor=f"tg:{cb_username}")
                        reply_text = res["message"]
                        status_val = "SUCCESS" if res.get("ok") else "ERROR"
                    self.telegram.send_message(cb_chat_id, reply_text)
            elif is_stopads_cb:
                from app.services.realtime_monitor import stop_all_customer_campaigns
                from app.services.task_dispatcher import get_verified_customer

                target_cid = cb_data.split(":", 1)[1].strip()
                verified_cust = (
                    get_verified_customer(session, str(cb_chat_id), cb_from.get("username"))
                    if cb_chat_type == "private"
                    else None
                )
                if verified_cust is None or str(verified_cust.id) != target_cid:
                    reply_text = "⛔ Chỉ chính chủ tài khoản tại chat riêng mới có thể xác nhận tắt quảng cáo."
                    self.telegram.send_message(cb_chat_id, reply_text)
                    status_val = "REJECTED"
                elif cb_data.startswith("stopads_cancel:"):
                    reply_text = "✅ Đã hủy thao tác tắt toàn bộ quảng cáo."
                    self.telegram.send_message(cb_chat_id, reply_text)
                    status_val = "SUCCESS"
                else:
                    self._bind_meta(session)
                    res = stop_all_customer_campaigns(
                        session,
                        verified_cust,
                        self.meta,
                        notifier=self.telegram,
                        actor=f"tg_cust:{cb_username}",
                    )
                    reply_text = res["message"]
                    status_val = "SUCCESS" if res.get("ok") else "ERROR"
                    self.telegram.send_message(cb_chat_id, reply_text)
            else:
                is_staff, is_admin, staff_customer_ids = self._staff_actor_context(session, cb_chat, cb_from)
                if not is_staff and not is_admin:
                    reply_text = "⛔ Bạn không có quyền sử dụng menu nhân viên."
                    self.telegram.send_message(cb_chat_id, reply_text)
                    status_val = "REJECTED"
                elif is_admin and cb_data == "staff:menu":
                    reply_text, markup = self._admin_menu_message(), _ADMIN_MENU_MARKUP
                    self.telegram.send_message(cb_chat_id, reply_text, reply_markup=markup)
                    status_val = "SUCCESS"
                else:
                    reply_text, markup = self._handle_staff_callback(session, cb_data, staff_customer_ids)
                    self.telegram.send_message(cb_chat_id, reply_text, reply_markup=markup)
                    status_val = "SUCCESS"
            try:
                session.add(
                    TelegramActivityLog(
                        update_id=update_id,
                        chat_id=str(cb_chat_id),
                        username=cb_username,
                        command=cb_data[:255],
                        response_summary=reply_text[:250],
                        status=status_val,
                    )
                )
                session.commit()
            except Exception:
                session.rollback()
            return {
                "status": "rejected" if status_val == "REJECTED" else "processed",
                "chat_id": cb_chat_id,
                "text": reply_text,
            }

        message = update.get("message") or update.get("edited_message")
        if not message:
            return None

        chat = message.get("chat", {})
        chat_id = chat.get("id")
        has_photo = bool(message.get("photo"))
        doc = message.get("document") or {}
        is_doc_image = bool(doc.get("file_id") and str(doc.get("mime_type") or "").startswith("image/"))
        text = (message.get("text") or message.get("caption") or "").strip()
        from_user = message.get("from", {})
        username = from_user.get("username") or from_user.get("first_name") or str(chat_id)

        if not chat_id or (not text and not has_photo and not is_doc_image):
            return None

        update_id = str(update.get("update_id")) if update.get("update_id") is not None else None
        if update_id and session.scalar(
            select(TelegramActivityLog.id).where(TelegramActivityLog.update_id == update_id)
        ):
            return {"status": "duplicate", "chat_id": chat_id}

        if telegram_delivery_paused(session):
            return self._record_paused_update(session, message, update_id)

        if text and text.split()[0].lower().split("@")[0] == "/sync_group":
            if chat.get("type") in {"group", "supergroup"}:
                status = sync_group_command(session, self.telegram, message)
                if status != "ignored":
                    session.add(TelegramActivityLog(
                        update_id=update_id, chat_id=str(chat_id), username=username,
                        command=text[:255], response_summary=status, status="SUCCESS",
                    ))
                    session.commit()
                return {"status": status, "chat_id": chat_id}
            if is_admin_or_staff(session, self.telegram, str(from_user.get("id") or "")):
                notice = "ℹ️ Lệnh <code>/sync_group</code> chỉ dùng bên trong nhóm Telegram."
                self.telegram.send_message(chat_id, notice)
                return {"status": "processed", "chat_id": chat_id, "text": notice}

        if update.get("message") and text and text.split()[0].lower().split("@")[0] == "/done_sheet":
            from app.services import telegram_daily_report_actions
            done_result = telegram_daily_report_actions.handle_done_command(session, message, update_id, self.telegram, self._defer)
            if done_result is not None:  # None: không phải nhóm nhân viên/Admin → bot xử lý như trước, không lên tiếng thêm
                return done_result

        if chat.get("type") in {"group", "supergroup"}:
            from app.services.telegram_bm_shares import receive
            proposal_result = receive(session, message, update.get("update_id"), self.telegram)
            if proposal_result is not None:
                return proposal_result

        # 1. Kiểm tra Whitelist Security Gate & Admin Policy trên BM/Khóa TK
        ADMIN_COMMANDS = {"/khoatkn", "/khoatk", "/set_bm", "/setbm", "/bm_pref", "/broadcast", "/kiemtranhom", "/next_remind", "/unsynced"}
        cmd_first = text.split()[0].lower().split("@")[0] if text else ""

        if cmd_first == "/menu":
            menu_result = self._open_menu(session, chat, from_user)
            if menu_result == "as_start":  # khách ở chat riêng: /menu giống /start
                text = cmd_first = "/start"
            elif menu_result is not None:
                return menu_result

        # Lệnh công khai (/myid): chỉ hoạt động ở chat riêng; bỏ qua hoàn toàn trong group/supergroup.
        chat_type = (chat.get("type") or "").strip().lower()
        if chat_type == "private" and text.lower().split() == ["/start", "sync"]:  # deep link trong tin nhắc
            cmd_first = "/myid"
        if cmd_first in PUBLIC_COMMANDS:
            if chat_type in ("group", "supergroup"):
                return None
            pub_role = self._public_role(session, chat, from_user)
            deny_pub = self._check_role_permission(session, pub_role, "cmd_myid_private")
            if deny_pub:
                self.telegram.send_message(chat_id, deny_pub)
                return {"status": "rejected", "chat_id": chat_id, "reason": "permission_denied", "text": deny_pub}
            reply_text = self._format_myid_reply(chat_id, from_user)
            self.telegram.send_message(
                chat_id, reply_text, reply_markup=SYNC_MARKUP if pub_role == "customer_guest" else None
            )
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

        is_staff, is_admin, staff_customer_ids = self._staff_actor_context(session, chat, from_user)
        private_sender = chat.get("type") == "private" and from_user.get("id") == chat_id
        linked_customer = (
            None
            if is_admin
            else (
                get_verified_customer(session, str(chat_id), from_user.get("username"))
                if private_sender
                else None
            )
        )

        actor_role = (
            "admin"
            if is_admin
            else ("staff" if is_staff else ("customer_linked" if linked_customer is not None else "customer_guest"))
        )

        # Xử lý Group của Team / Khách hàng trước khi kiểm tra private customer:
        # 1) Leader Team gửi ảnh bill hoặc TXID TRC20 -> tạo TopupSubmission PENDING + forward Admin duyệt
        # 2) Tin thường trong Group -> chỉ ghi Hộp thư /dashboard, không chuyển tiếp Telegram.
        if chat_type in ("group", "supergroup"):
            group_res = self._handle_group_message(
                session=session,
                message=message,
                chat_id=chat_id,
                from_user=from_user,
                username=username,
                text=text,
                has_photo=has_photo,
                is_doc_image=is_doc_image,
                doc=doc,
                is_admin=is_admin,
                update_id=update_id,
            )
            if group_res is not None:
                return group_res
            # D-081 — IM LẶNG TUYỆT ĐỐI trong nhóm với mọi tin nhắn văn bản/media thông thường
            # (KHÔNG phải lệnh "/..."), áp dụng cho MỌI vai trò (Admin/Staff/Khách), kể cả reply/mention.
            # Không gọi AI Copilot, không gửi tin trả lời. Quan sát thụ động đã chạy ở các bước trên.
            # Trước đây chỉ im lặng với khách; Staff/Admin bị rơi xuống nhánh AI Copilot -> spam 429 + lộ nội bộ.
            if not (text or "").startswith("/"):
                return {"status": "ignored_group_message", "chat_id": chat_id}
            # Lệnh "/..." trong nhóm: chỉ Admin/Staff mới được xử lý tiếp (theo chế độ nhóm, ẩn lệnh Admin).
            if not is_staff and not is_admin:
                return {"status": "rejected", "chat_id": chat_id, "reason": "unauthorized"}

        # D-103: tin thường của khách ở chat riêng (text/ảnh/tệp) LUÔN được lưu + đẩy SSE /inbox ngay, rồi mới tới
        # phản hồi cố định/chuyển tiếp (chạy nền sau webhook). Không bao giờ gọi AI trả lời khách.
        if not is_staff and not is_admin and not text.startswith("/") and not is_setcamp and chat_type == "private":
            self._record_inbound_message(session, chat_id, from_user, linked_customer, text, message)
            # Chưa liên kết / chưa bật allow_bot_inbox: im lặng (không trả Chat ID, không từ chối). Tin đã lưu + đã đẩy SSE
            # để nhân viên nói chuyện trực tiếp ở /inbox; chỉ lệnh "/" có sẵn (vd /myid) mới được bot trả lời.
            if linked_customer is None or not bool(getattr(linked_customer, "allow_bot_inbox", False)):
                return {"status": "recorded", "chat_id": chat_id, "tier": "inbox_silent"}

            deny_inbox = self._check_role_permission(session, actor_role, "inbound_inbox")
            if deny_inbox:
                return {"status": "recorded", "chat_id": chat_id, "tier": "inbox_silent"}
            # Tầng 3: chuyển tiếp thông báo cho Admin/Nhân viên phụ trách (HTTP chậm) -> xếp hàng chạy nền
            customer_id, tg_text = linked_customer.id, text

            def _forward(db: Session, _chat=chat_id, _user=dict(from_user), _cid=customer_id, _text=tg_text) -> None:
                self._forward_inbound_message(db, _chat, _user, db.get(Customer, _cid), _text)

            self._defer(_forward)
            # Chỉ 4 loại việc có sẵn (thêm mail BM, thêm TKQC, tất toán, nạp) đi tiếp tới bộ điều phối cố định.
            from app.services.task_dispatcher import classify_client_message
            if not text or classify_client_message(text)[0] not in ("ADD_MAIL_TO_BM", "ADD_AD_ACCOUNT", "SETTLE_DEBT", "TOPUP_BUDGET"):
                return {"status": "recorded", "chat_id": chat_id, "tier": "inbox"}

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

        if not is_setcamp and cmd_first != "/ext" and not is_staff and linked_customer is None:
            if cmd_first == "/start":
                deny_start = self._check_role_permission(session, actor_role, "cmd_start_menu")
                if deny_start:
                    self.telegram.send_message(chat_id, deny_start)
                    return {"status": "rejected", "chat_id": chat_id, "reason": "permission_denied", "text": deny_start}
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

        # Lệnh /ext -> Tải Extension & Lấy Key cá nhân
        if cmd_first == "/ext":
            ext_status, ext_text = self._handle_ext_command(
                session,
                chat_id,
                chat,
                from_user,
                is_private=(chat_type == "private"),
            )
            return {
                "status": "processed" if ext_status == "SUCCESS" else "rejected",
                "chat_id": chat_id,
                "text": ext_text,
            }

        # Lệnh /nap ở chat riêng -> gửi thông tin chuyển khoản + VietQR
        if cmd_first == "/nap" and chat_type == "private":
            deny_nap = self._check_role_permission(session, actor_role, "cmd_nap")
            if deny_nap:
                self.telegram.send_message(chat_id, deny_nap)
                return {"status": "rejected", "chat_id": chat_id, "reason": "permission_denied", "text": deny_nap}
            if linked_customer is None and not is_admin:
                reject_msg = "⛔ Vui lòng liên kết tài khoản khách hàng trước khi dùng lệnh /nap."
                self.telegram.send_message(chat_id, reject_msg, reply_markup=_MYID_REPLY_MARKUP)
                return {"status": "rejected", "chat_id": chat_id, "reason": "customer_not_linked", "text": reject_msg}
            nap_text = self._send_nap_info(
                session,
                chat_id,
                linked_customer,
                reply_markup=_CUSTOMER_MENU_MARKUP if linked_customer is not None else None,
            )
            return {"status": "processed", "chat_id": chat_id, "text": nap_text}

        # Lệnh khẩn cấp /stopads hoặc nút "🛑 Tắt toàn bộ quảng cáo" (chỉ chat riêng khách hàng)
        if cmd_first == "/stopads" or text.strip() == "🛑 Tắt toàn bộ quảng cáo":
            deny_stop = self._check_role_permission(session, actor_role, "cmd_stopads")
            if deny_stop:
                self.telegram.send_message(chat_id, deny_stop)
                return {"status": "rejected", "chat_id": chat_id, "reason": "permission_denied", "text": deny_stop}
            if chat_type != "private" or linked_customer is None:
                reject_msg = "⛔ Vui lòng nhắn riêng (private) từ tài khoản Telegram đã liên kết để dùng lệnh tắt quảng cáo."
                self.telegram.send_message(chat_id, reject_msg)
                return {"status": "rejected", "chat_id": chat_id, "reason": "private_customer_only", "text": reject_msg}
            from sqlalchemy import func
            from app.models.campaign import Campaign

            active_count = session.scalar(
                select(func.count(Campaign.id)).where(
                    Campaign.customer_id == linked_customer.id,
                    Campaign.meta_status == "ACTIVE",
                )
            ) or 0
            if active_count == 0:
                reply_msg = "ℹ️ Hiện không có chiến dịch nào đang chạy (ACTIVE) để tắt."
                self.telegram.send_message(chat_id, reply_msg)
                return {"status": "processed", "chat_id": chat_id, "text": reply_msg}

            confirm_msg = (
                f"⚠️ <b>XÁC NHẬN TẮT KHẨN CẤP QUẢNG CÁO</b>\n\n"
                f"• Khách hàng: <b>{html.escape(linked_customer.name)}</b>\n"
                f"• Số chiến dịch đang chạy (ACTIVE): <b>{active_count}</b>\n\n"
                f"Bạn có chắc chắn muốn chuyển toàn bộ <b>{active_count}</b> chiến dịch này sang <b>PAUSED</b>?"
            )
            markup = {
                "inline_keyboard": [
                    [
                        {
                            "text": "⚠️ Xác nhận TẮT TẤT CẢ",
                            "callback_data": f"stopads_confirm:{linked_customer.id}",
                        },
                        {
                            "text": "❌ Hủy bỏ",
                            "callback_data": f"stopads_cancel:{linked_customer.id}",
                        },
                    ]
                ]
            }
            self.telegram.send_message(chat_id, confirm_msg, reply_markup=markup)
            try:
                session.add(
                    TelegramActivityLog(
                        update_id=update_id,
                        chat_id=str(chat_id),
                        username=username,
                        command=text[:255],
                        response_summary=confirm_msg[:250],
                        status="SUCCESS",
                    )
                )
                session.commit()
            except Exception:
                session.rollback()
            return {"status": "processed", "chat_id": chat_id, "text": confirm_msg}

        # Nhân viên không phải Admin bị cấm xem quỹ công ty (Binance/PingPong/TRON)
        if is_staff and not is_admin and cmd_first in TREASURY_COMMANDS:
            reject_msg = "⛔ Nhân viên không có quyền xem quỹ Binance / PingPong / TRON của công ty."
            self.telegram.send_message(chat_id, reject_msg)
            try:
                session.add(
                    TelegramActivityLog(
                        update_id=update_id,
                        chat_id=str(chat_id),
                        username=username,
                        command=text[:255],
                        response_summary=reject_msg[:250],
                        status="REJECTED",
                    )
                )
                session.commit()
            except Exception:
                session.rollback()
            return {"status": "rejected", "chat_id": chat_id, "reason": "admin_only"}

        # Kiểm tra Ma trận Quyền theo vai trò cho các lệnh /start, /menu, /balance, /accounts
        perm_key_for_cmd: Optional[str] = None
        if cmd_first in ("/start", "/menu", "/help"):
            perm_key_for_cmd = "cmd_start_menu"
        elif cmd_first == "/balance":
            perm_key_for_cmd = "cmd_balance"
        elif account_list_command:
            perm_key_for_cmd = "cmd_accounts"
        if perm_key_for_cmd is not None:
            deny_cmd = self._check_role_permission(session, actor_role, perm_key_for_cmd)
            if deny_cmd:
                self.telegram.send_message(chat_id, deny_cmd)
                return {"status": "rejected", "chat_id": chat_id, "reason": "permission_denied", "text": deny_cmd}

        # 2. Điều phối lệnh Bot hoặc Tự động phân loại tác vụ khách hàng
        sender_name = from_user.get("first_name") or username
        verified_username = from_user.get("username") if linked_customer is not None else None

        # D-103: lệnh /ai chỉ dành cho Admin đã xác thực ở chat riêng; ngoài ra im lặng, không gọi AI.
        if cmd_first in ("/ai", "/copilot", "/hoi") and not (is_admin and chat_type == "private"):
            return {"status": "ignored", "chat_id": chat_id, "reason": "ai_admin_private_only"}
        reply_text = ""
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
        elif is_admin and cmd_first == "/kiemtranhom":
            from app.services.telegram_group_watch import format_check_summary, run_group_watch

            reply_text = format_check_summary(run_group_watch(session, connector=self.telegram))
        elif is_admin and cmd_first == "/next_remind":
            reply_text = f"ℹ️ {remind_next(session, self.telegram, manual=True)}"
        elif is_admin and cmd_first == "/unsynced":
            reply_text = format_unsynced(session, self.telegram)
        elif is_admin and cmd_first in ("/start", "/menu"):
            reply_text = self._admin_menu_message()
        elif is_staff and cmd_first in ("/start", "/menu"):
            reply_text = self._staff_menu_message()
        elif text.startswith("/"):
            reply_text = self.dispatch_command(
                session,
                text,
                actor=f"tg_{username}",
                chat_id=str(chat_id),
                username=verified_username,
                customer=customer_scope,
                allowed_customer_ids=staff_customer_ids if is_staff else None,
            )
        else:
            # D-103: AI Copilot chỉ trả lời Admin đã xác thực nhắn riêng 1-1. Mọi tin tự do khác KHÔNG có AI.
            if is_admin and chat_type == "private":
                from app.services.ai.orchestrator import AIOrchestrator
                ai_res = AIOrchestrator().process_chat(
                    db=session,
                    message=text,
                    role="staff",
                    staff_username=username,
                    telegram_chat_id=str(chat_id),
                    allowed_customer_ids=staff_customer_ids,
                )
                reply_text = ai_res.get("reply") or ""
            elif linked_customer is not None and chat_type == "private" and text:
                from app.services.task_dispatcher import classify_client_message, dispatch_client_message
                task_type, _, _ = classify_client_message(text)
                if task_type in ("ADD_MAIL_TO_BM", "ADD_AD_ACCOUNT", "SETTLE_DEBT", "TOPUP_BUDGET"):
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
                return self._send_account_page(
                    session,
                    update_id,
                    chat_id,
                    username,
                    text,
                    reply_text,
                    reply_markup=_CUSTOMER_MENU_MARKUP if (customer_scope is not None and cmd_first == "/accounts") else None,
                )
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
                markup = None
                if is_staff and cmd_first in ("/start", "/menu"):
                    markup = _ADMIN_MENU_MARKUP if is_admin else _STAFF_MENU_MARKUP
                elif customer_scope is not None and cmd_first in ("/start", "/help", "/balance", "/accounts"):
                    markup = _CUSTOMER_MENU_MARKUP
                elif not is_staff and cmd_first == "/start":
                    markup = _MYID_REPLY_MARKUP
                self.telegram.send_message(chat_id, reply_text, reply_markup=markup)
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
                           command: str, reply: str, *, rejected: bool = False,
                           reply_markup: Optional[dict[str, Any]] = None) -> dict[str, Any]:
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
            if reply_markup is not None:
                self.telegram.send_message(chat_id, reply, reply_markup=reply_markup)
            else:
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
        allowed_customer_ids: Optional[list[int]] = None,
    ) -> str:
        """Phân tích cú pháp và thực thi lệnh bằng Tiếng Việt.

        ``customer`` khác None = người gửi là khách hàng: chỉ thấy dữ liệu của chính họ và nhận lỗi chung chung.
        ``allowed_customer_ids`` khác None = nhân viên bị giới hạn phạm vi khách hàng.
        """
        cmd_line = command_line.strip()
        if not cmd_line:
            return ""
        parts = cmd_line.split()
        cmd = parts[0].lower().split("@", 1)[0]
        args = parts[1:]

        try:
            if cmd == "/menu":
                return self._staff_menu_message()
            elif cmd in ("/start", "/help", "tro-giup", "help"):
                return self._cmd_help_customer(customer) if customer is not None else self._cmd_help()
            elif cmd == "/myid":
                return self._format_myid_reply(chat_id or "0", {"id": chat_id, "username": username})
            elif cmd == "/khach":
                return self._cmd_khach(session, args, allowed_customer_ids)
            elif cmd in TREASURY_COMMANDS and (customer is not None or allowed_customer_ids is not None):
                return "⛔ Bạn không có quyền xem quỹ Binance / PingPong / TRON của công ty."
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
            elif cmd == "/balance":
                if customer is not None:
                    return self._customer_balance_text(session, customer)
                return self._cmd_accounts(
                    session,
                    None,
                    1,
                    allowed_customer_ids=allowed_customer_ids,
                )
            elif cmd in ACCOUNT_LIST_COMMANDS:
                if args and (len(args) != 1 or not re.fullmatch(r"[1-9][0-9]{0,5}", args[0])):
                    return "Cú pháp: <code>/tk</code> hoặc <code>/tk 2</code> để xem trang 2."
                return self._cmd_accounts(
                    session,
                    customer,
                    int(args[0]) if args else 1,
                    allowed_customer_ids=allowed_customer_ids,
                )
            elif cmd in ("/baocao", "/report"):
                return self._cmd_report(
                    args,
                    session,
                    customer,
                    allowed_customer_ids=allowed_customer_ids,
                )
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
                    role="customer" if customer is not None else "staff",
                    telegram_chat_id=chat_id,
                    telegram_username=username,
                    allowed_customer_ids=allowed_customer_ids,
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
            "Các lệnh hỗ trợ khách hàng:\n"
            "• <code>/start</code>: Xem hướng dẫn kết nối &amp; menu nút bấm.\n"
            "• <code>/myid</code>: Lấy Chat ID và Username Telegram của bạn.\n"
            "• <code>/balance</code>: Kiểm tra ngân sách còn lại &amp; ngày cập nhật Google Sheet.\n"
            "• <code>/accounts</code> (hoặc <code>/tk</code>): Xem tài khoản quảng cáo đang LIVE được gán cho bạn.\n"
            "• <code>/baocao</code>: Báo cáo hiệu suất chiến dịch.\n\n"
            "Chạm trực tiếp các nút bên dưới để thao tác nhanh!"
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

    def _account_rows(
        self,
        session: Session,
        customer: Customer | None,
        allowed_customer_ids: Optional[list[int]] = None,
    ) -> list[dict[str, Any]]:
        """Đọc ảnh đồng bộ, thêm phân công từ hệ cũ khi trả lời khách hàng hoặc nhân viên theo phạm vi."""
        from app.models.ad_account import AdAccount, AdAccountAssignment

        rows: dict[str, dict[str, Any]] = {}
        query = select(SyncedAdAccount).order_by(SyncedAdAccount.name, SyncedAdAccount.act_id)
        if customer is not None:
            query = query.where(customer_account_filter([customer.id]))
        elif allowed_customer_ids is not None:
            if not allowed_customer_ids:
                return []
            query = query.where(customer_account_filter(allowed_customer_ids))
        for acc in session.scalars(query):
            act = str(acc.act_id).removeprefix("act_")
            if not act.isdecimal():
                continue
            rows[act] = {
                "act_id": act, "name": acc.name, "currency": acc.currency, "status": acc.account_status,
                "spent": acc.amount_spent or acc.total_spend, "debt": acc.balance,
                "as_of": acc.last_scanned_at or acc.updated_at,
            }
            if uses_campaign_spend(session, acc) and (customer is not None or allowed_customer_ids is not None):
                amounts = scoped_month_spend(session, acc, [customer.id] if customer else allowed_customer_ids)
                rows[act].update(spent=amounts.get(acc.currency, Decimal("0")) if amounts is not None else None,
                                 debt=None, shared_account=True)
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

    def _customer_balance_text(self, session: Session, customer: Customer) -> str:
        """Đọc số dư còn lại & ngày cập nhật chi tiêu mới nhất trên Google Sheet snapshot của khách."""
        from zoneinfo import ZoneInfo
        from app.connectors.sheets import SheetsAPIError, SheetsAuthError
        from app.models.sheet_reports import SheetReportCustomerLink
        from app.services.customer_sheets import read_customer_direct_sheet_tab
        from app.services.daily_customer_report import _fmt_vnd, _resolve_current_source
        from app.services.sheet_report_store import latest_snapshot

        vn_tz = ZoneInfo("Asia/Ho_Chi_Minh")
        now_vn = __import__("datetime").datetime.now(vn_tz)
        period = now_vn.strftime("%Y-%m")
        direct_url_raw = (customer.public_sheet_url or customer.sheet_url or "").strip()

        tab: Optional[dict[str, Any]] = None
        read_at = None
        sheet_view_url: Optional[str] = (customer.public_sheet_url or "").strip() or None

        # Ưu tiên 1: Đọc trực tiếp từ link Sheet Team/Khách (public_sheet_url hoặc sheet_url riêng)
        if direct_url_raw:
            try:
                direct_res = read_customer_direct_sheet_tab(customer, period=period)
                tab = direct_res.get("tab")
                read_at = direct_res.get("read_at")
                sheet_view_url = (customer.public_sheet_url or direct_res.get("public_sheet_url") or "").strip() or None
            except SheetsAuthError as exc:
                return (
                    f"⚠️ Không có quyền đọc Google Sheet của <b>{html.escape(customer.name)}</b> ({html.escape(str(exc))}).\n"
                    "Vui lòng share quyền <b>Xem</b> file Google Sheet này cho email Service Account trong Cài đặt → Tích hợp."
                )
            except (SheetsAPIError, ValueError) as exc:
                return (
                    f"⚠️ Không đọc được dữ liệu Google Sheet của <b>{html.escape(customer.name)}</b>: "
                    f"{html.escape(str(exc))}"
                )
        else:
            # Ưu tiên 2: Đọc từ snapshot SheetReportSource nội bộ (KHÔNG lộ link Sheet Nội bộ cho khách)
            source = _resolve_current_source(session, period)
            if source is None:
                return "ℹ️ Chưa có nguồn bảng Google Sheet nào được cấu hình cho kỳ hiện tại."

            snapshot = latest_snapshot(session, source.id)
            link = session.scalar(
                select(SheetReportCustomerLink).where(
                    SheetReportCustomerLink.source_id == source.id,
                    SheetReportCustomerLink.customer_id == customer.id,
                    SheetReportCustomerLink.active.is_(True),
                )
            )
            if not snapshot or not link:
                return (
                    f"ℹ️ Khách hàng <b>{html.escape(customer.name)}</b> chưa được liên kết tab trên Google Sheet kỳ này."
                )

            tabs = snapshot.report.get("customers") or []
            tab = next((t for t in tabs if t.get("sheet_id") == link.sheet_id), None)
            read_at = snapshot.read_at

        totals = (tab or {}).get("tab_source_totals") or {}
        month_spend = _fmt_vnd((totals.get("spend_vnd") or {}).get("value")) or "Chưa có số liệu"
        month_balance = _fmt_vnd((totals.get("current_balance") or {}).get("value")) or "Chưa có số liệu"

        daily_rows = (tab or {}).get("daily") or []
        latest_day = max((d.get("business_date") for d in daily_rows if d.get("business_date")), default=None)
        if read_at is None:
            read_at = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
        if read_at.tzinfo is None:
            read_at = read_at.replace(tzinfo=__import__("datetime").timezone.utc)
        read_stamp = read_at.astimezone(vn_tz).strftime("%H:%M %d/%m/%Y")

        lines = [
            f"💰 <b>NGÂN SÁCH KHÁCH HÀNG: {html.escape(customer.name)}</b>\n",
            f"• Số dư còn lại: <b>{html.escape(month_balance)}</b>",
            f"• Chi tiêu tháng này: <b>{html.escape(month_spend)}</b>",
            f"• Cập nhật Sheet mới nhất: <b>{read_stamp}</b>",
        ]
        if latest_day:
            lines.append(f"• Ngày chi tiêu gần nhất trên Sheet: <b>{html.escape(str(latest_day))}</b>")
        if sheet_view_url:
            lines.append(f'• 🔗 Link bảng sheet: <a href="{html.escape(sheet_view_url, quote=True)}">Mở Google Sheet</a>')
        else:
            lines.append("• 🔗 Link bảng sheet: Chưa gắn link bảng công khai")
        return "\n".join(lines)

    def _customer_accounts_text(self, session: Session, customer: Customer, page: int) -> str:
        rows = self._account_rows(session, customer)
        if not rows:
            return "ℹ️ Chưa có tài khoản quảng cáo nào được gán cho bạn. Vui lòng liên hệ nhân viên."
        if page > 1 or len(rows) > ACCOUNTS_PER_PAGE:
            return self._format_saved_accounts(rows, "TÀI KHOẢN QUẢNG CÁO CỦA BẠN", page)
        live_rows = [r for r in rows if r.get("status") == 1]
        lines = [
            f"📊 <b>TÀI KHOẢN QUẢNG CÁO CỦA BẠN</b>\n",
            f"• Tổng tài khoản được gán: <b>{len(rows)}</b>",
            f"• Số tài khoản đang LIVE: <b>{len(live_rows)}</b>\n",
        ]
        if not live_rows:
            lines.append("⚠️ Hiện chưa có tài khoản nào ở trạng thái LIVE.")
            return "\n".join(lines)
        for acc in live_rows:
            lines.append(f"🟢 <b>{self._account_name(acc.get('name'))}</b> (<code>{html.escape(str(acc['act_id']).removeprefix('act_'))}</code>)")
        return "\n".join(lines)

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
                f"{emoji} <b>{self._account_name(row['name'])}</b> (<code>{html.escape(str(row['act_id']).removeprefix('act_'))}</code>)\n"
                f"   • Trạng thái: {label}\n"
                f"   • {'Chi tiêu tháng (phần được gán)' if row.get('shared_account') else 'Đã chi tiêu'}: {self._fmt_money(row['spent'], row['currency'])} | "
                f"Dư nợ cước: {self._fmt_money(row['debt'], row['currency'])}\n"
            )
            if row["as_of"] is not None and (newest is None or row["as_of"] > newest):
                newest = row["as_of"]
        if newest is not None:
            from zoneinfo import ZoneInfo

            stamp = newest.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%H:%M %d/%m/%Y")
            lines.append(f"🕒 <i>Lần cập nhật mới nhất: {stamp}</i>")
        return "\n".join(line for line in [*lines, footer] if line)

    def _cmd_accounts(
        self,
        session: Session | None = None,
        customer: Customer | None = None,
        page: int = 1,
        allowed_customer_ids: Optional[list[int]] = None,
    ) -> str:
        if customer is not None and session is not None:
            return self._customer_accounts_text(session, customer, page)
        if allowed_customer_ids is not None:
            if not allowed_customer_ids:
                return _NO_SCOPE_MSG
            if session is not None:
                saved = self._account_rows(session, None, allowed_customer_ids)
                if not saved:
                    return "ℹ️ Chưa có tài khoản quảng cáo nào thuộc khách hàng bạn phụ trách."
                return self._format_saved_accounts(saved, "TÀI KHOẢN QUẢNG CÁO TRONG PHẠM VI", page)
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
            plain_id = str(act_id).removeprefix("act_")
            name = acc.get("name") or plain_id
            curr = acc.get("currency", "USD")

            try:
                health = self.meta.get_ad_account_billing_health(act_id)
            except MetaAPIError as exc:
                self._log_meta_read_error("thông tin TKQC", act_id, exc)
                lines.append(f"• <b>{self._account_name(name)}</b> (<code>{html.escape(plain_id)}</code>): Chưa đọc được trạng thái và số liệu.")
                continue
            status_label = health.get("account_status_label", "Hoạt động")
            status_emoji = "🟢" if health.get("account_status") == 1 else "🔴"
            spent = self._fmt_money(health.get("amount_spent"), curr)
            balance = self._fmt_money(health.get("balance"), curr)

            lines.append(
                f"{status_emoji} <b>{self._account_name(name)}</b> (<code>{html.escape(plain_id)}</code>)\n"
                f"   • Trạng thái: {status_label}\n"
                f"   • Đã chi tiêu: {spent} | Nợ cước: {balance}\n"
            )

        return "\n".join(line for line in [*lines, footer] if line)

    @staticmethod
    def _log_meta_read_error(action: str, act_id: str | None, exc: MetaAPIError) -> None:
        logger.warning("Telegram không đọc được %s từ Meta: account=%s HTTP=%s code=%s",
                       action, act_id, exc.status_code, exc.error_code)

    def _cmd_report(
        self,
        args: list[str],
        session: Session | None = None,
        customer: Customer | None = None,
        allowed_customer_ids: Optional[list[int]] = None,
    ) -> str:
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
        elif allowed_customer_ids is not None:
            if not allowed_customer_ids:
                return _NO_SCOPE_MSG
            if session is not None:
                allowed = {
                    f"act_{row['act_id']}"
                    for row in self._account_rows(session, None, allowed_customer_ids)
                }
            if account_id and account_id not in allowed:
                return "⛔ Tài khoản này không thuộc phạm vi khách hàng bạn phụ trách."
            if not allowed:
                return "ℹ️ Chưa có tài khoản quảng cáo nào thuộc khách hàng bạn phụ trách để lập báo cáo."
        if session is not None:
            self._bind_meta(session)
        unavailable = self._meta_unavailable(customer)
        requested = [account_id] if account_id else list(allowed)
        all_shared = bool(session is not None and requested) and all(
            (acc := session.scalar(select(SyncedAdAccount).where(SyncedAdAccount.act_id == act.removeprefix("act_")))) is not None
            and uses_campaign_spend(session, acc) for act in requested)
        if unavailable and not all_shared:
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
        allocated_accounts = 0

        from app.services.meta_account_policy import validate_account_policy

        for act_id in target_accounts:
            safe_id = html.escape(str(act_id).removeprefix("act_"))
            synced = session.scalar(select(SyncedAdAccount).where(SyncedAdAccount.act_id == str(act_id).removeprefix("act_"))) if session is not None else None
            if synced is not None and uses_campaign_spend(session, synced):
                from datetime import datetime, timedelta
                from zoneinfo import ZoneInfo
                day = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
                end = day - timedelta(days=1) if preset == "yesterday" else day
                start = day.replace(day=1) if preset == "this_month" else (day - timedelta(days=6) if preset == "last_7d" else end)
                owners = member_ids(synced) & ({customer.id} if customer else set(allowed_customer_ids) if allowed_customer_ids is not None else member_ids(synced))
                totals = {}
                complete = True
                for cid in owners:
                    split = customer_campaign_spend(session, synced, cid, start, end)
                    complete &= split.complete and not split.unassigned
                    for cur, amount in split.by_currency.items():
                        totals[cur] = totals.get(cur, Decimal("0")) + amount
                text = " · ".join(self._fmt_money(amount, cur) for cur, amount in sorted(totals.items())) or "0"
                blocks.append(f"• <code>{safe_id}</code>: Chi tiêu Campaign thuộc phạm vi: <b>{text}</b>" if complete else f"• <code>{safe_id}</code>: Chưa đủ dữ liệu Campaign theo ngày; cần đồng bộ.")
                if complete:
                    allocated_accounts += 1
                    accounts_with_rows += 1
                    for cur, amount in totals.items():
                        spend_by_currency[cur] = spend_by_currency.get(cur, Decimal("0")) + amount
                else:
                    unavailable_accounts += 1
                continue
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
            )
            if accounts_with_rows > allocated_accounts:
                blocks.append(f"• Lượt click: <b>{total_clicks:,}</b> | Hiển thị: <b>{total_impressions:,}</b>\n"
                              f"• Chuyển đổi: <b>{total_conv:,}</b> | Tin nhắn: <b>{total_msgs:,}</b>")
                if allocated_accounts:
                    blocks.append("<i>Chỉ số hiệu suất chỉ gồm TKQC có báo cáo hiệu suất; TKQC chạy chung chỉ cung cấp chi tiêu đã phân bổ.</i>")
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
