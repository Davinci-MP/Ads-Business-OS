"""Phân tích & báo cáo từ Sheets đối soát + SMIT Sync + Kho nguyên liệu (D-118). Chỉ OWNER/ADMIN."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.security import require_owner
from app.db import get_db
from app.models.staff import StaffUser
from app.services import analytics as svc

router = APIRouter(tags=["analytics"])


@router.get("/analytics/overview")
def analytics_overview(
    days: int = Query(30),
    currency: str = Query("VND", min_length=3, max_length=4, pattern="^[A-Za-z]{3,4}$"),
    db: Session = Depends(get_db),
    user: StaffUser = Depends(require_owner),
) -> dict[str, Any]:
    if days not in svc.ALLOWED_DAYS:
        raise HTTPException(status_code=400, detail="days phải là 7, 30, 90 hoặc 365.")
    return svc.overview(db, days, currency.upper(), include_materials=True)
