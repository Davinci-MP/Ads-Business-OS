"""Shared write policy; credential selection remains in existing connectors."""
from collections.abc import Iterable

from app.core.config import settings


def writes_enabled(target_ids: Iterable[str] | None = None) -> bool:
    if settings.app_env not in {"local", "production"} or not settings.meta_writes_enabled:
        return False
    allowed = settings.meta_write_allowlist
    if target_ids is None or not allowed:
        return True
    if isinstance(target_ids, str):
        target_ids = [target_ids]
    targets = {str(value).strip().removeprefix("act_").strip() for value in target_ids}
    return bool(allowed.intersection(targets))


def require_meta_write(target_ids: Iterable[str]) -> None:
    if settings.app_env not in {"local", "production"} or not settings.meta_writes_enabled:
        raise PermissionError("Ghi Meta đang bị khóa theo cấu hình máy chủ hoặc môi trường chỉ đọc.")
    if not writes_enabled(target_ids):
        raise PermissionError("Đích ghi Meta không nằm trong ADSOS_META_WRITE_ALLOWLIST_IDS.")
