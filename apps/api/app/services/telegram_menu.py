"""Menu theo vai trò: nút /menu và menu lệnh (☰) riêng cho nhân viên.

Menu chỉ là hiển thị; mọi nút đều kiểm tra lại quyền lúc bấm.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.telegram import TelegramBotConnector
from app.models.staff import StaffMember
from app.services.app_settings import get_telegram_command_menus

logger = logging.getLogger(__name__)
MENU_CALLBACK_PREFIX = "menu_cmd:"
ADMIN_TOOLS_ROW = [
    {"text": "📋 DS chưa đồng bộ", "callback_data": "menu_cmd:unsynced"},
    {"text": "⏭ Nhắc người tiếp", "callback_data": "menu_cmd:next_remind"},
]
GROUP_MENU_MARKUP = {"inline_keyboard": [
    [{"text": "🔄 Đồng bộ nhóm này về Admin", "callback_data": "menu_cmd:sync_group"}],
]}
LIMITED_STAFF_MARKUP = {"inline_keyboard": [[{"text": "🆔 Xem Chat ID cá nhân", "callback_data": "/myid"}]]}


def menu_button_denial(data: str, *, is_admin: bool, is_trusted: bool, chat_type: str) -> Optional[str]:
    """None nếu được phép. Công cụ Admin chỉ chạy ở chat riêng để không lộ danh sách vào nhóm."""
    command = data.removeprefix(MENU_CALLBACK_PREFIX)
    if command in ("unsynced", "next_remind"):
        return None if is_admin and chat_type == "private" else "⛔ Chỉ Admin dùng được, trong chat riêng."
    if command == "sync_group":
        in_group = chat_type in ("group", "supergroup")
        return None if is_trusted and in_group else "⛔ Chỉ nhân viên hoặc Admin được đồng bộ nhóm."
    return "⛔ Chức năng không tồn tại."


def refresh_staff_menus(db: Session, connector: TelegramBotConnector, chat_ids: set[str]) -> None:
    """Đặt lại menu ☰ sau khi hồ sơ nhân viên đổi. Không bao giờ làm hỏng thao tác lưu hồ sơ."""
    admin_id = str(connector.admin_chat_id or "").strip()
    targets = {c.strip() for c in chat_ids if c and c.strip().isdigit()} - {admin_id}
    if not targets:
        return
    active = {(m.telegram_chat_id or "").strip()
              for m in db.scalars(select(StaffMember).where(StaffMember.status == "ACTIVE"))}
    commands = [
        {"command": item["command"], "description": item["description"]}
        for item in get_telegram_command_menus(db).get("staff") or [] if item.get("enabled", True)
    ]
    for chat_id in sorted(targets):
        try:
            if chat_id in active and commands:
                connector.set_chat_commands(chat_id, commands)
            else:
                connector.delete_my_commands(scope={"type": "chat", "chat_id": int(chat_id)})
        except Exception as exc:  # noqa: BLE001 - chưa /start bot, chưa có token...
            logger.warning("Không cập nhật được menu lệnh của nhân viên: %s", type(exc).__name__)


def staff_menu_targets(db: Session, allowed_chat_ids: set[str], admin_id: str) -> tuple[set[str], set[str]]:
    """(chat cần gán menu, chat của người đã nghỉ cần gỡ menu)."""
    members = list(db.scalars(select(StaffMember)))
    active = {(m.telegram_chat_id or "").strip() for m in members if m.status == "ACTIVE"} - {""}
    former = {(m.telegram_chat_id or "").strip() for m in members if m.status != "ACTIVE"} - {""} - active - {admin_id}
    targets = (set(allowed_chat_ids) | active | ({admin_id} if admin_id else set())) - former
    return targets, former
