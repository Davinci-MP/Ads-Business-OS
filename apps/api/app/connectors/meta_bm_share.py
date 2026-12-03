"""BM sharing contracts from Meta Business SDK v26.0."""
from concurrent.futures import ThreadPoolExecutor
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
        self.graph.include_error_details = True
        self.last_verified: dict | None = None

    def assert_account(self, account, business, *, live=True):
        info = self.graph.request("account", f"act_{account}", fields={"fields": "id,account_status,user_tasks,business{id}"}, shape="created")
        status = str(info.get("account_status") or "UNKNOWN")
        warnings = []
        if status != "1":
            warnings.append(f"account_status={status}; Meta quyết định có cho phép chia sẻ hay không.")
        owner = str((info.get("business") or {}).get("id") or "")
        relation = "owned" if owner == business else None
        if relation is None:
            unread = []

            def _check(edge: str):
                return self._contains(f"{business}/{edge}", account)

            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = {edge: (kind, pool.submit(_check, edge)) for edge, kind in (("owned_ad_accounts", "owned"), ("client_ad_accounts", "client"))}
                for edge, (kind, fut) in futures.items():
                    try:
                        if fut.result():
                            relation = relation or kind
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
            warnings.append("Meta không trả user_tasks; chưa xác minh được MANAGE.")
        elif "MANAGE" not in tasks:
            warnings.append(f"Chưa xác minh được MANAGE; user_tasks={','.join(str(t) for t in tasks) or 'rỗng'}.")
        verified = {**info, "owner_business_id": owner or (business if relation == "owned" else ""), "source_relation": relation, "warnings": warnings, "_key": (account, business)}
        self.last_verified = verified
        return verified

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


def _meta_error_detail(error: MetaAPIError) -> str:
    parts = []
    for raw in (
        getattr(error, "error_user_title", None),
        getattr(error, "error_user_msg", None),
        str(error),
    ):
        text = str(raw or "").strip()
        if text and text not in parts:
            parts.append(text)
    return " — ".join(parts)


def meta_error_tags(error: MetaAPIError) -> str:
    tags = [f"HTTP={error.status_code}", f"code={error.error_code}"]
    subcode = getattr(error, "error_subcode", None)
    if subcode is not None:
        tags.append(f"subcode={subcode}")
    fbtrace_id = getattr(error, "fbtrace_id", None)
    if fbtrace_id:
        tags.append(f"fbtrace_id={fbtrace_id}")
    return ", ".join(tags)


def meta_error_message(error: MetaAPIError):
    code = error.error_code
    detail = _meta_error_detail(error)
    if code in {4, 17, 32, 613, 80004, 80009} or error.status_code == 429:
        return f"Meta giới hạn tần suất ({detail}). Yêu cầu được giữ lại; thử kiểm tra sau." if detail else "Meta giới hạn tần suất. Yêu cầu được giữ lại; thử kiểm tra sau."
    if code in {10, 190, 200, 283} or error.status_code in {401, 403}:
        return f"Meta từ chối quyền hoặc token hết hạn: {detail}. Có thể chọn Extension Bridge dự phòng."
    if error.status_code == 400:
        return f"Meta từ chối tham số hoặc quyền BM (HTTP 400): {detail}. Kiểm tra BM nguồn, email và quyền của token."
    return f"Meta chưa xác nhận kết quả: {detail}. Không tự gửi lại lời mời; kiểm tra trạng thái trên Meta rồi bấm Kiểm tra lại."


class BmShareValidationError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
