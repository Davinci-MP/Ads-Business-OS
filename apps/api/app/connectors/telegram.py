"""Telegram Bot connector — thông báo & điều khiển quản trị (S4 & Controlled Agent).

Chuẩn: Bot API chính thức (`https://api.telegram.org/bot<token>/sendMessage`).
- Token/chat id từ biến môi trường (`ADSOS_TELEGRAM_BOT_TOKEN`,
  `ADSOS_TELEGRAM_ADMIN_CHAT_ID`, `ADSOS_TELEGRAM_ALLOWED_CHAT_IDS`); KHÔNG hardcode, KHÔNG log token.
- Phân quyền whitelist chặt chẽ: Chỉ các Chat ID nằm trong danh sách cho phép mới được tương tác.
- Chưa có token → mode mock (buffer in-memory) phục vụ kiểm thử.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Optional

import httpx
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings

logger = logging.getLogger(__name__)

BOT_TOKEN_ENV = "ADSOS_TELEGRAM_BOT_TOKEN"
ADMIN_CHAT_ENV = "ADSOS_TELEGRAM_ADMIN_CHAT_ID"
ALLOWED_CHATS_ENV = "ADSOS_TELEGRAM_ALLOWED_CHAT_IDS"


# Phải khai tường minh: mặc định Telegram KHÔNG gửi chat_member.
ALLOWED_UPDATES = ["message", "edited_message", "callback_query", "my_chat_member", "chat_member"]


class TelegramAPIError(Exception):
    """description: mô tả công khai của Telegram (vd "Forbidden: bot can't initiate conversation..."), không chứa token."""

    def __init__(self, message: str = "", description: Optional[str] = None) -> None:
        super().__init__(message)
        self.description = description


def _api_description(response: Any) -> Optional[str]:
    try:
        text = (response.json() or {}).get("description")
    except (ValueError, AttributeError):
        return None
    return str(text)[:200] if text else None


class TelegramDeliveryPaused(TelegramAPIError):
    pass


def _display_account_ids(text: str) -> str:
    return re.sub(r"\bact_(\d+)\b", r"\1", text)


class TelegramBotConnector:
    def __init__(
        self,
        bot_token: Optional[str] = None,
        admin_chat_id: Optional[str] = None,
        allowed_chat_ids: Optional[list[str]] = None,
        timeout: float = 30.0,
        use_mock: Optional[bool] = None,
    ) -> None:
        self.admin_chat_id = admin_chat_id or settings.telegram_admin_chat_id or os.environ.get(ADMIN_CHAT_ENV, "")
        self._timeout = timeout
        token = bot_token if bot_token is not None else settings.telegram_bot_token or os.environ.get(BOT_TOKEN_ENV, "")
        self._use_mock = not token if use_mock is None else use_mock

        if allowed_chat_ids is not None:
            self.allowed_chat_ids = set(str(c).strip() for c in allowed_chat_ids if str(c).strip())
        else:
            raw_allowed = settings.telegram_allowed_chat_ids or os.environ.get(ALLOWED_CHATS_ENV, "")
            self.allowed_chat_ids = set(c.strip() for c in raw_allowed.split(",") if c.strip())

        if self.admin_chat_id:
            self.allowed_chat_ids.add(str(self.admin_chat_id).strip())

        if self._use_mock:
            self.sent_messages: list[dict[str, Any]] = []
        else:
            self._token = token
            self.sent_messages = None

    @property
    def mode(self) -> str:
        return "mock" if self._use_mock else "live"

    def __repr__(self) -> str:  # phòng thủ: không lộ token
        return f"TelegramBotConnector(mode={self.mode}, allowed_count={len(self.allowed_chat_ids)})"

    def is_chat_allowed(self, chat_id: Any) -> bool:
        """Kiểm tra chat ID có nằm trong danh sách whitelist được phép truy cập hay không."""
        cid_str = str(chat_id).strip()
        # Nếu chưa cấu hình whitelist nào thì chỉ cho phép admin_chat_id nếu có
        if not self.allowed_chat_ids:
            return cid_str == str(self.admin_chat_id).strip() if self.admin_chat_id else False
        return cid_str in self.allowed_chat_ids

    def send_message(
        self,
        chat_id: Any,
        text: str,
        parse_mode: str = "HTML",
        reply_markup: Optional[dict[str, Any]] = None,
        silent: bool = False,
        reply_to_message_id: Optional[int] = None,
    ) -> dict[str, Any]:
        """Gửi tin nhắn Telegram tới chat_id cụ thể."""
        text = _display_account_ids(text)
        cid_str = str(chat_id).strip()
        if self._use_mock:
            entry: dict[str, Any] = {"chat_id": cid_str, "text": text, "parse_mode": parse_mode}
            if reply_markup is not None:
                entry["reply_markup"] = reply_markup
            if silent:
                entry["disable_notification"] = True
            if reply_to_message_id is not None:
                entry["reply_to_message_id"] = reply_to_message_id
            self.sent_messages.append(entry)
            return {"mode": "mock", "queued": True, "chat_id": cid_str, "message_id": len(self.sent_messages)}

        if not cid_str:
            raise TelegramAPIError("Thiếu chat_id để gửi tin nhắn Telegram")

        from app.db import SessionLocal
        from app.services.app_settings import telegram_delivery_paused

        try:
            with SessionLocal() as session:
                if telegram_delivery_paused(session):
                    raise TelegramDeliveryPaused("Đang tạm ngưng gửi tin nhắn Telegram.")
        except SQLAlchemyError:
            raise TelegramDeliveryPaused("Chưa xác minh được trạng thái gửi Telegram.") from None

        payload: dict[str, Any] = {"chat_id": cid_str, "text": text, "parse_mode": parse_mode}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        if silent:
            payload["disable_notification"] = True
        if reply_to_message_id is not None:
            payload["reply_parameters"] = {"message_id": int(reply_to_message_id), "allow_sending_without_reply": True}

        response = httpx.post(
            f"https://api.telegram.org/bot{self._token}/sendMessage",
            json=payload,
            timeout=self._timeout,
        )
        if response.status_code != 200:
            raise TelegramAPIError(
                f"Telegram API trả lỗi (HTTP {response.status_code}) khi gửi tới chat {cid_str}",
                description=_api_description(response),
            )
        result = {"mode": "live", "queued": False, "chat_id": cid_str}
        try:
            message_id = (response.json().get("result") or {}).get("message_id")
            if message_id is not None:
                result["message_id"] = message_id
        except (ValueError, AttributeError):
            pass
        return result

    def delete_message(self, chat_id: Any, message_id: int) -> bool:
        """Xoá tin bot đã gửi; trả False thay vì raise (tin đã bị xoá hoặc thiếu quyền)."""
        if self._use_mock:
            return True
        try:
            response = httpx.post(
                f"https://api.telegram.org/bot{self._token}/deleteMessage",
                json={"chat_id": str(chat_id), "message_id": message_id},
                timeout=self._timeout,
            )
        except httpx.HTTPError:
            return False
        return response.status_code == 200

    def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        text = _display_account_ids(text)
        if self._use_mock:
            self.sent_messages.append({"chat_id": str(chat_id), "message_id": str(message_id), "text": text,
                                       "method": "editMessageText", "reply_markup": reply_markup})
            return {"mode": "mock"}
        from app.db import SessionLocal
        from app.services.app_settings import telegram_delivery_paused
        try:
            with SessionLocal() as session:
                if telegram_delivery_paused(session):
                    raise TelegramDeliveryPaused("Đang tạm ngưng gửi tin nhắn Telegram.")
        except SQLAlchemyError:
            raise TelegramDeliveryPaused("Chưa xác minh được trạng thái gửi Telegram.") from None
        payload = {"chat_id": str(chat_id), "message_id": message_id, "text": text, "parse_mode": "HTML"}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            response = httpx.post(f"https://api.telegram.org/bot{self._token}/editMessageText", json=payload, timeout=self._timeout)
            body = response.json()
        except (httpx.HTTPError, ValueError):
            raise TelegramAPIError("Telegram chưa xác nhận sửa thẻ duyệt.") from None
        if response.status_code != 200 or body.get("ok") is not True:
            raise TelegramAPIError("Telegram từ chối sửa thẻ duyệt.")
        return {"mode": "live"}

    def edit_message_reply_markup(self, chat_id: Any, message_id: Any, reply_markup: dict[str, Any]) -> None:
        """Chỉ đổi bàn phím nút, giữ nguyên nội dung tin."""
        if self._use_mock:
            self.sent_messages.append({"chat_id": str(chat_id), "message_id": str(message_id), "text": "",
                                       "method": "editMessageReplyMarkup", "reply_markup": reply_markup})
            return
        try:
            response = httpx.post(
                f"https://api.telegram.org/bot{self._token}/editMessageReplyMarkup",
                json={"chat_id": str(chat_id), "message_id": message_id, "reply_markup": reply_markup},
                timeout=self._timeout,
            )
        except httpx.HTTPError:
            raise TelegramAPIError("Telegram chưa xác nhận đổi nút.") from None
        if response.status_code != 200:
            raise TelegramAPIError(f"Telegram từ chối đổi nút (HTTP {response.status_code}).")

    def answer_callback_query(self, callback_query_id: Any, text: Optional[str] = None) -> dict[str, Any]:
        """Xác nhận callback_query để tắt trạng thái loading trên nút bấm Telegram."""
        qid = str(callback_query_id or "").strip()
        if not qid or self._use_mock:
            return {"mode": "mock" if self._use_mock else "skip", "ok": True}
        payload: dict[str, Any] = {"callback_query_id": qid}
        if text:
            payload["text"] = text
        try:
            httpx.post(
                f"https://api.telegram.org/bot{self._token}/answerCallbackQuery",
                json=payload,
                timeout=self._timeout,
            )
        except Exception:
            pass
        return {"mode": "live", "ok": True}

    def send_photo(
        self,
        chat_id: Any,
        photo: str,
        *,
        caption: Optional[str] = None,
        parse_mode: str = "HTML",
        reply_markup: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Gửi ảnh (URL hoặc file_id) kèm caption tới chat_id."""
        caption = _display_account_ids(caption) if caption else caption
        if self._use_mock:
            entry: dict[str, Any] = {"chat_id": chat_id, "photo": photo, "text": caption or ""}
            if reply_markup is not None:
                entry["reply_markup"] = reply_markup
            self.sent_messages.append(entry)
            return {"mode": "mock", "queued": True}
        if not self._token:
            raise TelegramAPIError("Thiếu token Bot Telegram")
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "photo": photo,
            "parse_mode": parse_mode,
        }
        if caption:
            payload["caption"] = caption
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        response = httpx.post(
            f"https://api.telegram.org/bot{self._token}/sendPhoto",
            json=payload,
            timeout=self._timeout,
        )
        if response.status_code != 200:
            raise TelegramAPIError(f"Telegram API lỗi sendPhoto ({response.status_code}): {response.text}")
        return {"mode": "live", "ok": True}

    def send_photo_upload(
        self,
        chat_id: Any,
        data: bytes,
        *,
        filename: str = "photo.jpg",
        mime: str = "image/jpeg",
        caption: Optional[str] = None,
        parse_mode: str = "HTML",
        reply_to_message_id: Optional[int] = None,
    ) -> dict[str, Any]:
        """Gửi ảnh tải lên (multipart). Trả message_id và file_id của ảnh vừa gửi; lỗi không chứa token/nội dung ảnh."""
        cid_str = str(chat_id).strip()
        if not cid_str:
            raise TelegramAPIError("Thiếu chat_id để gửi ảnh Telegram")
        if self._use_mock:
            entry: dict[str, Any] = {"chat_id": cid_str, "photo_bytes": len(data), "mime": mime, "text": caption or ""}
            if reply_to_message_id is not None:
                entry["reply_to_message_id"] = reply_to_message_id
            self.sent_messages.append(entry)
            n = len(self.sent_messages)
            return {"mode": "mock", "queued": True, "chat_id": cid_str, "message_id": n, "file_id": f"mock-upload-{n}"}
        from app.db import SessionLocal
        from app.services.app_settings import telegram_delivery_paused

        try:
            with SessionLocal() as session:
                if telegram_delivery_paused(session):
                    raise TelegramDeliveryPaused("Đang tạm ngưng gửi tin nhắn Telegram.")
        except SQLAlchemyError:
            raise TelegramDeliveryPaused("Chưa xác minh được trạng thái gửi Telegram.") from None
        form: dict[str, Any] = {"chat_id": cid_str, "parse_mode": parse_mode}
        if caption:
            form["caption"] = caption
        if reply_to_message_id is not None:
            form["reply_parameters"] = json.dumps({"message_id": int(reply_to_message_id), "allow_sending_without_reply": True})
        try:
            response = httpx.post(f"https://api.telegram.org/bot{self._token}/sendPhoto", data=form,
                                  files={"photo": (filename, data, mime)}, timeout=max(self._timeout, 60.0))
        except httpx.HTTPError:
            raise TelegramAPIError("Lỗi mạng khi gửi ảnh tới Telegram.") from None
        if response.status_code != 200:
            raise TelegramAPIError(f"Telegram API trả lỗi (HTTP {response.status_code}) khi gửi ảnh tới chat {cid_str}",
                                   description=_api_description(response))
        result: dict[str, Any] = {"mode": "live", "queued": False, "chat_id": cid_str}
        try:
            body = response.json().get("result") or {}
            result["message_id"] = body.get("message_id")
            photos = body.get("photo") or []
            if photos:
                result["file_id"] = photos[-1].get("file_id")
        except (ValueError, AttributeError):
            pass
        return result

    def send_document(
        self,
        chat_id: Any,
        document: str | Path,
        *,
        caption: Optional[str] = None,
        parse_mode: str = "HTML",
        reply_markup: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Gửi file tài liệu (.zip, PDF...) hoặc file_id qua Telegram sendDocument."""
        caption = _display_account_ids(caption) if caption else caption
        cid_str = str(chat_id).strip()
        doc_str = str(document)
        if self._use_mock:
            entry: dict[str, Any] = {"chat_id": cid_str, "document": doc_str, "text": caption or ""}
            if reply_markup is not None:
                entry["reply_markup"] = reply_markup
            self.sent_messages.append(entry)
            return {"mode": "mock", "queued": True, "file_id": f"mock_doc_{Path(doc_str).name}"}
        if not self._token:
            raise TelegramAPIError("Thiếu token Bot Telegram")

        url = f"https://api.telegram.org/bot{self._token}/sendDocument"
        doc_path = Path(doc_str)
        if doc_path.is_file():
            data: dict[str, Any] = {"chat_id": cid_str, "parse_mode": parse_mode}
            if caption:
                data["caption"] = caption
            if reply_markup is not None:
                data["reply_markup"] = json.dumps(reply_markup)
            with doc_path.open("rb") as fh:
                response = httpx.post(
                    url,
                    data=data,
                    files={"document": (doc_path.name, fh, "application/zip")},
                    timeout=max(self._timeout, 60.0),
                )
        else:
            payload: dict[str, Any] = {"chat_id": cid_str, "document": doc_str, "parse_mode": parse_mode}
            if caption:
                payload["caption"] = caption
            if reply_markup is not None:
                payload["reply_markup"] = reply_markup
            response = httpx.post(url, json=payload, timeout=self._timeout)

        if response.status_code != 200:
            raise TelegramAPIError(f"Telegram API lỗi sendDocument ({response.status_code}): {response.text}")
        resp_json = response.json()
        file_id = ((resp_json.get("result") or {}).get("document") or {}).get("file_id")
        return {"mode": "live", "ok": True, "file_id": file_id}

    def send_admin_message(
        self,
        text: str,
        reply_markup: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Gửi thông báo cho admin. Mock → buffer; không raise khi chưa cấu hình chat."""
        if self._use_mock:
            entry: dict[str, Any] = {"chat_id": self.admin_chat_id, "text": text}
            if reply_markup is not None:
                entry["reply_markup"] = reply_markup
            self.sent_messages.append(entry)
            return {"mode": "mock", "queued": True, "message_id": len(self.sent_messages)}
        if not self.admin_chat_id:
            raise TelegramAPIError("Chưa cấu hình ADSOS_TELEGRAM_ADMIN_CHAT_ID")
        return self.send_message(self.admin_chat_id, text, reply_markup=reply_markup)

    def get_updates(
        self,
        offset: Optional[int] = None,
        limit: int = 100,
        timeout_seconds: int = 0,
    ) -> list[dict[str, Any]]:
        """Lấy danh sách updates mới từ Telegram Bot API (cho polling)."""
        if self._use_mock:
            return []
        params: dict[str, Any] = {"limit": limit, "allowed_updates": json.dumps(ALLOWED_UPDATES)}
        if offset is not None:
            params["offset"] = offset
        if timeout_seconds > 0:
            params["timeout"] = timeout_seconds
        req_timeout = max(self._timeout, float(timeout_seconds + 5))
        response = httpx.get(
            f"https://api.telegram.org/bot{self._token}/getUpdates",
            params=params,
            timeout=req_timeout,
        )
        if response.status_code != 200:
            raise TelegramAPIError(f"Không thể lấy updates từ Telegram (HTTP {response.status_code})")
        payload = response.json()
        return payload.get("result", [])

    def download_file(self, file_id: str, *, max_bytes: int = 8 * 1024 * 1024) -> Optional[bytes]:
        """Tải byte của file Telegram qua backend (getFile). Không bao giờ để lộ token trong lỗi.

        None: mock/không có file. TelegramAPIError (thông điệp chung): lỗi mạng/HTTP/quá cỡ.
        """
        if self._use_mock:
            return (getattr(self, "mock_files", None) or {}).get(file_id)
        try:
            meta = httpx.get(f"https://api.telegram.org/bot{self._token}/getFile",
                             params={"file_id": file_id}, timeout=self._timeout)
            if meta.status_code != 200:
                raise TelegramAPIError(f"Telegram getFile lỗi HTTP {meta.status_code}")
            result = meta.json().get("result") or {}
            path, size = result.get("file_path"), result.get("file_size")
            if not path or (isinstance(size, int) and size > max_bytes):
                raise TelegramAPIError("File Telegram không khả dụng hoặc vượt giới hạn kích thước.")
            body = httpx.get(f"https://api.telegram.org/file/bot{self._token}/{path}", timeout=self._timeout)
            if body.status_code != 200 or len(body.content) > max_bytes:
                raise TelegramAPIError(f"Không tải được file Telegram (HTTP {body.status_code}).")
            return body.content
        except (httpx.HTTPError, ValueError):
            raise TelegramAPIError("Lỗi mạng khi tải file Telegram.") from None

    def get_chat_member(self, chat_id: Any, user_id: Any) -> Optional[dict[str, Any]]:
        """Thông tin hiện tại của một thành viên (để thấy username mới của người ít nhắn tin)."""
        if self._use_mock:
            return None
        try:
            response = httpx.get(
                f"https://api.telegram.org/bot{self._token}/getChatMember",
                params={"chat_id": str(chat_id), "user_id": str(user_id)},
                timeout=self._timeout,
            )
            return response.json().get("result") if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None

    def get_me(self) -> dict[str, Any]:
        """Lấy thông tin định danh của Bot từ Telegram API (kiểm tra token còn sống)."""
        if self._use_mock:
            return {
                "ok": True,
                "result": {
                    "id": 123456789,
                    "is_bot": True,
                    "first_name": "AdsBusinessOS_Bot",
                    "username": "adsbusinessos_bot",
                    "can_join_groups": True,
                    "can_read_all_group_messages": False,
                    "supports_inline_queries": False,
                },
            }
        response = httpx.get(
            f"https://api.telegram.org/bot{self._token}/getMe",
            timeout=self._timeout,
        )
        if response.status_code != 200:
            raise TelegramAPIError(f"Telegram API getMe lỗi (HTTP {response.status_code}): {response.text}")
        return response.json()

    def set_webhook(self, webhook_url: str, secret_token: Optional[str] = None) -> dict[str, Any]:
        """Cấu hình Webhook URL cho bot, hỗ trợ secret token xác thực tiêu đề HTTP."""
        if self._use_mock:
            return {"ok": True, "result": True, "description": f"Mock webhook set to {webhook_url}"}
        payload: dict[str, Any] = {"url": webhook_url, "allowed_updates": ALLOWED_UPDATES}
        if secret_token:
            payload["secret_token"] = secret_token
        response = httpx.post(
            f"https://api.telegram.org/bot{self._token}/setWebhook",
            json=payload,
            timeout=self._timeout,
        )
        if response.status_code != 200:
            raise TelegramAPIError(f"Không thể thiết lập Webhook (HTTP {response.status_code}): {response.text}")
        return response.json()

    def get_webhook_info(self) -> dict[str, Any]:
        """Lấy trạng thái và sức khoẻ của Webhook hiện tại."""
        if self._use_mock:
            return {
                "ok": True,
                "result": {
                    "url": "",
                    "has_custom_certificate": False,
                    "pending_update_count": 0,
                    "max_connections": 40,
                },
            }
        response = httpx.get(
            f"https://api.telegram.org/bot{self._token}/getWebhookInfo",
            timeout=self._timeout,
        )
        if response.status_code != 200:
            raise TelegramAPIError(f"Không thể lấy thông tin Webhook (HTTP {response.status_code})")
        return response.json()

    def delete_my_commands(self, scope: Optional[dict[str, Any]] = None) -> None:
        """Xóa menu lệnh đã cache trên Telegram theo scope (mặc định all_private_chats)."""
        if self._use_mock:
            raise TelegramAPIError("Cần cấu hình Bot Token thật trước khi xóa menu lệnh.")
        for language_code in ("", "vi", "en"):
            payload: dict[str, Any] = {}
            if scope is not None:
                payload["scope"] = scope
            if language_code:
                payload["language_code"] = language_code
            try:
                response = httpx.post(
                    f"https://api.telegram.org/bot{self._token}/deleteMyCommands",
                    json=payload,
                    timeout=self._timeout,
                )
                response.raise_for_status()
                result = response.json()
            except (httpx.HTTPError, ValueError):
                raise TelegramAPIError("Telegram chưa xác nhận xóa menu lệnh cũ. Vui lòng thử lại.") from None
            if not isinstance(result, dict) or result.get("ok") is not True or result.get("result") is not True:
                raise TelegramAPIError("Telegram chưa xác nhận xóa menu lệnh cũ. Vui lòng thử lại.")

    def set_default_commands(self, commands: list[dict[str, str]]) -> None:
        """Cập nhật menu lệnh mặc định (scope=default) cho khách hàng."""
        if self._use_mock:
            raise TelegramAPIError("Cần cấu hình Bot Token thật trước khi cập nhật menu lệnh.")
        for language_code in ("", "vi", "en"):
            payload: dict[str, Any] = {"commands": commands, "scope": {"type": "default"}}
            if language_code:
                payload["language_code"] = language_code
            try:
                response = httpx.post(
                    f"https://api.telegram.org/bot{self._token}/setMyCommands", json=payload, timeout=self._timeout,
                )
                response.raise_for_status()
                result = response.json()
            except (httpx.HTTPError, ValueError):
                raise TelegramAPIError("Telegram chưa xác nhận cập nhật menu lệnh. Vui lòng thử lại.") from None
            if not isinstance(result, dict) or result.get("ok") is not True or result.get("result") is not True:
                raise TelegramAPIError("Telegram chưa xác nhận cập nhật menu lệnh. Vui lòng thử lại.")

    def set_private_commands(self, commands: list[dict[str, str]]) -> None:
        """Cập nhật menu chat riêng, gồm các cấu hình tiếng Việt và tiếng Anh thường dùng."""
        if self._use_mock:
            raise TelegramAPIError("Cần cấu hình Bot Token thật trước khi cập nhật menu lệnh.")
        for language_code in ("", "vi", "en"):
            payload: dict[str, Any] = {"commands": commands, "scope": {"type": "all_private_chats"}}
            if language_code:
                payload["language_code"] = language_code
            try:
                response = httpx.post(
                    f"https://api.telegram.org/bot{self._token}/setMyCommands", json=payload, timeout=self._timeout,
                )
                response.raise_for_status()
                result = response.json()
            except (httpx.HTTPError, ValueError):
                raise TelegramAPIError("Telegram chưa xác nhận cập nhật menu lệnh. Vui lòng thử lại.") from None
            if not isinstance(result, dict) or result.get("ok") is not True or result.get("result") is not True:
                raise TelegramAPIError("Telegram chưa xác nhận cập nhật menu lệnh. Vui lòng thử lại.")

    def set_chat_commands(self, chat_id: Any, commands: list[dict[str, str]]) -> None:
        """Cập nhật menu lệnh riêng cho một chat cụ thể (vd: nhân viên)."""
        cid = str(chat_id or "").strip()
        if not cid:
            return
        if self._use_mock:
            raise TelegramAPIError("Cần cấu hình Bot Token thật trước khi cập nhật menu lệnh.")
        scope_chat: int | str = int(cid) if cid.lstrip("-").isdigit() else cid
        payload: dict[str, Any] = {"commands": commands, "scope": {"type": "chat", "chat_id": scope_chat}}
        try:
            response = httpx.post(
                f"https://api.telegram.org/bot{self._token}/setMyCommands",
                json=payload,
                timeout=self._timeout,
            )
            response.raise_for_status()
            result = response.json()
        except (httpx.HTTPError, ValueError):
            raise TelegramAPIError(f"Không cập nhật được menu lệnh cho chat {cid}.") from None
        if not isinstance(result, dict) or result.get("ok") is not True or result.get("result") is not True:
            raise TelegramAPIError(f"Telegram chưa xác nhận menu lệnh cho chat {cid}.")

    def set_group_commands(self, commands: list[dict[str, str]]) -> None:
        """Cập nhật menu lệnh cho nhóm chat (scope=all_group_chats)."""
        if self._use_mock:
            raise TelegramAPIError("Cần cấu hình Bot Token thật trước khi cập nhật menu lệnh nhóm.")
        for language_code in ("", "vi", "en"):
            payload: dict[str, Any] = {"commands": commands, "scope": {"type": "all_group_chats"}}
            if language_code:
                payload["language_code"] = language_code
            try:
                response = httpx.post(
                    f"https://api.telegram.org/bot{self._token}/setMyCommands",
                    json=payload,
                    timeout=self._timeout,
                )
                response.raise_for_status()
                result = response.json()
            except (httpx.HTTPError, ValueError):
                raise TelegramAPIError("Telegram chưa xác nhận cập nhật menu lệnh nhóm.") from None
            if not isinstance(result, dict) or result.get("ok") is not True or result.get("result") is not True:
                raise TelegramAPIError("Telegram chưa xác nhận cập nhật menu lệnh nhóm.")

    def get_my_commands(self, scope: Optional[dict[str, Any]] = None) -> list[dict[str, str]]:
        """Đọc danh sách menu lệnh thực tế đang lưu trên Telegram theo scope."""
        if self._use_mock:
            return []
        payload: dict[str, Any] = {}
        if scope is not None:
            payload["scope"] = scope
        try:
            response = httpx.post(
                f"https://api.telegram.org/bot{self._token}/getMyCommands",
                json=payload,
                timeout=self._timeout,
            )
            response.raise_for_status()
            result = response.json()
        except (httpx.HTTPError, ValueError):
            return []
        if isinstance(result, dict) and result.get("ok") is True and isinstance(result.get("result"), list):
            return result["result"]
        return []

    def delete_webhook(self) -> dict[str, Any]:
        """Xoá cấu hình Webhook (để chuyển sang chế độ Polling)."""
        if self._use_mock:
            return {"ok": True, "result": True, "description": "Mock webhook deleted"}
        response = httpx.post(
            f"https://api.telegram.org/bot{self._token}/deleteWebhook",
            timeout=self._timeout,
        )
        if response.status_code != 200:
            raise TelegramAPIError(f"Không thể xoá Webhook (HTTP {response.status_code})")
        return response.json()
