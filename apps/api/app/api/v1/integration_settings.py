"""API cấu hình tích hợp trên web — chỉ OWNER đăng nhập; không bao giờ trả lại giá trị bí mật."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.security import log_staff_action, require_owner
from app.db import get_db
from app.models.staff import StaffUser
from app.services import app_settings as store
from app.services.integration_checks import CHECKS, bootstrap_status, run_check

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/settings/integrations", tags=["integration-settings"])


class SaveRequest(BaseModel):
    values: dict[str, str | bool] = Field(..., description="khóa → giá trị mới (chỉ gửi khóa cần đổi)")


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _snapshot(db: Session) -> dict[str, Any]:
    return {"bootstrap": bootstrap_status(db), "groups": store.describe_groups(db)}


def _http(exc: store.AppSettingsError) -> HTTPException:
    if isinstance(exc, store.AppSettingsValidationError):
        return HTTPException(status_code=422, detail={"message": str(exc), "errors": exc.errors})
    return HTTPException(status_code=exc.status_code, detail=str(exc))


@router.get("")
def get_integrations(response: Response, db: Session = Depends(get_db), owner: StaffUser = Depends(require_owner)) -> dict[str, Any]:
    _no_store(response)
    return _snapshot(db)


@router.put("")
def save_integrations(
    payload: SaveRequest, response: Response, db: Session = Depends(get_db), owner: StaffUser = Depends(require_owner),
) -> dict[str, Any]:
    _no_store(response)
    try:
        keys = store.save_values(db, dict(payload.values), actor=owner.username)
        log_staff_action(db, owner, "UPDATE_INTEGRATION_SETTING", detail="Đặt: " + ", ".join(keys))  # chỉ tên khóa
        db.commit()
    except store.AppSettingsError as exc:
        db.rollback()
        # Giá trị đã áp dụng vào tiến trình trước khi lỗi commit thì phải nạp lại từ DB cho khớp.
        store.load_overrides(db)
        raise _http(exc) from exc
    except Exception:
        db.rollback()
        store.load_overrides(db)
        logger.exception("Lưu cấu hình tích hợp thất bại")
        raise HTTPException(status_code=500, detail="Không lưu được cấu hình. Chưa có gì thay đổi.") from None
    return {"saved": keys, **_snapshot(db)}


@router.delete("/{key}")
def clear_integration(
    key: str, response: Response, db: Session = Depends(get_db), owner: StaffUser = Depends(require_owner),
) -> dict[str, Any]:
    _no_store(response)
    try:
        removed = store.clear_value(db, key)
        if removed:
            log_staff_action(db, owner, "DELETE_INTEGRATION_SETTING", detail="Xóa: " + key)
        db.commit()
    except store.AppSettingsError as exc:
        db.rollback()
        raise _http(exc) from exc
    return {"removed": removed, **_snapshot(db)}


@router.post("/test/{group}")
def test_integration(
    group: str, response: Response, db: Session = Depends(get_db), owner: StaffUser = Depends(require_owner),
) -> dict[str, Any]:
    _no_store(response)
    if group not in CHECKS:
        raise HTTPException(status_code=404, detail="Nhóm này không có thao tác kiểm tra")
    return run_check(group, db)
