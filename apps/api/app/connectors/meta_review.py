"""Explicit OAuth Graph v26.0 operations for the Meta App Review workspace."""

from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

import httpx

from app.connectors.meta import MetaAPIError
from app.core.meta_proof import with_appsecret_proof

VERSION = "v26.0"
ACCOUNT_FIELDS = "id,account_id,name,account_status,currency,user_tasks,business{id,name}"
READS = {
    "saved-audiences": ("act_{id}/saved_audiences", "id,name,targeting"),
    "accounts": ("me/adaccounts", ACCOUNT_FIELDS),
    "campaigns": ("act_{id}/campaigns", "id,name,objective,status,daily_budget"),
    "adsets": ("act_{id}/adsets", "id,name,campaign_id,status,daily_budget"),
    "insights": ("act_{id}/insights", "date_start,date_stop,account_currency,spend,impressions,clicks"),
    "businesses": ("me/businesses", "id,name"),
    "owned-accounts": ("{id}/owned_ad_accounts", "id,account_id,name,account_status,currency"),
    "members": ("{id}/business_users", "id,name,email,role"),
    "catalogs": ("{id}/owned_product_catalogs", "id,name"),
    "products": ("{id}/products", "id,retailer_id,name"),
    "pages": ("me/accounts", "id,name"),
    "posts": ("{id}/posts", "id,message,created_time,permalink_url,reactions.limit(0).summary(true),comments.limit(0).summary(true)"),
}
MARKETING = frozenset({"accounts", "account", "campaigns", "adsets", "insights", "campaign", "owned-accounts",
                      "create-campaign", "update-campaign", "update-account", "assign-user", "remove-user",
                      "assigned-users", "share-bm", "saved-audiences", "create-adset", "ads"})
Observation = Callable[[str, bool, int | None, int | None], None]


def graph_money(amount: Decimal, currency: str, *, minor_units: bool) -> str:
    if currency not in {"VND", "USD"}:
        raise ValueError("Thao tác ngân sách hỗ trợ TKQC dùng VND hoặc USD.")
    places = Decimal("1") if currency == "VND" else Decimal("0.01")
    rounded = amount.quantize(places, rounding=ROUND_HALF_UP)
    if amount > 0 and rounded == 0:
        raise ValueError("Số tiền nhỏ hơn đơn vị tối thiểu của tiền tệ.")
    if minor_units:
        return str(int(rounded.scaleb(0 if currency == "VND" else 2)))
    return format(rounded, "f")


class MetaReviewConnector:
    def __init__(self, token: str, client: httpx.Client, observe: Observation, *, include_error_details: bool = False) -> None:
        self.token = token
        self.client = client
        self.observe = observe
        self.include_error_details = include_error_details

    def request(
        self, operation: str, path: str, *, method: str = "GET",
        fields: dict[str, Any], token: str | None = None, shape: str = "object",
    ) -> dict[str, Any]:
        credential = token or self.token
        fields = with_appsecret_proof(fields, credential) or {}
        options = {"data": fields} if method == "POST" else {"params": fields}
        status = code = subcode = None
        user_title = user_msg = fbtrace_id = None
        message = "Meta không xác nhận yêu cầu."
        ok = False
        proof = fields.get("appsecret_proof")

        def _clean(value: Any, limit: int = 2000) -> str | None:
            if not isinstance(value, str) or not value.strip():
                return None
            cleaned = value.strip().replace(credential, "[REDACTED]")
            if proof:
                cleaned = cleaned.replace(str(proof), "[REDACTED]")
            return cleaned[:limit]

        try:
            response = self.client.request(
                method, f"https://graph.facebook.com/{VERSION}/{path}",
                headers={"Authorization": f"Bearer {credential}"}, follow_redirects=False, **options,
            )
            status = response.status_code
            body = response.json()
            if isinstance(body, dict):
                error = body.get("error")
                if self.include_error_details and isinstance(error, dict):
                    message = _clean(error.get("message")) or message
                    if type(error.get("error_subcode")) is int:
                        subcode = error["error_subcode"]
                    user_title = _clean(error.get("error_user_title"))
                    user_msg = _clean(error.get("error_user_msg"))
                    fbtrace_id = _clean(error.get("fbtrace_id"), limit=128)
                if isinstance(error, dict) and type(error.get("code")) is int:
                    code = error["code"]
                valid = (
                    isinstance(body.get("data"), list) if shape == "list" else
                    bool(body.get("id")) if shape == "created" else
                    body.get("success") is True if shape == "write" else True
                )
                ok = response.is_success and "error" not in body and valid
                if ok:
                    return body
        except (httpx.HTTPError, ValueError):
            pass
        finally:
            self.observe(operation, ok, status, code)
        raise MetaAPIError(
            message,
            status_code=status,
            error_code=code,
            error_subcode=subcode,
            error_user_title=user_title,
            error_user_msg=user_msg,
            fbtrace_id=fbtrace_id,
        )

    def list(self, operation: str, asset_id: str = "", *, after: str | None = None) -> dict[str, Any]:
        path, fields = READS[operation]
        params = {"fields": fields, "limit": "25"}
        if after:
            params["after"] = after
        if operation == "insights":
            params["date_preset"] = "yesterday"
        token = None
        if operation == "posts":
            page = self.request("page-token", asset_id, fields={"fields": "id,access_token"}, shape="created")
            token = page.get("access_token")
            if not isinstance(token, str) or not token:
                raise MetaAPIError("Hồ sơ thiếu quyền lấy Page access token.")
        result = self.request(operation, path.format(id=asset_id), fields=params, token=token, shape="list")
        page = self.page(result)
        if operation == "posts":
            for post in page["items"]:
                for field in ("comments", "reactions"):
                    edge = post.get(field)
                    if isinstance(edge, dict):
                        post[field] = {"summary": edge.get("summary", {})}
        return page

    @staticmethod
    def page(result: dict[str, Any]) -> dict[str, Any]:
        paging = result.get("paging") or {}
        cursor = (paging.get("cursors") or {}).get("after") if paging.get("next") else None
        items = [row for row in result["data"] if isinstance(row, dict)]
        return {"items": items, "next": cursor if isinstance(cursor, str) and len(cursor) <= 2048 else None}

    def create_campaign(self, account: str, name: str, objective: str, categories: list[str], countries: list[str], budget: str) -> dict[str, Any]:
        fields = {
            "name": name, "objective": objective, "status": "PAUSED", "daily_budget": budget,
            "bid_strategy": "LOWEST_COST_WITHOUT_CAP", "special_ad_categories": json.dumps(categories),
        }
        if countries:
            fields["special_ad_category_country"] = json.dumps(countries)
        result = self.request("create-campaign", f"act_{account}/campaigns", method="POST", shape="created", fields=fields)
        return {"id": result["id"]}

    def assign_user(self, account: str, user: str, tasks: list[str] | None) -> dict[str, Any]:
        fields = {"user": user}
        if tasks is not None:
            fields["tasks"] = json.dumps(tasks)
        return self.request("assign-user" if tasks is not None else "remove-user", f"act_{account}/assigned_users",
                            method="POST" if tasks is not None else "DELETE", fields=fields, shape="write")

    def share_business(self, account: str, business: str, tasks: list[str]) -> dict[str, Any]:
        return self.request("share-bm", f"act_{account}/agencies", method="POST",
                            fields={"business": business, "permitted_tasks": json.dumps(tasks)}, shape="write")
