"""BM sharing contracts from Meta Business SDK v26.0."""
import json
from urllib.parse import urlsplit

from app.connectors.meta import MetaAPIError
from app.connectors.meta_review import MetaReviewConnector


def safe_invite_link(value):
    if not isinstance(value, str):
        return None
    parsed = urlsplit(value)
    host = (parsed.hostname or "").lower()
    return value if parsed.scheme == "https" and (host == "facebook.com" or host.endswith(".facebook.com")) and not parsed.username and not parsed.password else None


class MetaBmShareConnector:
    def __init__(self, graph: MetaReviewConnector):
        self.graph = graph

    def assert_account(self, account, business, *, live=True):
        info = self.graph.request("account", f"act_{account}", fields={"fields": "id,account_status,user_tasks,business{id}"}, shape="created")
        status = str(info.get("account_status") or "UNKNOWN")
        if live and status not in {"1", "3"}:
            label = {"2": "DISABLED/Die", "7": "PENDING_RISK_REVIEW", "9": "IN_GRACE_PERIOD", "100": "PENDING_CLOSURE", "101": "CLOSED"}.get(status, "không hợp lệ")
            raise BmShareValidationError("ACCOUNT_STATUS_UNVERIFIED" if status == "UNKNOWN" else "ACCOUNT_STATUS", f"TKQC {account}: account_status={status} ({label}); chỉ cấp quyền khi ACTIVE=1 hoặc UNSETTLED=3 (Cần thanh toán).")
        owner = str((info.get("business") or {}).get("id") or "")
        relation = "owned" if owner == business else None
        if relation is None:
            unread = []
            for edge, kind in (("owned_ad_accounts", "owned"), ("client_ad_accounts", "client")):
                try:
                    if self._contains(f"{business}/{edge}", account):
                        relation = kind
                        break
                except MetaAPIError as exc:
                    if exc.status_code in {429, None} or exc.error_code in {4, 17, 32, 613, 80004, 80009}:
                        raise
                    unread.append(f"{edge}: HTTP {exc.status_code}, code {exc.error_code}")
                except BmShareValidationError as exc:
                    unread.append(f"{edge}: {exc}")
            if relation is None:
                reason = ("chưa xác minh được quan hệ BM: " + "; ".join(unread)) if unread else "không có trong owned_ad_accounts hoặc client_ad_accounts của BM nguồn"
                raise BmShareValidationError("BM_RELATION_UNVERIFIED" if unread else "BM_MISMATCH",
                    f"TKQC {account}: BM nguồn={business}, BM sở hữu Meta={owner or 'không trả về'}; {reason}.")
        tasks = info.get("user_tasks")
        if not isinstance(tasks, list):
            raise BmShareValidationError("MANAGE_UNVERIFIED", f"TKQC {account}: Meta không trả user_tasks; chưa xác minh được MANAGE của token trên BM nguồn={business}, BM sở hữu Meta={owner or 'không trả về'}, quan hệ={relation}.")
        if "MANAGE" not in tasks:
            raise BmShareValidationError("MISSING_MANAGE", f"TKQC {account}: token không có MANAGE; user_tasks={','.join(str(t) for t in tasks) or 'rỗng'}, BM nguồn={business}, BM sở hữu Meta={owner or 'không trả về'}, quan hệ={relation}.")
        return {**info, "owner_business_id": owner or (business if relation == "owned" else ""), "source_relation": relation}

    def _contains(self, path, target):
        params = {"fields": "id", "limit": "100"}
        for _ in range(30):
            result = self.graph.request("bm-access", path, fields=params, shape="list")
            page = self.graph.page(result)
            if any(str(item.get("id") or "").removeprefix("act_") == target for item in page["items"]):
                return True
            if not page["next"]:
                if (result.get("paging") or {}).get("next"):
                    raise BmShareValidationError("BM_RELATION_UNVERIFIED", "Meta không trả cursor hợp lệ; chưa xác minh hết danh sách BM/TKQC.")
                return False
            params["after"] = page["next"]
        raise BmShareValidationError("BM_RELATION_UNVERIFIED", "Danh sách BM/TKQC vượt giới hạn xác minh; không tự cấp quyền.")

    def assert_oauth_access(self, business):
        result = self.graph.request("permissions", "me/permissions", fields={"fields": "permission,status", "limit": "100"}, shape="list")
        granted = {item.get("permission") for item in result["data"] if item.get("status") == "granted"}
        missing = {"business_management", "ads_management"} - granted
        if missing:
            raise BmShareValidationError("MISSING_SCOPES", "OAuth thiếu scope đã cấp: " + ", ".join(sorted(missing)) + ". Hãy kết nối lại OAuth với quyền phù hợp.")
        if not self._contains("me/businesses", business):
            raise BmShareValidationError("BM_ACCESS", f"OAuth không có BM nguồn {business} trong /me/businesses; kiểm tra quyền truy cập BM của VIA.")

    def find_email(self, business, email, *, pending=False):
        edge = "pending_users" if pending else "business_users"
        params = {"fields": "id,email,invite_link" if pending else "id,name,email,role", "limit": "100"}
        if pending:
            params["email"] = email
        for _ in range(5 if pending else 20):
            result = self.graph.request("bm-pending-users" if pending else "members", f"{business}/{edge}", fields=params, shape="list")
            page = self.graph.page(result)
            for user in page["items"]:
                if str(user.get("email") or "").strip().casefold() == email.casefold() and str(user.get("id") or "").isdigit():
                    return user
            if not page["next"]:
                return None
            params["after"] = page["next"]
        raise ValueError("Danh sách thành viên BM quá lớn; chưa xác minh được email, không tự gửi lời mời.")

    def invite(self, business, email):
        return self.graph.request("bm-invite-user", f"{business}/business_users", method="POST",
                                  fields={"email": email, "role": "EMPLOYEE"}, shape="created")

    def assign(self, account, business, user, tasks):
        return self.graph.request("assign-user", f"act_{account}/assigned_users", method="POST",
            fields={"business": business, "user": user, "tasks": json.dumps(tasks)}, shape="write")

    def partner(self, account, business, tasks):
        return self.graph.share_business(account, business, tasks)

    def revoke(self, account, mode, target):
        return self.graph.request("revoke-bm-share", f"act_{account}/{'assigned_users' if mode == 'email' else 'agencies'}",
            method="DELETE", fields={"user" if mode == "email" else "business": target}, shape="write")


def meta_error_message(error: MetaAPIError):
    code = error.error_code
    if code in {4, 17, 32, 613, 80004, 80009} or error.status_code == 429:
        return "Meta giới hạn tần suất. Yêu cầu được giữ lại; thử kiểm tra sau."
    if code in {10, 190, 200, 283} or error.status_code in {401, 403}:
        return "Meta từ chối quyền hoặc token hết hạn. Kiểm tra OAuth/quyền quản lý BM, hoặc chọn Extension Bridge."
    if error.status_code == 400:
        return "Meta từ chối tham số hoặc quyền BM (HTTP 400). Kiểm tra BM nguồn, email và quyền của token."
    return "Meta chưa xác nhận kết quả. Không tự gửi lại lời mời; kiểm tra trạng thái trên Meta rồi bấm Kiểm tra lại."


class BmShareValidationError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
