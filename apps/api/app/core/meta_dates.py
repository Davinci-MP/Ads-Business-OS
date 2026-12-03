from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def vn_now(now: datetime | None = None) -> datetime:
    value = now or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(VN_TZ)


def matches_period(row: dict, field: str, since: date, until: date) -> bool:
    return (str(row.get(f"{field}_date_start") or "") == since.isoformat()
            and str(row.get(f"{field}_date_stop") or "") == until.isoformat())
