"""API endpoints cho Telegram Bot Agent quản trị, quy tắc tự động hóa và nhật ký hoạt động."""

from __future__ import annotations

from asyncio import Lock
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal
from urllib.parse import urlsplit
import hmac
import json
import re
import secrets
from typing import Any, Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import desc, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.connectors.meta import decrypt_token_if_encrypted, encrypt_meta_token
from app.connectors.telegram import TelegramAPIError, TelegramBotConnector, TelegramDeliveryPaused
from app.core.config import settings
from app.core.local_admin import require_local_admin_or_owner
from app.core.security import get_current_staff, require_permission, resolve_staff_scope
from app.db import get_db
from app.models.customer import Customer
from app.models.staff import StaffUser

_tg_optional_bearer = HTTPBearer(auto_error=False)
from app.models.finance import AuditLog
from app.models.telegram import AutomationRule, TelegramActivityLog, TelegramBotConfig, TelegramGroup, TelegramMessage, TopupSubmission
from app.services.app_settings import (
    AppSettingsError,
    get_daily_broadcast_config,
    get_realtime_monitor_config,
    get_telegram_command_menus,
    get_telegram_daily_report_config,
    get_telegram_role_permissions,
    save_daily_broadcast_config,
    save_realtime_monitor_config,
    save_telegram_command_menus,
    save_telegram_daily_report_config,
    save_telegram_delivery_pause,
    save_telegram_role_permissions,
    telegram_delivery_paused,
)
from app.services.automation_rules import ensure_default_rules, evaluate_automation_rules
from app.services import daily_customer_report
from app.services.daily_customer_report import (
    DAILY_REPORT_AUDIT_ACTION,
    _already_queued_today,
    build_customer_daily_report,
    eligible_customers,
    report_sheet_url,
    format_customer_daily_report_html,
)
from app.services.telegram_bot import TelegramBotAgent, get_configured_telegram_connector
from app.services.telegram_menu import staff_menu_targets
from app.services import telegram_customer_messages as customer_messages
from app.services import customer_sheet_bill_sync as sheet_bill_sync, telegram_bill_ai as bill_ai, topup_reconciliation
from app.services.telegram_group_history import queued_bill_scan_ids
from app.services import telegram_group_admin as group_admin
from app.services import telegram_group_watch as group_watch
from app.services import telegram_binding, telegram_sync

router = APIRouter(prefix="/telegram", tags=["telegram-bot"])
_webhook_update_lock = Lock()

ADMIN_COMMANDS = {"/khoatkn", "/khoatk", "/set_bm", "/setbm", "/bm_pref"}

WEBHOOK_PATH = "/api/v1/telegram/webhook"
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_HOST_RE = re.compile(r"^[A-Za-z0-9.-]+(:\d{1,5})?$")


def _suggested_webhook_url(request: Request) -> str:
    """URL webhook đúng cho máy chủ đang phục vụ (Telegram chỉ nhận HTTPS). Rỗng nếu đang chạy local."""
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
    if not _HOST_RE.match(host) or host.split(":")[0].lower() in _LOCAL_HOSTS:
        return ""
    return f"https://{host}{WEBHOOK_PATH}"


def _validate_webhook_url(raw: str) -> str:
    """Telegram chỉ gọi được HTTPS công khai và route /telegram/webhook; sai là bot im lặng mãi mãi."""
    url = raw.strip()
    if not url:
        return ""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise HTTPException(status_code=422, detail="Webhook URL phải dùng HTTPS và là địa chỉ công khai (Telegram không gọi được localhost).")
    if parts.hostname in _LOCAL_HOSTS:
        raise HTTPException(status_code=422, detail="Webhook URL không được trỏ về localhost; hãy dùng tên miền của máy chủ.")
    if parts.path.rstrip("/") != WEBHOOK_PATH or parts.query or parts.fragment:
        raise HTTPException(status_code=422, detail=f"Webhook URL phải kết thúc bằng {WEBHOOK_PATH}")
    return url


def require_telegram_admin(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_tg_optional_bearer),
    db: Session = Depends(get_db),
) -> None:
    """Quyền admin: header x-admin-token, HOẶC máy local / Client Key, HOẶC OWNER đăng nhập (JWT)."""
    admin_token = request.headers.get("x-admin-token") or request.headers.get("x-adsos-admin-token")
    if admin_token and getattr(settings, "exchange_admin_token", "") and len(settings.exchange_admin_token) >= 16:
        if secrets.compare_digest(admin_token, settings.exchange_admin_token):
            return
    require_local_admin_or_owner(request, credentials, db)


# --- Schemas ---

class TestSendMessageRequest(BaseModel):
    message: str = Field(..., description="Nội dung tin nhắn cần gửi thử")
    chat_id: str | None = Field(None, description="Chat ID đích (mặc định gửi cho admin)")


class UpdateTelegramDeliveryRequest(BaseModel):
    paused: bool = Field(strict=True)


class DispatchCommandRequest(BaseModel):
    command: str = Field(..., description="Lệnh cần điều phối (vd: /tk, /baocao, /lencamp...)")
    chat_id: str | int | None = Field(None, description="Chat ID người gửi (phải qua kiểm tra whitelist)")
    actor: str = Field("web_ui", description="Tên tác nhân thực hiện")


class UpdateBotConfigRequest(BaseModel):
    bot_token: Optional[str] = Field(None, description="Telegram Bot Token mới")
    admin_chat_id: Optional[str] = Field(None, description="Chat ID của Admin nhận thông báo")
    allowed_chat_ids: Optional[str] = Field(None, description="Danh sách Chat ID được phân quyền (phân tách bởi dấu phẩy)")
    staff_customer_scope: Optional[dict[str, Any]] = Field(None, description="Ánh xạ phạm vi khách hàng cho từng nhân viên")
    webhook_url: Optional[str] = Field(None, description="URL Webhook tiếp nhận Telegram update")
    webhook_secret: Optional[str] = Field(None, description="Secret token xác thực Webhook header (X-Telegram-Bot-Api-Secret-Token)")


def _normalize_staff_scope(raw: Any) -> dict[str, dict[str, Any]]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for raw_cid, val in raw.items():
        cid = str(raw_cid or "").strip()
        if not cid:
            continue
        name = ""
        ids_raw: Any = []
        if isinstance(val, list):
            ids_raw = val
        elif isinstance(val, dict):
            name = str(val.get("name") or "").strip()[:120]
            ids_raw = val.get("customer_ids") or []
        else:
            continue
        seen: set[int] = set()
        clean_ids: list[int] = []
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


class CreateAutomationRuleRequest(BaseModel):
    name: str = Field(..., min_length=3, max_length=255, description="Tên quy tắc tự động")
    rule_type: str = Field(..., description="AUTO_PAUSE_SPEND_LIMIT, ALERT_LOW_VCC_BALANCE, DAILY_REPORT_SCHEDULE, ALERT_HIGH_DRIFT_SPEND")
    threshold: Decimal = Field(default=Decimal("0"), description="Ngưỡng kích hoạt")
    currency: str = Field("VND", description="Đơn vị tiền tệ (VND, USD)")
    target_entity_id: Optional[str] = Field(None, description="ID chiến dịch/thẻ mục tiêu hoặc để trống áp dụng tất cả")
    action_type: str = Field("TELEGRAM_ALERT", description="AUTO_PAUSE, TELEGRAM_ALERT, DAILY_DIGEST")
    is_enabled: bool = Field(True, description="Trạng thái bật/tắt quy tắc")


class UpdateAutomationRuleRequest(BaseModel):
    name: Optional[str] = None
    threshold: Optional[Decimal] = None
    currency: Optional[str] = None
    target_entity_id: Optional[str] = None
    action_type: Optional[str] = None
    is_enabled: Optional[bool] = None


# --- Endpoints: Trạng thái & Kết nối Bot ---

@router.get("/delivery", dependencies=[Depends(require_telegram_admin)])
def get_telegram_delivery(db: Session = Depends(get_db)) -> dict[str, bool]:
    return {"paused": telegram_delivery_paused(db)}


@router.put("/delivery", dependencies=[Depends(require_telegram_admin)])
def update_telegram_delivery(req: UpdateTelegramDeliveryRequest, db: Session = Depends(get_db)) -> dict[str, bool]:
    try:
        save_telegram_delivery_pause(db, req.paused)
        db.commit()
    except AppSettingsError as exc:
        db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    return {"paused": req.paused}


@router.get("/status", dependencies=[Depends(require_telegram_admin)])
def get_telegram_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Kiểm tra cấu hình, trạng thái kết nối bot và thông tin Webhook."""
    connector = get_configured_telegram_connector(db)
    rules_count = db.execute(select(AutomationRule).where(AutomationRule.is_enabled == True)).scalars().all()

    webhook_info = {}
    bot_info = None
    connection_ok = False
    try:
        me = connector.get_me()
        bot_info = me.get("result")
        connection_ok = bool(bot_info)
        wh = connector.get_webhook_info()
        webhook_info = wh.get("result", {})
    except Exception:
        connection_ok = False

    return {
        "mode": connector.mode,
        "is_configured": bool(connector._use_mock is False),
        "admin_chat_id": connector.admin_chat_id,
        "admin_chat_id_configured": bool(connector.admin_chat_id),
        "allowed_chat_ids_count": len(connector.allowed_chat_ids),
        "allowed_chat_ids": list(connector.allowed_chat_ids),
        "bot_info": bot_info,
        "connection_ok": connection_ok,
        "webhook_info": webhook_info,
        "webhook_url": webhook_info.get("url") or "",
        "webhook_last_error": webhook_info.get("last_error_message") or None,
        "active_rules_count": len(rules_count),
    }


@router.post("/test-connection", dependencies=[Depends(require_telegram_admin)])
def test_bot_connection(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Kiểm tra kết nối trực tiếp tới Telegram Bot API (getMe)."""
    connector = get_configured_telegram_connector(db)
    try:
        res = connector.get_me()
        bot_data = res.get("result", {})
        username = bot_data.get("username", "UnknownBot")
        first_name = bot_data.get("first_name", "Bot")
        return {
            "success": True,
            "message": f"Kết nối thành công tới Bot @{username} ({first_name})!",
            "bot": bot_data,
        }
    except TelegramAPIError as exc:
        raise HTTPException(status_code=400, detail=f"Không thể kết nối Telegram Bot: {str(exc)}")


@router.get("/config", dependencies=[Depends(require_telegram_admin)])
def get_bot_config(request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Lấy thông tin cấu hình Telegram Bot hiện hành (Token được che giấu an toàn)."""
    cfg = db.execute(select(TelegramBotConfig).order_by(desc(TelegramBotConfig.id)).limit(1)).scalar_one_or_none()
    admin_id = cfg.admin_chat_id if cfg else settings.telegram_admin_chat_id
    allowed = cfg.allowed_chat_ids if cfg else settings.telegram_allowed_chat_ids
    webhook_url = cfg.webhook_url if cfg else ""
    has_token = bool((cfg and cfg.encrypted_bot_token) or settings.telegram_bot_token)
    has_webhook_secret = bool((cfg and cfg.encrypted_webhook_secret) or settings.telegram_webhook_secret)

    return {
        "has_token": has_token,
        "has_webhook_secret": has_webhook_secret,
        "admin_chat_id": admin_id or "",
        "allowed_chat_ids": allowed or "",
        "staff_customer_scope": _normalize_staff_scope(cfg.staff_customer_scope if cfg else None),
        "webhook_url": webhook_url or "",
        "suggested_webhook_url": _suggested_webhook_url(request),
    }


@router.post("/config", dependencies=[Depends(require_telegram_admin)])
@router.put("/config", dependencies=[Depends(require_telegram_admin)])
def update_bot_config(
    req: UpdateBotConfigRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Cập nhật cấu hình bot (bắt buộc mã hóa Fernet cho Token & Webhook Secret) và thiết lập Webhook."""
    new_webhook_url = _validate_webhook_url(req.webhook_url) if req.webhook_url is not None else None

    cfg = db.execute(select(TelegramBotConfig).order_by(desc(TelegramBotConfig.id)).limit(1)).scalar_one_or_none()
    if not cfg:
        cfg = TelegramBotConfig()
        db.add(cfg)

    if req.bot_token is not None and req.bot_token.strip():
        token_clean = req.bot_token.strip()
        try:
            cfg.encrypted_bot_token = encrypt_meta_token(token_clean)
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Từ chối lưu Telegram Bot Token dạng plaintext: Lỗi mã hóa Fernet ({str(exc)})",
            )

    if req.webhook_secret is not None and req.webhook_secret.strip():
        secret_clean = req.webhook_secret.strip()
        try:
            cfg.encrypted_webhook_secret = encrypt_meta_token(secret_clean)
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Từ chối lưu Webhook Secret dạng plaintext: Lỗi mã hóa Fernet ({str(exc)})",
            )

    if req.admin_chat_id is not None:
        cfg.admin_chat_id = req.admin_chat_id.strip()

    if req.allowed_chat_ids is not None:
        cfg.allowed_chat_ids = req.allowed_chat_ids.strip()

    if req.staff_customer_scope is not None:
        normalized_scope = _normalize_staff_scope(req.staff_customer_scope)
        cfg.staff_customer_scope = json.dumps(normalized_scope, ensure_ascii=False)
        existing_allowed = [c.strip() for c in (cfg.allowed_chat_ids or "").split(",") if c.strip()]
        for staff_cid in normalized_scope:
            if staff_cid not in existing_allowed:
                existing_allowed.append(staff_cid)
        cfg.allowed_chat_ids = ", ".join(existing_allowed)

    if new_webhook_url is not None:
        cfg.webhook_url = new_webhook_url

    # Webhook cần secret (endpoint trả 403 nếu thiếu). Người dùng không phải tự nghĩ ra: tự sinh và lưu mã hóa.
    secret_generated = False
    if cfg.webhook_url and not (cfg.encrypted_webhook_secret or settings.telegram_webhook_secret):
        try:
            cfg.encrypted_webhook_secret = encrypt_meta_token(secrets.token_urlsafe(32))
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Không lưu được Webhook Secret vì lỗi mã hóa Fernet ({str(exc)}). Kiểm tra ADSOS_EXCHANGE_MASTER_KEY.",
            )
        secret_generated = True

    db.commit()
    db.refresh(cfg)

    # Nếu cấu hình webhook URL, tự động gọi API Telegram kèm secret token
    connector = get_configured_telegram_connector(db)
    webhook_msg = ""
    webhook_set = False
    if cfg.webhook_url:
        secret_raw = None
        if cfg.encrypted_webhook_secret:
            secret_raw = decrypt_token_if_encrypted(cfg.encrypted_webhook_secret) or cfg.encrypted_webhook_secret
        elif settings.telegram_webhook_secret:
            secret_raw = settings.telegram_webhook_secret
        try:
            connector.set_webhook(cfg.webhook_url, secret_token=secret_raw)
            webhook_set = True
            webhook_msg = f" Đã thiết lập Webhook tới {cfg.webhook_url}." + (
                " Đã tự tạo Webhook Secret an toàn." if secret_generated else ""
            )
        except Exception as exc:
            webhook_msg = f" (Cảnh báo: Không thể set webhook trên Telegram: {str(exc)})"

    return {
        "success": True,
        "message": f"Cập nhật cấu hình Telegram Bot thành công!{webhook_msg}",
        "webhook_set": webhook_set,
        "webhook_secret_generated": secret_generated,
    }


class RolePermissionsUpdate(BaseModel):
    permissions: dict[str, dict[str, bool]]


class CommandMenusUpdate(BaseModel):
    menus: dict[str, list[dict[str, Any]]]


@router.get("/permissions-config", dependencies=[Depends(require_telegram_admin)])
def get_permissions_config(db: Session = Depends(get_db)) -> dict[str, Any]:
    return get_telegram_role_permissions(db)


@router.put("/permissions-config", dependencies=[Depends(require_telegram_admin)])
def update_permissions_config(
    payload: RolePermissionsUpdate,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    res = save_telegram_role_permissions(db, payload.permissions, updated_by="telegram_admin")
    db.commit()
    return res


@router.get("/command-menus-config", dependencies=[Depends(require_telegram_admin)])
def get_command_menus_config(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"menus": get_telegram_command_menus(db)}


@router.put("/command-menus-config", dependencies=[Depends(require_telegram_admin)])
def update_command_menus_config(
    payload: CommandMenusUpdate,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    saved = save_telegram_command_menus(db, payload.menus, updated_by="telegram_admin")
    db.commit()
    return {"menus": saved}


@router.post("/commands/sync", dependencies=[Depends(require_telegram_admin)])
def sync_private_commands(
    payload: Optional[CommandMenusUpdate] = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if payload is not None:
        menus = save_telegram_command_menus(db, payload.menus, updated_by="telegram_admin")
        db.commit()
    else:
        menus = get_telegram_command_menus(db)

    def _to_tg(items: list[dict[str, Any]]) -> list[dict[str, str]]:
        return [
            {"command": str(x["command"]), "description": str(x["description"])}
            for x in items
            if x.get("enabled", True)
        ]

    private_cmds = _to_tg(menus.get("private_customer") or [])
    group_cmds = _to_tg(menus.get("group") or [])
    staff_cmds = _to_tg(menus.get("staff") or [])
    admin_cmds = _to_tg(menus.get("admin") or [])

    connector = get_configured_telegram_connector(db)
    try:
        connector.delete_my_commands(scope={"type": "all_group_chats"})
        connector.delete_my_commands(scope={"type": "default"})
        connector.delete_my_commands(scope={"type": "all_private_chats"})
        if private_cmds:
            connector.set_private_commands(private_cmds)
        if group_cmds:
            connector.set_group_commands(group_cmds)
    except TelegramAPIError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    admin_cid = str(connector.admin_chat_id or "").strip()
    target_cids, former_cids = staff_menu_targets(db, set(connector.allowed_chat_ids), admin_cid)
    for cid in sorted(former_cids):
        try:
            connector.delete_my_commands(scope={"type": "chat", "chat_id": int(cid) if cid.isdigit() else cid})
        except TelegramAPIError:
            continue

    staff_synced = 0
    for cid in sorted(target_cids):
        try:
            cmds_for_cid = admin_cmds if cid == admin_cid else staff_cmds
            if cmds_for_cid:
                connector.set_chat_commands(cid, cmds_for_cid)
            else:
                scope_chat: int | str = int(cid) if cid.lstrip("-").isdigit() else cid
                connector.delete_my_commands(scope={"type": "chat", "chat_id": scope_chat})
            staff_synced += 1
        except TelegramAPIError:
            continue

    actual_private = connector.get_my_commands(scope={"type": "all_private_chats"})
    actual_group = connector.get_my_commands(scope={"type": "all_group_chats"})
    actual_admin: list[dict[str, str]] = []
    if admin_cid:
        scope_admin: int | str = int(admin_cid) if admin_cid.lstrip("-").isdigit() else admin_cid
        actual_admin = connector.get_my_commands(scope={"type": "chat", "chat_id": scope_admin})

    private_summary = ", ".join(f"/{c['command']}" for c in private_cmds) or "trống"
    return {
        "message": (
            f"Đã xóa cache cũ, đồng bộ menu chat riêng ({len(private_cmds)} lệnh: {private_summary}), "
            f"nhóm ({len(group_cmds)} lệnh) và {staff_synced} nhân viên/admin."
        ),
        "synced_commands": {
            "private_customer": actual_private or private_cmds,
            "group": actual_group or group_cmds,
            "admin": actual_admin or admin_cmds,
            "staff": staff_cmds,
        },
    }


class DailyBroadcastConfigUpdate(BaseModel):
    enabled: bool = False
    send_time: str = Field("09:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    message_type: str = "Thông báo"
    message_template: str = Field(..., min_length=1, max_length=2000)
    recipient_mode: str = "all"
    customer_ids: list[int] = Field(default_factory=list)


class DailyBroadcastTestRequest(BaseModel):
    dry_run: bool = False
    customer_id: Optional[int] = None


@router.get("/daily-broadcast/config", dependencies=[Depends(require_telegram_admin)])
def get_daily_broadcast_settings(db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.models.customer import Customer

    cfg = get_daily_broadcast_config(db)
    customers = db.scalars(
        select(Customer)
        .where(Customer.is_active.is_(True), Customer.telegram_chat_id.isnot(None))
        .order_by(Customer.name, Customer.id)
    ).all()
    return {
        **cfg,
        "available_customers": [
            {
                "id": c.id,
                "name": c.name,
                "telegram_chat_id": c.telegram_chat_id,
                "telegram_username": c.telegram_username,
            }
            for c in customers
            if (c.telegram_chat_id or "").strip()
        ],
    }


@router.put("/daily-broadcast/config", dependencies=[Depends(require_telegram_admin)])
def update_daily_broadcast_settings(
    body: DailyBroadcastConfigUpdate,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        saved = save_daily_broadcast_config(db, body.model_dump())
    except AppSettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    db.commit()
    return saved


@router.post("/daily-broadcast/test", dependencies=[Depends(require_telegram_admin)])
def test_daily_broadcast_send(
    body: DailyBroadcastTestRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.daily_customer_broadcast import run_daily_customer_broadcast_job

    return run_daily_customer_broadcast_job(
        db,
        force=True,
        dry_run=body.dry_run,
        target_customer_id=body.customer_id,
    )


class TelegramMessageReplyRequest(BaseModel):
    chat_id: str = Field(..., min_length=1, max_length=64)
    text: str = Field(..., min_length=1, max_length=4000)
    customer_id: Optional[int] = None


@router.post("/messages/reply", dependencies=[Depends(require_telegram_admin)])
def reply_customer_telegram_message(
    body: TelegramMessageReplyRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    connector = get_configured_telegram_connector(db)
    target_chat_id = body.chat_id.strip()
    reply_text = body.text.strip()
    try:
        connector.send_message(target_chat_id, reply_text)
    except (TelegramAPIError, TelegramDeliveryPaused) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    # Đánh dấu các tin nhắn INBOUND trước đó của chat_id này là đã đọc
    unread_rows = db.scalars(
        select(TelegramMessage).where(
            TelegramMessage.chat_id == target_chat_id,
            TelegramMessage.direction == "INBOUND",
            TelegramMessage.is_read.is_(False),
        )
    ).all()
    for row in unread_rows:
        row.is_read = True

    outbound = TelegramMessage(
        chat_id=target_chat_id,
        customer_id=body.customer_id,
        direction="OUTBOUND",
        text=reply_text,
        is_read=True,
    )
    db.add(outbound)
    db.commit()
    from app.services import inbox_events  # Live Chat (D-102)
    inbox_events.broker.publish(inbox_events.message_event(outbound, "Bot / Hệ thống"))
    return {"ok": True, "id": outbound.id, "chat_id": target_chat_id}


class MarkMessagesReadRequest(BaseModel):
    customer_id: Optional[int] = None
    mark_all: bool = False


@router.post("/messages/mark-read", dependencies=[Depends(require_telegram_admin)])
def mark_telegram_messages_read(
    body: MarkMessagesReadRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if not body.mark_all and body.customer_id is None:
        raise HTTPException(status_code=400, detail="Cần truyền customer_id hoặc mark_all=true")
    query = select(TelegramMessage).where(
        TelegramMessage.direction == "INBOUND",
        TelegramMessage.is_read.is_(False),
    )
    if not body.mark_all and body.customer_id is not None:
        query = query.where(TelegramMessage.customer_id == body.customer_id)
    rows = db.scalars(query).all()
    for row in rows:
        row.is_read = True
    db.commit()
    return {"ok": True, "marked_count": len(rows)}


# --- Endpoints: Báo cáo ngân sách hàng ngày cho khách hàng ---


class DailyReportConfigUpdate(BaseModel):
    enabled: bool
    send_time: str = Field(..., pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    # D-127: giờ gửi tin tổng kết Admin. Bỏ trống/không gửi trường = giữ giá trị đang lưu; "" = về mặc định D-126.
    admin_summary_time: Optional[str] = Field(None, pattern=r"^(?:|(?:[01]\d|2[0-3]):[0-5]\d)$")
    min_updated_ratio_pct: Optional[int] = Field(None, ge=0, le=100, strict=True)  # D-131
    notify_staff_chat_id: Optional[str] = Field(None, max_length=32)
    staff_reminder_enabled: Optional[bool] = Field(None, strict=True)  # D-132
    staff_reminder_time: Optional[str] = Field(None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class DailyReportTestRequest(BaseModel):
    customer_id: int


@router.get("/daily-report/config", dependencies=[Depends(require_telegram_admin)])
def get_daily_report_config(db: Session = Depends(get_db)) -> dict[str, Any]:
    cfg = get_telegram_daily_report_config(db)
    elig = eligible_customers(db)
    from app.models.customer import Customer as _Customer
    from app.services.daily_customer_report import _waiting_customer_ids
    today = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date().isoformat()
    waiting = [{"id": cid, "name": c.name} for cid in _waiting_customer_ids(db, today) if (c := db.get(_Customer, cid))]
    return {
        **cfg,
        "waiting_sheet_update": waiting,  # D-120: WAITING_SHEET_UPDATE hôm nay (chưa gửi/chưa lọc)
        "paused_customers": [{"id": c.id, "name": c.name} for c in daily_customer_report.paused_customers(db)],  # D-131
        "eligible_customers": [
            {
                "id": c.id,
                "name": c.name,
                "telegram_username": c.telegram_username,
                "telegram_chat_id": c.telegram_chat_id,
                "sheet_view_url": report_sheet_url(c),
                "missing_sheet_link": False,
            }
            for c in elig
        ],
    }


@router.put("/daily-report/config", dependencies=[Depends(require_telegram_admin)])
def update_daily_report_config(body: DailyReportConfigUpdate, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        saved = save_telegram_daily_report_config(
            db, enabled=body.enabled, send_time=body.send_time, admin_summary_time=body.admin_summary_time,
            min_updated_ratio_pct=body.min_updated_ratio_pct, notify_staff_chat_id=body.notify_staff_chat_id,
            staff_reminder_enabled=body.staff_reminder_enabled, staff_reminder_time=body.staff_reminder_time,
        )
    except AppSettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    db.commit()
    return saved


class RealtimeMonitorConfigUpdate(BaseModel):
    usdt_trc20_address: str = ""
    bank_bin: str = ""
    bank_name: str = ""
    bank_account_number: str = ""
    bank_account_holder: str = ""
    bank_transfer_note: str = ""
    cron_enabled: bool = True
    cron_interval_minutes: int = 5
    cron_active_start: str = "07:00"
    cron_active_end: str = "23:59"


@router.get("/realtime-config", dependencies=[Depends(require_telegram_admin)])
def get_realtime_config(db: Session = Depends(get_db)) -> dict[str, Any]:
    return get_realtime_monitor_config(db)


@router.put("/realtime-config", dependencies=[Depends(require_telegram_admin)])
def update_realtime_config(
    body: RealtimeMonitorConfigUpdate,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.jobs.scheduler import reschedule_realtime_monitor_job

    try:
        saved = save_realtime_monitor_config(db, body.model_dump())
    except AppSettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    db.commit()
    reschedule_realtime_monitor_job(saved["cron_interval_minutes"])
    return saved


@router.get("/daily-report/preview", dependencies=[Depends(require_telegram_admin)])
def preview_daily_report(customer_id: int = Query(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.models.customer import Customer

    cust = db.get(Customer, customer_id)
    if cust is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy khách hàng.")
    data = build_customer_daily_report(db, cust, sync_sheet=False)
    return {
        "data": data,
        "html": format_customer_daily_report_html(data),
    }


@router.post("/daily-report/test", dependencies=[Depends(require_telegram_admin)])
def send_test_daily_report(body: DailyReportTestRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.models.customer import Customer

    cust = db.get(Customer, body.customer_id)
    if cust is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy khách hàng.")
    chat_id = (cust.telegram_chat_id or "").strip()
    username = (cust.telegram_username or "").strip().lstrip("@")
    if not chat_id or not username:
        raise HTTPException(status_code=400, detail="Khách hàng chưa có đủ Telegram Chat ID và @username.")

    data = build_customer_daily_report(db, cust, sync_sheet=False)
    html_msg = format_customer_daily_report_html(data)
    connector = get_configured_telegram_connector(db)
    try:
        res = connector.send_message(chat_id, html_msg, parse_mode="HTML")
    except (TelegramAPIError, TelegramDeliveryPaused) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    # D-120: gửi tay cũng khóa "1 tin/khách/ngày" để lượt gửi tự động/gửi bù không gửi đúp.
    today = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date().isoformat()
    if not _already_queued_today(db, today, cust.id, chat_id):
        db.add(AuditLog(actor="web_manual_send", action=DAILY_REPORT_AUDIT_ACTION, entity_type="customer",
                        entity_id=f"{today}:{cust.id}:{chat_id}", detail={"manual": True, "chat_id": chat_id}))
        db.commit()
    return {"success": True, "customer_id": cust.id, "chat_id": chat_id, "result": res, "html": html_msg}


# --- Gửi tin cho khách phụ trách (staff có can_send_telegram + admin) ---

_can_send = require_permission("can_send_telegram")


class CustomerMessageRequest(BaseModel):
    model_config = {"extra": "forbid"}  # không bao giờ nhận chat_id từ client

    customer_id: int = Field(gt=0)
    type: customer_messages.MessageType
    report_date: date | None = None
    text: str | None = Field(default=None, max_length=customer_messages.MAX_TEXT_LENGTH)


class CustomerMessageSendRequest(CustomerMessageRequest):
    preview_digest: str | None = Field(default=None, max_length=64)


def _scoped_customer(db: Session, staff: StaffUser, customer_id: int) -> Customer:
    scope = resolve_staff_scope(db, staff)
    # Kiểm tra phạm vi trước khi tra DB để không lộ khách nào tồn tại.
    if not scope["is_admin"] and customer_id not in scope["customer_ids"]:
        raise HTTPException(403, "Khách hàng không thuộc phạm vi bạn phụ trách.")
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(404, "Không tìm thấy khách hàng.")
    return customer


def _message_http_error(exc: customer_messages.MessageError) -> HTTPException:
    headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
    return HTTPException(exc.status_code, exc.detail, headers=headers)


@router.get("/customer-messages/customers")
def list_message_customers(
    staff: StaffUser = Depends(_can_send), db: Session = Depends(get_db)
) -> list[dict[str, Any]]:
    scope = resolve_staff_scope(db, staff)
    query = select(Customer).where(Customer.is_active.is_(True)).order_by(Customer.name)
    if not scope["is_admin"]:
        query = query.where(Customer.id.in_(scope["customer_ids"]))
    return [
        {
            "id": c.id,
            "name": c.name,
            "connected": bool((c.telegram_chat_id or "").strip()),
            "has_public_sheet": bool((c.public_sheet_url or "").strip()),
        }
        for c in db.scalars(query)
    ]


@router.get("/customer-messages/topup-candidates")
def list_topup_candidates(
    customer_id: Optional[int] = Query(default=None, gt=0),
    staff: StaffUser = Depends(_can_send), db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Đối chiếu số dư Sheet với chi tiêu Meta hôm nay cho các khách trong phạm vi người gọi."""
    if customer_id is not None:
        customers = [_scoped_customer(db, staff, customer_id)]
    else:
        scope = resolve_staff_scope(db, staff)
        query = select(Customer).where(Customer.is_active.is_(True)).order_by(Customer.name)
        if not scope["is_admin"]:
            query = query.where(Customer.id.in_(scope["customer_ids"]))
        customers = list(db.scalars(query))
    return {
        "items": topup_reconciliation.reconcile_customers(db, customers),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/customer-messages/history")
def list_message_history(
    staff: StaffUser = Depends(_can_send), db: Session = Depends(get_db)
) -> list[dict[str, Any]]:
    scope = resolve_staff_scope(db, staff)
    return customer_messages.recent_sends(db, staff, None if scope["is_admin"] else scope["customer_ids"])


@router.post("/customer-messages/preview")
def preview_customer_message(
    body: CustomerMessageRequest, staff: StaffUser = Depends(_can_send), db: Session = Depends(get_db)
) -> dict[str, Any]:
    customer = _scoped_customer(db, staff, body.customer_id)
    try:
        return customer_messages.build_preview(db, customer, body.type, body.report_date, body.text)
    except customer_messages.MessageError as exc:
        raise _message_http_error(exc) from None


@router.post("/customer-messages/send")
def send_customer_message(
    body: CustomerMessageSendRequest, staff: StaffUser = Depends(_can_send), db: Session = Depends(get_db)
) -> dict[str, Any]:
    customer = _scoped_customer(db, staff, body.customer_id)
    try:
        return customer_messages.send_message(
            db, staff, customer, body.type, body.report_date, body.preview_digest, body.text
        )
    except customer_messages.MessageError as exc:
        raise _message_http_error(exc) from None


# --- Theo dõi thành viên nhóm công ty (chỉ admin) ---


class WatchedGroup(BaseModel):
    group_chat_id: str = Field(pattern=r"^-\d{5,20}$")
    title: str = Field(default="", max_length=120)
    auto_remind: bool = False


class GroupWatchConfigUpdate(BaseModel):
    groups: list[WatchedGroup] = Field(default_factory=list, max_length=50)


@router.get("/group-watch/config", dependencies=[Depends(require_telegram_admin)])
def read_group_watch(db: Session = Depends(get_db)) -> dict[str, Any]:
    return group_watch.describe(db)


@router.put("/group-watch/config", dependencies=[Depends(require_telegram_admin)])
def update_group_watch(body: GroupWatchConfigUpdate, db: Session = Depends(get_db)) -> dict[str, Any]:
    group_watch.save_config(db, [group.model_dump() for group in body.groups])
    db.commit()
    webhook_note = group_watch.refresh_webhook(db)
    return {**group_watch.describe(db), "webhook_note": webhook_note}


@router.post("/group-watch/check", dependencies=[Depends(require_telegram_admin)])
def check_group_watch(db: Session = Depends(get_db)) -> dict[str, Any]:
    return group_watch.run_group_watch(db)


# --- Quản lý nhóm bot đã ghi nhận (chỉ admin) ---


def telegram_admin_actor(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_tg_optional_bearer),
    db: Session = Depends(get_db),
) -> str:
    """Như require_telegram_admin, trả thêm tên tác nhân để ghi audit."""
    require_telegram_admin(request, credentials, db)
    if credentials is not None and credentials.scheme.lower() == "bearer":
        return f"web:{get_current_staff(credentials, db).username}"[:64]
    return "web:admin"


# --- D-130: kiểm tra / gửi lại báo cáo ngày khi nhân viên nhập số liệu trễ (chỉ admin) ---


class DailyReportResendRequest(BaseModel):
    include_already_sent: bool = Field(default=False, strict=True)


@router.post("/daily-report/check-sheets", dependencies=[Depends(require_telegram_admin)])
def check_daily_report_sheets(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Chỉ đọc Sheet khách xem; không gửi tin Telegram nào."""
    return daily_customer_report.check_daily_report_sheets(db)


@router.post("/daily-report/resend-updated")
def resend_updated_daily_report(body: Optional[DailyReportResendRequest] = None, actor: str = Depends(telegram_admin_actor),
                                db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        return daily_customer_report.resend_updated_daily_report(
            db, actor=actor, include_already_sent=bool(body and body.include_already_sent))
    except (daily_customer_report.DailyReportBusy, TelegramDeliveryPaused) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


class GroupAutoRemindUpdate(BaseModel):
    enabled: bool = Field(strict=True)


class GroupConfigure(BaseModel):
    mode: Literal["dedicated", "shared", "internal"]
    customer_id: Optional[int] = Field(default=None, ge=1)


def _group_action(call) -> dict[str, Any]:
    try:
        return call()
    except group_admin.GroupNotFound:
        raise HTTPException(status_code=404, detail="Không tìm thấy nhóm Telegram.") from None
    except group_admin.GroupRefused as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/groups", dependencies=[Depends(require_telegram_admin)])
def list_telegram_groups(db: Session = Depends(get_db)) -> dict[str, Any]:
    return group_admin.list_groups(db, get_configured_telegram_connector(db))


@router.patch("/groups/{group_id}/auto-remind")
def toggle_group_auto_remind(
    group_id: int, body: GroupAutoRemindUpdate,
    actor: str = Depends(telegram_admin_actor), db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _group_action(lambda: group_admin.set_auto_remind(db, str(group_id), body.enabled, actor))


@router.post("/groups/{group_id}/configure")
def configure_telegram_group(
    group_id: int, body: GroupConfigure,
    actor: str = Depends(telegram_admin_actor), db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _group_action(lambda: group_admin.configure(
        db, get_configured_telegram_connector(db), str(group_id), body.mode, body.customer_id, actor))


@router.post("/groups/{group_id}/reset")
def reset_telegram_group(
    group_id: int, actor: str = Depends(telegram_admin_actor), db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _group_action(lambda: group_admin.reset(
        db, get_configured_telegram_connector(db), str(group_id), actor))


class BindingResolve(BaseModel):
    tg_user_id: str = Field(pattern=r"^[1-9]\d{0,19}$")
    action: Literal["bind_primary", "bind_secondary", "ignore"]
    customer_id: Optional[int] = Field(default=None, ge=1)

    @field_validator("tg_user_id", mode="before")
    @classmethod
    def normalize_user_id(cls, value: Any) -> Any:
        return str(value) if type(value) is int else value


@router.get("/unsynced", dependencies=[Depends(require_telegram_admin)])
def list_unsynced_members(db: Session = Depends(get_db)) -> dict[str, Any]:
    return telegram_sync.list_unsynced(db, get_configured_telegram_connector(db))


@router.post("/remind-next")
def remind_next_member(
    actor: str = Depends(telegram_admin_actor), db: Session = Depends(get_db),
) -> dict[str, Any]:
    message = telegram_sync.remind_next(db, get_configured_telegram_connector(db), manual=True)
    return {"message": group_admin._plain(message)}


@router.post("/bindings/resolve")
def resolve_telegram_binding(
    body: BindingResolve, actor: str = Depends(telegram_admin_actor), db: Session = Depends(get_db),
) -> dict[str, Any]:
    connector = get_configured_telegram_connector(db)
    if not any(item["tg_user_id"] == body.tg_user_id for item in telegram_sync.list_unsynced(db, connector)["items"]):
        raise HTTPException(status_code=409, detail="Thành viên không còn trong danh sách chờ. Hãy tải lại.")
    if body.action == "ignore":
        ok, text = telegram_binding.ignore_user(db, body.tg_user_id, actor)
    else:
        if body.customer_id is None:
            raise HTTPException(status_code=422, detail="Chưa chọn khách hàng.")
        ok, text = telegram_binding.bind_customer(
            db, connector, user_id=body.tg_user_id, customer_id=body.customer_id, actor=actor,
            slot="primary" if body.action == "bind_primary" else "secondary", allow_observed=True)
    if not ok:
        raise HTTPException(status_code=400, detail=group_admin._plain(text))
    synced = telegram_binding.sync_approval_cards(db, connector, body.tg_user_id, text)
    return {"ok": True, "message": group_admin._plain(text), "card_synced": synced}


class BindingCreateCustomer(BaseModel):
    """D-119: tạo khách mới ngay từ một dòng /unsynced (chỉ OWNER/ADMIN)."""
    tg_user_id: str = Field(pattern=r"^[1-9]\d{0,19}$")
    name: str = Field(min_length=1, max_length=255)
    team_id: Optional[int] = Field(default=None, ge=1)
    fee_percent: Decimal = Field(default=Decimal("5"), ge=0, le=100, max_digits=7, decimal_places=2)
    currency: Literal["VND", "USD"] = "VND"
    public_sheet_url: Optional[str] = Field(default=None, max_length=1024)
    internal_sheet_url: Optional[str] = Field(default=None, max_length=1024)

    @field_validator("tg_user_id", mode="before")
    @classmethod
    def normalize_user_id(cls, value: Any) -> Any:
        return str(value) if type(value) is int else value

    @field_validator("public_sheet_url", "internal_sheet_url")
    @classmethod
    def validate_sheet(cls, value: Optional[str]) -> Optional[str]:
        clean = (value or "").strip()
        if not clean:
            return None
        from app.connectors.sheets import parse_spreadsheet_url
        parse_spreadsheet_url(clean)
        return clean


@router.post("/bindings/create-customer")
def create_customer_from_unsynced(
    body: BindingCreateCustomer, actor: str = Depends(telegram_admin_actor), db: Session = Depends(get_db),
) -> dict[str, Any]:
    """1 transaction: tạo Customer + gắn Telegram ID/username + (bind_customer ghi AuditLog 'đã gắn' → hết khỏi hàng đợi)."""
    from app.models.team import Team
    from app.services import accounts as account_service

    connector = get_configured_telegram_connector(db)
    # ID/username lấy từ hàng đợi phía server, không tin giá trị client gửi.
    item = next((i for i in telegram_sync.list_unsynced(db, connector)["items"] if i["tg_user_id"] == body.tg_user_id), None)
    if item is None:
        raise HTTPException(status_code=409, detail="Thành viên không còn trong danh sách chờ. Hãy tải lại.")
    if body.team_id is not None and db.get(Team, body.team_id) is None:
        raise HTTPException(status_code=422, detail="Team không tồn tại.")
    try:
        customer = account_service.create_customer(
            db, body.name, telegram_chat_id=None, actor=actor,
            fee_rate=(body.fee_percent / Decimal(100)).quantize(Decimal("0.0001")),
        )
    except account_service.AccountError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    customer.team_id = body.team_id
    customer.public_sheet_url = body.public_sheet_url
    if body.public_sheet_url:
        customer.public_sheet_url_source = "MANUAL"
    customer.internal_sheet_url = body.internal_sheet_url
    db.add(AuditLog(actor=actor, action="customer_created_from_unsynced", entity_type="customer", entity_id=str(customer.id),
                    detail={"telegram_user_id": body.tg_user_id, "team_id": body.team_id,
                            "fee_percent": str(body.fee_percent), "default_currency": body.currency}))
    ok, text = telegram_binding.bind_customer(
        db, connector, user_id=body.tg_user_id, customer_id=customer.id, actor=actor, slot="primary", allow_observed=True)
    if not ok:
        db.rollback()  # chưa commit → không để lại khách mồ côi
        raise HTTPException(status_code=400, detail=group_admin._plain(text))
    synced = telegram_binding.sync_approval_cards(db, connector, body.tg_user_id, text)
    return {"ok": True, "customer_id": customer.id, "message": f"Đã tạo khách “{customer.name}” và gắn Telegram.",
            "card_synced": synced}


class TopupReviewRequest(BaseModel):
    approve: bool = True
    # D-099: chỉ dùng cho bill AI_GROUP. Admin có thể sửa số/tiền tệ/khách trước khi duyệt.
    customer_id: Optional[int] = Field(None, ge=1)
    amount: Optional[Decimal] = None
    currency: Optional[Literal["VND", "USD", "USDT"]] = None
    confirm_duplicate: bool = False
    reason: Optional[str] = Field(None, max_length=300)
    # D-112: tỉ giá VNĐ/USDT cho bill USDT (Decimal > 0); bỏ qua với VND/USD.
    exchange_rate: Optional[Decimal] = Field(None, gt=0)


class TopupSheetRetryRequest(BaseModel):
    exchange_rate: Optional[Decimal] = Field(None, gt=0)


@router.get("/topup-submissions", dependencies=[Depends(require_telegram_admin)])
def list_topup_submissions(
    status: Optional[str] = Query(None),
    source: Optional[Literal["LEADER", "AI_GROUP"]] = Query(None),
    limit: int = Query(30, ge=1, le=100),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    from app.models.customer import Customer
    from app.models.team import Team

    q = select(TopupSubmission).order_by(desc(TopupSubmission.id)).limit(limit)
    if status:
        q = q.where(TopupSubmission.status == status.upper())
    if source:
        q = q.where(TopupSubmission.source == source)
    rows = db.scalars(q).all()
    cust_ids = {r.customer_id for r in rows if r.customer_id}
    team_ids = {r.team_id for r in rows if r.team_id}
    cust_map = {
        c.id: c.name
        for c in (db.scalars(select(Customer).where(Customer.id.in_(cust_ids))).all() if cust_ids else [])
    }
    team_map = {
        t.id: t.name
        for t in (db.scalars(select(Team).where(Team.id.in_(team_ids))).all() if team_ids else [])
    }
    group_ids = {r.group_chat_id for r in rows if r.group_chat_id}
    extra = bill_ai.list_context(db, rows)
    group_titles = {
        g.group_chat_id: g.title
        for g in (db.scalars(select(TelegramGroup).where(TelegramGroup.group_chat_id.in_(group_ids))).all() if group_ids else [])
    }
    return [
        {
            "id": r.id,
            "team_id": r.team_id,
            "team_name": team_map.get(r.team_id) if r.team_id else None,
            "customer_id": r.customer_id,
            "customer_name": cust_map.get(r.customer_id) if r.customer_id else None,
            "group_chat_id": r.group_chat_id,
            "sender_user_id": r.sender_user_id,
            "sender_username": r.sender_username,
            "caption": r.caption,
            "telegram_file_id": r.telegram_file_id,
            "txid": r.txid,
            "status": r.status,
            "reviewed_by": r.reviewed_by,
            "reviewed_at": r.reviewed_at.isoformat() if r.reviewed_at else None,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "source": r.source,
            "telegram_message_id": r.telegram_message_id,
            "amount": f"{r.amount:f}" if r.amount is not None else None,
            "currency": r.currency,
            "ai_amount": f"{r.ai_amount:f}" if r.ai_amount is not None else None,
            "ai_currency": r.ai_currency,
            "bank_or_wallet": r.bank_or_wallet,
            "transaction_ref": r.transaction_ref,
            "transfer_content": r.transfer_content,
            "ai_confidence": f"{r.ai_confidence:f}" if r.ai_confidence is not None else None,
            "ai_summary": r.ai_summary,
            "duplicate_warning": r.duplicate_warning,
            "ledger_transaction_id": r.ledger_transaction_id,
            "exchange_rate": str(r.exchange_rate) if r.exchange_rate is not None else None,
            "converted_vnd_amount": str(r.converted_vnd_amount) if r.converted_vnd_amount is not None else None,
            "sheet_sync_status": r.sheet_sync_status,
            "sheet_tab_name": r.sheet_tab_name,
            "sheet_row": r.sheet_row,
            "sheet_synced_at": r.sheet_synced_at.isoformat() if r.sheet_synced_at else None,
            "sheet_sync_error": r.sheet_sync_error,
            "has_image": bool(r.telegram_file_id),
            "group_title": group_titles.get(r.group_chat_id) if r.group_chat_id else None,
            "suggested_customer_id": r.suggested_customer_id,
            "suggested_confidence": r.suggested_confidence,
            "match_reason": r.match_reason,
            "sender_display_name": r.sender_display_name,
            **extra.get(r.id, {}),
        }
        for r in rows
    ]


@router.post("/topup-submissions/{submission_id}/review", dependencies=[Depends(require_telegram_admin)])
def review_topup_submission_endpoint(
    submission_id: int,
    body: TopupReviewRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    connector = get_configured_telegram_connector(db)
    sub = db.get(TopupSubmission, submission_id)
    if sub is not None and sub.source == "AI_GROUP":
        try:
            if body.approve:
                res = bill_ai.approve_submission(
                    db, submission_id, actor="web_admin", customer_id=body.customer_id, amount=body.amount,
                    currency=body.currency, confirm_duplicate=body.confirm_duplicate, exchange_rate=body.exchange_rate)
            else:
                res = bill_ai.reject_submission(db, submission_id, actor="web_admin", reason=body.reason)
        except bill_ai.BillError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from None
        db.commit()  # D-112: chốt duyệt + sổ cái TRƯỚC khi gọi Google; lỗi Sheet không làm mất trạng thái duyệt.
        if body.approve:
            res = {**res, **_sheet_sync_result(db, submission_id, actor="web_admin")}
        return res
    res = TelegramBotAgent.review_topup_submission(
        db,
        submission_id,
        approve=body.approve,
        actor="web_admin",
        notifier=connector,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("message") or "Không xử lý được phiếu bill")
    db.commit()
    return res


def _sheet_sync_result(db: Session, submission_id: int, *, actor: str) -> dict[str, Any]:
    sub = db.get(TopupSubmission, submission_id)
    result = sheet_bill_sync.sync_bill_to_customer_sheet(db, sub, actor=actor)
    db.commit()
    return {"sheet_sync": {"status": result["status"], "message": result["message"],
                           "tab": sub.sheet_tab_name, "row": sub.sheet_row}}


@router.post("/topup-submissions/{submission_id}/retry-sheet", dependencies=[Depends(require_telegram_admin)])
def retry_topup_sheet_sync(
    submission_id: int,
    body: Optional[TopupSheetRetryRequest] = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Ghi lại dòng lên Sheet khách xem cho bill AI đã duyệt (FAILED/SKIPPED). Đã SYNCED thì không ghi thêm."""
    sub = db.get(TopupSubmission, submission_id)
    if sub is None or sub.source != "AI_GROUP":
        raise HTTPException(status_code=404, detail="Không tìm thấy bill AI.")
    if sub.status != "APPROVED":
        raise HTTPException(status_code=409, detail="Chỉ ghi Sheet cho bill đã duyệt.")
    if body and body.exchange_rate is not None and sub.currency == "USDT" and sub.sheet_sync_status != "SYNCED":
        try:
            sub.exchange_rate, sub.converted_vnd_amount = bill_ai.convert_usdt_to_vnd(sub.amount, body.exchange_rate)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        db.add(AuditLog(actor="web_admin", action="TOPUP_BILL_RATE_SET", entity_type="topup_submission", entity_id=str(sub.id),
                        detail={"exchange_rate": str(sub.exchange_rate), "converted_vnd_amount": str(sub.converted_vnd_amount)}))
        db.commit()
    return {"ok": True, **_sheet_sync_result(db, submission_id, actor="web_admin")}


@router.get("/topup-submissions/{submission_id}/image", dependencies=[Depends(require_telegram_admin)])
def topup_submission_image(submission_id: int, db: Session = Depends(get_db)) -> Response:
    """Proxy ảnh bill qua backend: BOT_TOKEN và URL file Telegram không bao giờ ra frontend."""
    sub = db.get(TopupSubmission, submission_id)
    if sub is None or not sub.telegram_file_id:
        raise HTTPException(status_code=404, detail="Phiếu không có ảnh.")
    try:
        data = get_configured_telegram_connector(db).download_file(sub.telegram_file_id)
    except TelegramAPIError:
        raise HTTPException(status_code=502, detail="Không tải được ảnh từ Telegram.") from None
    mime = bill_ai.sniff_image_mime(data) if data else None
    if mime is None:
        raise HTTPException(status_code=404 if not data else 415, detail="Ảnh không khả dụng hoặc không phải ảnh hợp lệ.")
    return Response(content=data, media_type=mime, headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox"})


# --- Endpoints: Nhật ký hoạt động (Activity Logs) ---

@router.get("/activity-logs", dependencies=[Depends(require_telegram_admin)])
def get_activity_logs(
    limit: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    """Lấy danh sách nhật ký tương tác bot gần nhất."""
    logs = db.execute(select(TelegramActivityLog).order_by(desc(TelegramActivityLog.id)).limit(limit)).scalars().all()
    return [
        {
            "id": l.id,
            "chat_id": l.chat_id,
            "username": l.username or "Ẩn danh",
            "command": l.command,
            "response_summary": l.response_summary,
            "status": l.status,
            "created_at": l.created_at.isoformat() if l.created_at else None,
        }
        for l in logs
    ]


# --- Endpoints: Quy tắc Tự động hóa (Automation Rules) ---

@router.get("/rules", dependencies=[Depends(require_telegram_admin)])
def list_automation_rules(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    """Lấy danh sách các quy tắc tự động hóa."""
    rules = ensure_default_rules(db)
    return [
        {
            "id": r.id,
            "name": r.name,
            "rule_type": r.rule_type,
            "threshold": float(r.threshold),
            "currency": r.currency,
            "target_entity_id": r.target_entity_id,
            "action_type": r.action_type,
            "is_enabled": r.is_enabled,
            "last_triggered_at": r.last_triggered_at.isoformat() if r.last_triggered_at else None,
            "trigger_count": r.trigger_count,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rules
    ]


@router.post("/rules", dependencies=[Depends(require_telegram_admin)])
def create_automation_rule(
    req: CreateAutomationRuleRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Tạo một quy tắc tự động hóa mới."""
    rule = AutomationRule(
        name=req.name,
        rule_type=req.rule_type,
        threshold=req.threshold,
        currency=req.currency,
        target_entity_id=req.target_entity_id,
        action_type=req.action_type,
        is_enabled=req.is_enabled,
    )
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return {
        "success": True,
        "rule_id": rule.id,
        "message": f"Đã tạo quy tắc '{rule.name}' thành công.",
    }


@router.patch("/rules/{rule_id}", dependencies=[Depends(require_telegram_admin)])
def update_automation_rule(
    rule_id: int,
    req: UpdateAutomationRuleRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Cập nhật hoặc Bật/Tắt một quy tắc tự động hóa."""
    rule = db.execute(select(AutomationRule).where(AutomationRule.id == rule_id)).scalar_one_or_none()
    if not rule:
        raise HTTPException(status_code=404, detail="Không tìm thấy quy tắc tự động hóa")

    if req.name is not None:
        rule.name = req.name
    if req.threshold is not None:
        rule.threshold = req.threshold
    if req.currency is not None:
        rule.currency = req.currency
    if req.target_entity_id is not None:
        rule.target_entity_id = req.target_entity_id
    if req.action_type is not None:
        rule.action_type = req.action_type
    if req.is_enabled is not None:
        rule.is_enabled = req.is_enabled

    db.commit()
    return {
        "success": True,
        "rule_id": rule.id,
        "is_enabled": rule.is_enabled,
        "message": f"Đã cập nhật quy tắc '{rule.name}'.",
    }


@router.delete("/rules/{rule_id}", dependencies=[Depends(require_telegram_admin)])
def delete_automation_rule(
    rule_id: int,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Xoá một quy tắc tự động hóa."""
    rule = db.execute(select(AutomationRule).where(AutomationRule.id == rule_id)).scalar_one_or_none()
    if not rule:
        raise HTTPException(status_code=404, detail="Không tìm thấy quy tắc tự động hóa")
    db.delete(rule)
    db.commit()
    return {"success": True, "message": f"Đã xoá quy tắc '{rule.name}'."}


@router.post("/rules/run-check", dependencies=[Depends(require_telegram_admin)])
def trigger_rules_evaluation(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Kích hoạt kiểm tra thủ công toàn bộ các quy tắc tự động hoá."""
    res = evaluate_automation_rules(db)
    return {
        "success": True,
        "summary": res,
        "message": f"Đã quét {res['rules_checked']} quy tắc. Kích hoạt {res['triggered_count']} hành động.",
    }


# --- Existing Webhook & Dispatch ---

@router.post("/webhook")
async def telegram_webhook_endpoint(
    request: Request,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Tiếp nhận Telegram Update từ Webhook chính thức của Telegram có xác thực Secret Token."""
    # 1. Xác thực header X-Telegram-Bot-Api-Secret-Token bằng hmac.compare_digest trước khi đọc payload
    header_secret = (
        request.headers.get("x-telegram-bot-api-secret-token")
        or request.headers.get("X-Telegram-Bot-Api-Secret-Token")
        or ""
    )

    cfg = db.execute(
        select(TelegramBotConfig)
        .where(TelegramBotConfig.is_active == True)
        .order_by(desc(TelegramBotConfig.id))
        .limit(1)
    ).scalar_one_or_none()

    expected_secret = None
    if cfg and cfg.encrypted_webhook_secret:
        expected_secret = decrypt_token_if_encrypted(cfg.encrypted_webhook_secret) or cfg.encrypted_webhook_secret
    if not expected_secret and settings.telegram_webhook_secret:
        expected_secret = settings.telegram_webhook_secret
    db.rollback()  # Nhả kết nối chỉ đọc trước khi webhook xếp hàng chờ xử lý.

    if not expected_secret or not header_secret or not hmac.compare_digest(header_secret, expected_secret):
        raise HTTPException(
            status_code=403,
            detail="Xác thực Telegram Webhook Secret thất bại: Secret token không hợp lệ hoặc bị thiếu.",
        )

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Payload JSON không hợp lệ")

    # Giữ thứ tự xử lý update và vẫn nhận được lệnh tạm ngưng trong lúc gửi qua mạng.
    async with _webhook_update_lock:
        connector = get_configured_telegram_connector(db)
        agent = TelegramBotAgent(telegram_connector=connector)
        # D-103: lưu + đẩy SSE /inbox trước; chuyển tiếp Telegram phụ chạy nền sau khi trả 200.
        result = await run_in_threadpool(agent.process_update, db, body, True)
        scan_ids = await run_in_threadpool(queued_bill_scan_ids, db, body)
    if getattr(agent, "deferred", None):
        background.add_task(run_in_threadpool, agent.run_deferred)
    if scan_ids:  # D-099: AI đọc bill chạy sau khi trả 200, không chặn webhook
        background.add_task(bill_ai.run_bill_scan_for_messages, scan_ids)
    return {"status": "ok", "result": result}


@router.post("/dispatch", dependencies=[Depends(require_telegram_admin)])
def dispatch_command_endpoint(
    req: DispatchCommandRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Chạy lệnh bot từ giao diện quản trị.

    BẮT BUỘC đăng nhập quản trị (dependency require_telegram_admin). Trước đây quyền dựa vào chat_id do
    người gọi tự khai trong body — mà chat_id lại lộ qua /status — nên ai cũng chạy được /khoatk, /set_bm.
    """
    connector = get_configured_telegram_connector(db)
    agent = TelegramBotAgent(telegram_connector=connector)

    raw_chat_id = str(req.chat_id).strip() if req.chat_id is not None else ""
    if not raw_chat_id:
        chat_id_to_use = str(agent.telegram.admin_chat_id or "console")
    else:
        if not agent.telegram.is_chat_allowed(raw_chat_id):
            raise HTTPException(
                status_code=403,
                detail=f"Chat ID {raw_chat_id} không có trong danh sách phân quyền của nhân viên.",
            )
        chat_id_to_use = raw_chat_id

    response_text = agent.dispatch_command(db, req.command, actor=req.actor)
    # Ghi nhật ký
    try:
        log = TelegramActivityLog(
            chat_id=chat_id_to_use,
            username=req.actor,
            command=req.command,
            response_summary=response_text[:250],
            status="SUCCESS",
        )
        db.add(log)
        db.commit()
    except Exception:
        db.rollback()

    return {
        "command": req.command,
        "actor": req.actor,
        "response_text": response_text,
    }


@router.post("/test-send", dependencies=[Depends(require_telegram_admin)])
def send_test_message_endpoint(
    req: TestSendMessageRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Gửi tin nhắn thử nghiệm tới admin hoặc chat ID chỉ định."""
    if telegram_delivery_paused(db):
        raise HTTPException(status_code=409, detail="Bot đang tạm ngưng gửi tin nhắn Telegram.")
    connector = get_configured_telegram_connector(db)
    try:
        if req.chat_id:
            res = connector.send_message(req.chat_id, req.message)
        else:
            res = connector.send_admin_message(req.message)
        return {"status": "ok", "detail": res}
    except TelegramDeliveryPaused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except TelegramAPIError as exc:
        raise HTTPException(status_code=502, detail=f"Lỗi gửi tin nhắn Telegram: {str(exc)}")
