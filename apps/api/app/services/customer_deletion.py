"""Xóa vĩnh viễn / khôi phục khách hàng đã vô hiệu hóa (D-129).

Chỉ xóa hẳn khách rác. Còn TKQC, giao dịch, bill hoặc chứng từ → từ chối, không cascade.
Mọi khóa ngoại trỏ tới customers.id phải được phân loại ở đây; bảng mới chưa phân loại sẽ tự CHẶN xóa.
"""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

from sqlalchemy import Table, delete, func, select, update
from sqlalchemy.orm import Session

from app.models import Approval, AuditLog, Customer, StaffUser
from app.models.app_setting import AppSetting
from app.models.base import Base
from app.models.telegram import TelegramBotConfig, TopupSubmission
from app.services import app_settings, spend_reconciliation as recon
from app.services.accounts import AccountError, _available_telegram_chat_id

# Còn bản ghi là chặn: tài chính, TKQC, bill, tài sản bàn giao và lịch sử thao tác Meta.
BLOCKING: dict[tuple[str, str], str] = {
    ("synced_ad_accounts", "customer_id"): "TKQC đang gán",
    ("ad_account_assignments", "customer_id"): "Lịch sử phân công TKQC",
    ("campaigns", "customer_id"): "Chiến dịch",
    ("ledger_transactions", "customer_id"): "Giao dịch sổ ngân sách",
    ("ledger_entries", "customer_id"): "Bút toán đối soát",
    ("manual_adjustments", "customer_id"): "Điều chỉnh thủ công",
    ("manual_reviews", "customer_id"): "Biên bản đối soát thủ công",
    ("topup_submissions", "customer_id"): "Bill/phiếu nạp tiền",
    ("usdt_transactions", "customer_id"): "Giao dịch USDT",
    ("customer_sheet_sync_runs", "customer_id"): "Lượt ghi Google Sheets (kèm bản sao lưu)",
    ("material_sales", "customer_id"): "Đơn bán vật tư",
    ("material_vias", "customer_id"): "VIA vật tư đã giao",
    ("material_ad_account_assignments", "customer_id"): "TKQC vật tư đã giao",
    ("material_buyers", "linked_customer_id"): "Người mua vật tư liên kết",
    ("inventory_items", "assigned_customer_id"): "Tài sản kho đã bàn giao",
    ("via_profiles", "client_id"): "VIA đang gắn",
    ("bm_share_requests", "customer_id"): "Yêu cầu share BM",
    ("telegram_bm_share_proposals", "customer_id"): "Đề xuất share BM qua Telegram",
    ("remote_via_commands", "customer_id"): "Lệnh VIA từ xa",
    ("extension_remote_tasks", "client_id"): "Tác vụ Extension từ xa",
    ("campaign_templates", "client_id"): "Mẫu chiến dịch riêng",
}
# Chỉ chặn khi còn hiệu lực; phần đã tắt/bằng 0 được xóa cùng khách. Không SET NULL khóa truy cập:
# khóa không gắn khách được hiểu là khóa nội bộ, sẽ mở rộng quyền.
BLOCKING_WHILE_LIVE: dict[tuple[str, str], tuple[str, str]] = {
    ("account_customer_links", "customer_id"): ("active", "TKQC dùng chung đang gán"),
    ("sheet_report_customer_links", "customer_id"): ("active", "Liên kết Sheet báo cáo đang bật"),
    ("extension_access_keys", "customer_id"): ("is_active", "Khóa Extension đang bật"),
    ("extension_client_keys", "client_id"): ("is_active", "Client Key đang bật"),
    ("client_balances", "customer_id"): ("amount", "Số dư ngân sách khác 0"),
}
# Cấu hình riêng của khách, vô nghĩa khi khách không còn.
OWNED: set[tuple[str, str]] = {
    ("staff_customer_assignments", "customer_id"),
    ("client_bm_preferences", "client_id"),
    ("customer_ad_habit_profiles", "customer_id"),
}
# Lịch sử vận hành: giữ bản ghi, chỉ bỏ tham chiếu.
DETACHED: set[tuple[str, str]] = {
    ("telegram_messages", "customer_id"),
    ("client_tasks", "customer_id"),
    ("realtime_alert_logs", "customer_id"),
}
_SPEND_KEYS = ("meta_spend", "meta_spend_vnd", "sheet_spend", "sheet_spend_vnd", "internal_sheet_spend_vnd")


class CustomerNotFound(AccountError):
    pass


class CustomerConflict(AccountError):
    """Thao tác bị từ chối vì trạng thái hoặc dữ liệu đang ràng buộc (HTTP 409)."""


def customer_references() -> list[tuple[Table, str]]:
    return [(table, column.name) for table in Base.metadata.sorted_tables for column in table.columns
            if any(fk.target_fullname == "customers.id" for fk in column.foreign_keys)]


def _count(session: Session, table: Table, *where: Any) -> int:
    return session.scalar(select(func.count()).select_from(table).where(*where)) or 0


def _has_spend(entry: Any) -> bool:
    for key in _SPEND_KEYS if isinstance(entry, dict) else ():
        raw = entry.get(key)
        if raw in (None, ""):
            continue
        try:
            if Decimal(str(raw)) != 0:
                return True
        except InvalidOperation:
            return True  # không đọc được số → không đoán là 0
    return False


def _recon_caches(session: Session, customer_id: int) -> dict[str, dict[str, Any]]:
    keys = session.scalars(select(AppSetting.key).where(AppSetting.key.startswith("spend_recon_summary"))).all()
    loaded = {key: recon._load_json_setting(session, key, {}) for key in keys}
    return {key: cache for key, cache in loaded.items() if isinstance(cache, dict) and str(customer_id) in cache}


def deletion_blockers(session: Session, customer_id: int) -> list[tuple[str, int]]:
    """[(nhãn tiếng Việt, số bản ghi)] đang ngăn xóa vĩnh viễn."""
    found: list[tuple[str, int]] = []
    for table, name in customer_references():
        key, column = (table.name, name), table.c[name]
        if key in OWNED or key in DETACHED:
            continue
        where = [column == customer_id]
        if key in BLOCKING_WHILE_LIVE:
            flag, label = BLOCKING_WHILE_LIVE[key]
            where.append(table.c[flag] != 0 if flag == "amount" else table.c[flag].is_(True))
        else:
            label = BLOCKING.get(key, f"Dữ liệu liên quan ({table.name})")
        if count := _count(session, table, *where):
            found.append((label, count))
    suggested = _count(session, TopupSubmission.__table__, TopupSubmission.suggested_customer_id == customer_id,
                       TopupSubmission.customer_id.is_(None), TopupSubmission.status == "PENDING")
    if suggested:
        found.append(("Bill chờ duyệt được gợi ý cho khách", suggested))
    months = sum(_has_spend(cache[str(customer_id)]) for cache in _recon_caches(session, customer_id).values())
    if months:
        found.append(("Kỳ đối soát đã ghi nhận chi tiêu", months))
    return found


def _forget_soft_references(session: Session, customer_id: int, actor: str) -> None:
    """Gỡ ID khỏi JSON không có khóa ngoại. SQLite có thể cấp lại ID cũ, khi đó khách mới sẽ thừa hưởng quyền và phí."""
    for user in session.scalars(select(StaffUser)):
        ids = user.assigned_customer_ids or []
        if customer_id in {int(x) for x in ids}:
            user.assigned_customer_ids = [x for x in ids if int(x) != customer_id]
    for config in session.scalars(select(TelegramBotConfig).where(TelegramBotConfig.staff_customer_scope.is_not(None))):
        from app.services.telegram_bot import parse_staff_customer_scope

        scope = parse_staff_customer_scope(config.staff_customer_scope)
        if any(customer_id in item["customer_ids"] for item in scope.values()):
            for item in scope.values():
                item["customer_ids"] = [x for x in item["customer_ids"] if x != customer_id]
            config.staff_customer_scope = json.dumps(scope, ensure_ascii=False)

    # Ghi thẳng dòng app_settings: _save_monthly_dict tự commit, sẽ phá transaction xóa khách.
    fees = app_settings._load_monthly_dict(session, app_settings.CUSTOMER_FEE_BY_MONTH_KEY)
    if any(str(customer_id) in month for month in fees.values()):
        for month in fees.values():
            month.pop(str(customer_id), None)
        row = session.get(AppSetting, app_settings.CUSTOMER_FEE_BY_MONTH_KEY)
        row.encrypted_value, row.updated_by = app_settings._encrypt(json.dumps(fees)), actor
    for key, cache in _recon_caches(session, customer_id).items():
        cache.pop(str(customer_id))
        recon._save_json_setting(session, key, cache, actor=actor)
    broadcast = app_settings.get_daily_broadcast_config(session)
    if customer_id in broadcast["customer_ids"]:
        broadcast["customer_ids"].remove(customer_id)
        app_settings.save_daily_broadcast_config(session, broadcast, updated_by=actor)


def _get_locked(session: Session, customer_id: int) -> Customer:
    customer = session.scalar(select(Customer).where(Customer.id == customer_id).with_for_update())
    if customer is None:
        raise CustomerNotFound("Không tìm thấy khách hàng")
    return customer


def permanently_delete_customer(session: Session, customer_id: int, *, actor: str, reason: str) -> dict[str, Any]:
    """Xóa hẳn khách rác trong transaction của caller (caller commit/rollback)."""
    customer = _get_locked(session, customer_id)
    if customer.is_active:
        raise CustomerConflict("Khách đang hoạt động. Hãy vô hiệu hóa trước khi xóa vĩnh viễn.")
    blockers = deletion_blockers(session, customer_id)
    if blockers:
        lines = "\n".join(f"• {label}: {count}" for label, count in blockers)
        raise CustomerConflict(f"Không thể xóa vĩnh viễn khách {customer.name} vì còn dữ liệu đang gắn:\n{lines}")

    removed: dict[str, int] = {}
    detached: dict[str, int] = {}
    for table, name in customer_references():
        mine = table.c[name] == customer_id
        if not (count := _count(session, table, mine)):
            continue
        if (table.name, name) in DETACHED:
            session.execute(update(table).where(mine).values({name: None}))
            detached[table.name] = count
        else:  # đã qua deletion_blockers: chỉ còn cấu hình riêng hoặc bản ghi đã tắt/bằng 0
            session.execute(delete(table).where(mine))
            removed[table.name] = count
    session.execute(update(TopupSubmission.__table__).where(
        TopupSubmission.suggested_customer_id == customer_id).values(suggested_customer_id=None))
    session.execute(update(Approval.__table__).where(
        Approval.entity_type == "CUSTOMER_SHEET_SCHEDULE", Approval.entity_id == str(customer_id),
        Approval.status.in_(("PENDING", "APPROVED"))).values(status="REVOKED"))
    _forget_soft_references(session, customer_id, actor)

    result = {"customer_id": customer_id, "name": customer.name}
    session.add(AuditLog(actor=actor, action="customer_permanently_deleted", entity_type="customer",
                         entity_id=str(customer_id),
                         detail={"id": customer_id, "name": customer.name, "reason": reason,
                                 "removed": removed, "detached": detached}))
    session.delete(customer)
    session.flush()
    return result


def restore_customer(session: Session, customer_id: int, *, actor: str) -> Customer:
    """Bật lại khách. Không tự gán lại TKQC và không tự duyệt lại lịch ghi Sheets đã thu hồi."""
    customer = _get_locked(session, customer_id)
    if customer.is_active:
        return customer
    try:
        _available_telegram_chat_id(session, customer.telegram_chat_id, customer_id)
    except AccountError as exc:
        raise CustomerConflict(f"Không thể khôi phục: {exc}") from exc
    customer.is_active = True
    session.add(AuditLog(actor=actor, action="customer_restored", entity_type="customer",
                         entity_id=str(customer_id), detail={"id": customer_id, "name": customer.name}))
    session.flush()
    return customer
