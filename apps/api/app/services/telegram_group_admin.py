"""Quản lý nhóm Telegram từ web: danh sách kèm số liệu, bật/tắt nhắc, cấu hình, đặt lại.

Mọi thay đổi liên kết đi qua cùng hàm với nút bấm trên Telegram, rồi cập nhật thẻ duyệt của Admin.
"""
from __future__ import annotations

import html
import re
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.telegram import TelegramBotConnector
from app.models.customer import get_customer_telegram_contacts
from app.models.finance import AuditLog
from app.models.team import Team
from app.models.telegram import TelegramGroup, TelegramGroupMember
from app.services import telegram_groups as groups
from app.services.telegram_binding import _active_customers
from app.services.telegram_group_watch import get_config, refresh_webhook, save_config
from app.services.telegram_sync import _is_synced, _synced_filter

_GROUP_ID = re.compile(r"-\d{5,20}")


class GroupNotFound(Exception):
    pass


class GroupRefused(Exception):
    """Thông báo tiếng Việt dạng chữ thường, hiển thị được trên web."""


def _plain(text: str) -> str:
    return html.unescape(re.sub(r"</?(?:b|i|code)>", "", text)).removeprefix("❌ ").strip()


def _rows(db: Session) -> dict[str, TelegramGroup]:
    return {r.group_chat_id: r for r in db.scalars(select(TelegramGroup))}


def _snapshot(db: Session) -> dict[str, dict[str, Any]]:
    """Mọi nhóm đã biết: bot ghi nhận, đang theo dõi, đã gắn khách, hoặc của Team."""
    rows = _rows(db)
    watched = {g["group_chat_id"]: g for g in get_config(db)}
    teams = {t.group_chat_id.strip(): t.name for t in db.scalars(select(Team).where(
        Team.is_active.is_(True), Team.group_chat_id.isnot(None))) if t.group_chat_id.strip()}
    linked: dict[str, list[dict[str, Any]]] = {}
    for customer in _active_customers(db):
        ids = {(customer.group_chat_id or "").strip()}
        ids |= {c["chat_id"] for c in get_customer_telegram_contacts(customer) if c["chat_id"] in rows}
        for gid in ids:
            if _GROUP_ID.fullmatch(gid):
                linked.setdefault(gid, []).append({"id": customer.id, "name": customer.name})

    result = {}
    for gid in [*rows, *watched, *linked, *teams]:
        if gid in result or not _GROUP_ID.fullmatch(gid):
            continue
        row, watch = rows.get(gid), watched.get(gid)
        if gid in linked:
            mode = "dedicated"
        elif gid in teams:
            mode = "team"
        elif row is not None and row.is_ignored:
            mode = "internal"
        elif watch is not None:
            mode = "shared"
        else:
            mode = "unconfigured"
        result[gid] = {
            "group_chat_id": gid,
            "title": (row.title if row else "") or (watch or {}).get("title") or teams.get(gid) or "",
            "mode": mode,
            "customers": linked.get(gid, []),
            "auto_remind_enabled": bool((watch or {}).get("auto_remind")),
            "is_active": row.is_active if row else None,  # None: bot chưa nhận sự kiện của nhóm
        }
    return result


def _require(db: Session, group_id: str) -> dict[str, Any]:
    group = _snapshot(db).get(group_id)
    if group is None:
        raise GroupNotFound(group_id)
    return group


def list_groups(db: Session, connector: TelegramBotConnector) -> dict[str, Any]:
    snapshot, rows = _snapshot(db), _rows(db)
    ids, usernames = _synced_filter(db, connector)
    known: dict[str, int] = {}
    unsynced: dict[str, int] = {}
    for member in db.scalars(select(TelegramGroupMember).where(TelegramGroupMember.is_member.is_(True))):
        known[member.group_chat_id] = known.get(member.group_chat_id, 0) + 1
        if not _is_synced(member, ids, usernames):
            unsynced[member.group_chat_id] = unsynced.get(member.group_chat_id, 0) + 1
    for gid, group in snapshot.items():
        row = rows.get(gid)
        adder = row.added_by_user_id if row else None
        group.update(
            known_members=known.get(gid, 0),
            unsynced_count=unsynced.get(gid, 0),
            added_by=row.added_by_name if row else None,
            # None: không biết ai thêm bot (nhóm có từ trước), không phải là "an toàn".
            added_by_outsider=None if adder is None else not groups.is_admin_or_staff(db, connector, adder),
        )
    return {
        "groups": sorted(snapshot.values(), key=lambda g: (g["title"].lower(), g["group_chat_id"])),
        "bindable_customers": [{"id": c.id, "name": c.name} for c in _active_customers(db)
                               if not (c.group_chat_id or "").strip()],
    }


def set_auto_remind(db: Session, group_id: str, enabled: bool, actor: str) -> dict[str, Any]:
    group = _require(db, group_id)
    if enabled and group["mode"] in ("unconfigured", "internal"):
        raise GroupRefused("Hãy gắn khách hoặc chuyển nhóm này thành Nhóm chung trước khi bật nhắc.")
    if enabled and group["is_active"] is False:
        raise GroupRefused("Bot không còn trong nhóm này.")
    watched = get_config(db)
    entry = next((g for g in watched if g["group_chat_id"] == group_id), None)
    added = False
    if entry is not None:
        entry["auto_remind"] = enabled
    elif enabled:
        if len(watched) >= groups.MAX_WATCHED_GROUPS:
            raise GroupRefused(f"Đã theo dõi tối đa {groups.MAX_WATCHED_GROUPS} nhóm.")
        watched.append({"group_chat_id": group_id, "title": group["title"][:120], "auto_remind": True})
        added = True
    if entry is not None or added:
        save_config(db, watched)
        db.add(AuditLog(actor=actor, action="TELEGRAM_GROUP_AUTO_REMIND", entity_type="telegram_group",
                        entity_id=group_id, detail={"enabled": enabled}))
        db.commit()
    return {"ok": True, "group_chat_id": group_id, "auto_remind_enabled": enabled,
            "note": refresh_webhook(db) if added else None}


def configure(
    db: Session, connector: TelegramBotConnector, group_id: str, mode: str, customer_id: Optional[int], actor: str
) -> dict[str, Any]:
    _require(db, group_id)
    row = _rows(db).get(group_id)
    if row is None:
        raise GroupRefused("Bot chưa ghi nhận nhóm này. Gõ /sync_group trong nhóm rồi thử lại.")
    if mode == "dedicated":
        if customer_id is None:
            raise GroupRefused("Chưa chọn khách hàng.")
        ok, text = groups.bind_group(db, group_id, customer_id, actor)
    elif mode == "shared":
        ok, text = groups.set_shared_group(db, group_id, actor)
    else:
        ok, text = groups.ignore_group(db, group_id, actor)
    if not ok:
        raise GroupRefused(_plain(text))
    synced = groups.edit_admin_card(connector, row, text, groups._undo_markup(group_id))
    return {"ok": True, "group_chat_id": group_id, "mode": mode, "message": _plain(text), "card_synced": synced}


def reset(db: Session, connector: TelegramBotConnector, group_id: str, actor: str) -> dict[str, Any]:
    _require(db, group_id)
    text = groups.reset_group(db, group_id, actor)
    synced = groups.edit_admin_card(connector, _rows(db).get(group_id), text, groups._card_markup(group_id, None))
    still_linked = (_snapshot(db).get(group_id) or {}).get("customers") or []
    message = "Đã đặt lại nhóm."
    if still_linked:
        names = ", ".join(c["name"] for c in still_linked)
        message += f" ID nhóm vẫn còn trong liên hệ Telegram của: {names}; hãy sửa ở hồ sơ khách."
    return {"ok": True, "group_chat_id": group_id, "message": message, "card_synced": synced}
