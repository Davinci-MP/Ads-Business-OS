"""Gộp TKQC từ /me/adaccounts + /{bm}/owned_ad_accounts + /{bm}/client_ad_accounts (hàm thuần, dễ test).

Quy tắc:
- Khử trùng theo `act_id` (đã bỏ tiền tố `act_`); một TK có thể xuất hiện ở nhiều nguồn.
- `owner_bm_id`: BM SỞ HỮU TK (xuất hiện trong owned_ad_accounts của BM đó, hoặc field `business` Meta trả).
- `client_bm_id`: BM được CHIA SẺ/được cấp quyền TK (xuất hiện trong client_ad_accounts). Nếu cùng BM vừa owned
  vừa client thì client_bm_id để trống.
- `via_has_access`: True khi TK có trong /me/adaccounts của chính token VIA; False khi chỉ thấy qua BM
  (VIA chưa được gán quyền trực tiếp trên TK); None = chưa xác minh được (lấy /me/adaccounts lỗi).
- Chỉ ghi giá trị Meta thật trả về; không điền giá trị giả.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class BmAccountSource:
    """Kết quả gọi owned/client của 1 BM. `*_ok=False` nghĩa là Meta từ chối/lỗi (không phải rỗng thật)."""

    bm_id: str
    bm_name: str = ""
    owned: list[dict[str, Any]] = field(default_factory=list)
    client: list[dict[str, Any]] = field(default_factory=list)
    owned_ok: bool = True
    client_ok: bool = True


def _richness(acc: dict[str, Any]) -> int:
    return sum(v is not None and v != "" for v in acc.values())


def merge_accounts(
    personal: list[dict[str, Any]],
    sources: list[BmAccountSource],
    *,
    personal_ok: bool = True,
) -> list[dict[str, Any]]:
    """Gộp + khử trùng. `personal`/`owned`/`client` là dict đã qua parse_account (có `act_id`)."""
    merged: dict[str, dict[str, Any]] = {}
    personal_ids = {a["act_id"] for a in personal}

    def put(acc: dict[str, Any]) -> dict[str, Any]:
        prev = merged.get(acc["act_id"])
        if prev is None:
            cur = dict(acc)
            cur["owner_bm_id"] = None
            cur["owner_bm_name"] = None
            cur["client_bm_id"] = None
            cur["client_bm_name"] = None
            merged[acc["act_id"]] = cur
            return cur
        # Cùng TK ở nhiều nguồn: giữ bản nhiều trường hơn nhưng không mất thông tin quan hệ BM.
        if _richness(acc) > _richness(prev):
            keep = {k: prev[k] for k in ("owner_bm_id", "owner_bm_name", "client_bm_id", "client_bm_name")}
            prev.clear()
            prev.update(acc)
            prev.update(keep)
        return prev

    for acc in personal:
        cur = put(acc)
        biz = cur.get("bm_id")
        if biz:  # Meta trả `business` trên TK → đó là BM sở hữu
            cur["owner_bm_id"] = cur["owner_bm_id"] or biz
            cur["owner_bm_name"] = cur["owner_bm_name"] or cur.get("business_name")

    for src in sources:
        for acc in src.owned:
            cur = put(acc)
            cur["owner_bm_id"] = src.bm_id
            cur["owner_bm_name"] = src.bm_name or cur.get("owner_bm_name")
        for acc in src.client:
            cur = put(acc)
            if cur["owner_bm_id"] == src.bm_id:
                continue  # cùng BM vừa sở hữu vừa client → không coi là client
            cur["client_bm_id"] = cur["client_bm_id"] or src.bm_id
            cur["client_bm_name"] = cur["client_bm_name"] or (src.bm_name or None)

    for act_id, cur in merged.items():
        # Client xuất hiện trước khi owner được biết (thứ tự nguồn) → dọn lại cho nhất quán.
        if cur["client_bm_id"] and cur["client_bm_id"] == cur["owner_bm_id"]:
            cur["client_bm_id"] = None
            cur["client_bm_name"] = None
        cur["via_has_access"] = (act_id in personal_ids) if personal_ok else None
        # bm_id chính (cột cũ, dùng để lọc/hiển thị): ưu tiên BM sở hữu, sau đó BM client.
        primary = cur["owner_bm_id"] or cur["client_bm_id"]
        if primary:
            cur["bm_id"] = primary
            cur["business_name"] = (cur["owner_bm_name"] if cur["owner_bm_id"] else cur["client_bm_name"]) or cur.get("business_name")
            cur["account_type"] = "BM"
    return list(merged.values())


def employee_warnings(sources: list[BmAccountSource]) -> list[str]:
    """Cảnh báo rõ khi VIA không đọc được owned/client của BM (thường do chỉ là Employee, thiếu quyền Admin BM)."""
    out: list[str] = []
    for src in sources:
        failed = [name for name, ok in (("owned_ad_accounts", src.owned_ok), ("client_ad_accounts", src.client_ok)) if not ok]
        if failed:
            out.append(
                f"BM {src.bm_id}: không đọc được {', '.join(failed)} — VIA có thể chỉ là Employee/thiếu quyền Admin BM, "
                "nên Meta không trả các TKQC chưa gắn quyền cho VIA này (danh sách TK của BM có thể chưa đủ)."
            )
    return out
