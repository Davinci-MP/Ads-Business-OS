"""Đối chiếu nội bộ khách thiếu dòng hôm qua trên Sheet với chi tiêu theo ngày đã có trong DB (D-132).

CHỈ để cảnh báo nội bộ "nghi quên nhập": chỉ đọc DB, không gọi Meta API, và không trả về số tiền để không thể lọt vào tin gửi khách.
Chỉ tin số ĐÃ XÁC MINH của đúng ngày. Số SMIT Ads Check (`total_spend`) là tổng lũy kế không có ngày nên không dùng để suy ra chi tiêu hôm qua.
"""
from __future__ import annotations

from datetime import date, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models.customer import Customer
from app.models.shared_account import CampaignSpendBatch
from app.models.via import SyncedAdAccount
from app.services.customer_campaign_spend import customer_account_filter, customer_campaign_spend, member_ids

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
POSSIBLE_MISSING_INPUT = "POSSIBLE_MISSING_INPUT"  # DB có chi tiêu > 0 của ngày đó
NO_SPEND = "NO_SPEND"                              # mọi TKQC đều có số 0 chốt sau khi hết ngày
UNKNOWN = "UNKNOWN"                                # thiếu TKQC/dữ liệu, hoặc số 0 lấy khi ngày chưa kết thúc


def _after_day(stamp, day: date) -> bool:
    return stamp is not None and (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).astimezone(VN_TZ).date() > day


def cross_check_spend(db: Session, customers: list[Customer], day: date) -> dict[int, str]:
    """{customer_id: trạng thái đối chiếu} cho `day`."""
    if not customers:
        return {}
    from app.services.topup_reconciliation import _clean_act, _today_snapshots  # tránh import vòng với daily_customer_report

    accounts = db.scalars(select(SyncedAdAccount).options(selectinload(SyncedAdAccount.customer_links)).where(
        customer_account_filter([c.id for c in customers]))).all()
    with_batches = set(db.scalars(select(CampaignSpendBatch.account_id).where(
        CampaignSpendBatch.account_id.in_([a.id for a in accounts])).distinct()))
    snapshots = _today_snapshots(db, accounts, day.isoformat())
    result = {}
    for customer in customers:
        owned = [a for a in accounts if customer.id in member_ids(a)]
        spent, settled = False, bool(owned)
        for account in owned:
            if account.id in with_batches or any(link.active for link in account.customer_links):
                split = customer_campaign_spend(db, account, customer.id, day, day)  # TKQC chung: chỉ tính campaign của khách này
                spent |= any(amount > 0 for amount in split.by_currency.values())
                settled &= split.complete and not split.unassigned and _after_day(split.as_of, day)
            else:
                snapshot = snapshots.get((_clean_act(account), customer.id))
                spent |= snapshot is not None and snapshot.spend_amount > 0
                settled &= snapshot is not None and _after_day(snapshot.snapshot_at, day)
        result[customer.id] = POSSIBLE_MISSING_INPUT if spent else NO_SPEND if settled else UNKNOWN
    return result
