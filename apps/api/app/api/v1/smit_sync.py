"""POST /adscheck/smit-sync: nhận dữ liệu TKQC từ Extension cầu nối SMIT Ads Check V6 (D-108)."""
from __future__ import annotations

import hmac
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db import get_db
from app.services import smit_sync as svc

router = APIRouter(prefix="/adscheck", tags=["adscheck-smit"])
_bearer = HTTPBearer(auto_error=False)


class SmitSyncBody(BaseModel):
    accounts: list[svc.SmitAccountIn] = Field(default_factory=list, max_length=svc.MAX_ACCOUNTS)
    csv_text: Optional[str] = Field(None, max_length=svc.MAX_CSV_BYTES, description="Bảng copy/CSV từ SMIT (dự phòng)")
    source: str = Field("extension", max_length=32)


def smit_actor(request: Request, credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
               db: Session = Depends(get_db)) -> str:
    """X-Bridge-Token khớp ADSOS_SMIT_BRIDGE_TOKEN, hoặc Bearer của OWNER/ADMIN. Key Extension khách/nhân viên KHÔNG đủ quyền."""
    supplied = (request.headers.get("x-bridge-token") or "").strip()
    expected = (settings.smit_bridge_token or "").strip()
    if supplied:
        if expected and hmac.compare_digest(supplied.encode(), expected.encode()):
            return "smit-bridge"
        raise HTTPException(401, "Bridge Token không hợp lệ.")
    if credentials is not None and credentials.scheme.lower() == "bearer":
        from app.core.security import get_current_staff, is_admin_staff

        user = get_current_staff(credentials, db)
        if not is_admin_staff(user):
            raise HTTPException(403, "Chỉ OWNER/ADMIN được đồng bộ TKQC từ SMIT.")
        return user.username
    raise HTTPException(401, "Thiếu X-Bridge-Token hoặc phiên đăng nhập Admin.")


@router.post("/smit-sync")
def smit_sync(body: SmitSyncBody, actor: str = Depends(smit_actor), db: Session = Depends(get_db)) -> dict[str, Any]:
    items = list(body.accounts)
    if body.csv_text:
        try:
            items += svc.parse_csv(body.csv_text)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    if len(items) > svc.MAX_ACCOUNTS:
        raise HTTPException(413, f"Tối đa {svc.MAX_ACCOUNTS} tài khoản mỗi lần đồng bộ.")
    if not items:
        raise HTTPException(422, "Không có tài khoản nào để đồng bộ.")
    return {"ok": True, **svc.sync_accounts(db, items, actor=actor)}


def admin_user(credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer), db: Session = Depends(get_db)) -> None:
    """Phải đăng nhập (401) và là OWNER/ADMIN (403); không dùng local bypass hay Key Extension."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(401, "Bạn chưa đăng nhập.")
    from app.core.security import get_current_staff, is_admin_staff

    if not is_admin_staff(get_current_staff(credentials, db)):
        raise HTTPException(403, "Chỉ OWNER/ADMIN được tải gói SMIT Bridge.")


@router.get("/smit-bridge-extension/download", dependencies=[Depends(admin_user)])
def download_smit_bridge() -> Response:
    """Gói .zip của extension `smit-crm-bridge` (không chứa test; không chứa Bridge Token)."""
    from app.core.extension_bundle import build_smit_bridge_zip

    try:
        content, filename = build_smit_bridge_zip()
    except FileNotFoundError:
        raise HTTPException(404, "Không tìm thấy thư mục extension smit-crm-bridge trên máy chủ.") from None
    except (OSError, ValueError):
        raise HTTPException(500, "Không đóng gói được extension smit-crm-bridge. Kiểm tra manifest.json trên máy chủ.") from None
    return Response(content, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"})
