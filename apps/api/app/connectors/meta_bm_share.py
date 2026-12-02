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
        if (str((info.get("business") or {}).get("id")) != business or
                "MANAGE" not in (info.get("user_tasks") or []) or
                (live and str(info.get("account_status")) != "1")):
            raise ValueError("TKQC không thuộc BM nguồn, chưa LIVE hoặc token thiếu quyền MANAGE.")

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
