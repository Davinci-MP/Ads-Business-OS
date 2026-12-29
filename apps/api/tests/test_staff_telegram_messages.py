"""Staff gửi Báo cáo ngày / Nhắc nạp: quyền, phạm vi khách, cooldown, nhật ký."""
from __future__ import annotations

import httpx
import pytest

from app.connectors.telegram import TelegramAPIError, TelegramBotConnector
from app.core.config import settings
from app.models.staff import StaffAuditLog, StaffCustomerAssignment, StaffMember
from app.services import customer_sheets, telegram_customer_messages as messages
from app.services.app_settings import save_realtime_monitor_config
from test_staff_dashboard_rbac import headers, workspace  # noqa: F401  (fixture dùng chung)

BASE = "/api/v1/telegram/customer-messages"
SHEET = "https://docs.google.com/spreadsheets/d/PUBLIC_SHEET_1234567890/edit#gid=111"


@pytest.fixture()
def ctx(workspace, monkeypatch):  # noqa: F811
    w = workspace
    mine, other = w.customers[0], w.customers[1]
    for index, customer in enumerate((mine, other)):
        customer.telegram_chat_id = f"55500{index}9999"
        customer.telegram_username = f"cust{index}"
        customer.public_sheet_url = SHEET
    w.staff.permissions = ["can_send_telegram"]
    w.staff.assigned_customer_ids = [mine.id]
    w.db.commit()
    totals = {"spend_vnd": {"value": "2000000"}, "current_balance": {"value": "750000"}}
    monkeypatch.setattr(
        customer_sheets, "read_customer_direct_sheet_tab",
        lambda customer, period=None: {"tab": {"tab_source_totals": totals}},
    )
    monkeypatch.setattr(  # D-124: báo cáo khách đọc Sheet khách xem qua hàm riêng
        customer_sheets, "read_customer_public_month_tab",
        lambda customer, period=None, connector=None: {"tab": {"tab_source_totals": totals}},
    )
    save_realtime_monitor_config(
        w.db, {"usdt_trc20_address": "TXYZagencyWallet", "bank_name": "VCB", "bank_account_number": "0123456789"}
    )
    w.db.commit()
    connector = TelegramBotConnector(use_mock=True)
    monkeypatch.setattr(messages, "get_configured_telegram_connector", lambda db: connector)
    w.db.query(StaffAuditLog).filter(StaffAuditLog.action_type == "TELEGRAM_SEND").delete()
    w.db.commit()
    yield w, mine, other, connector
    w.db.query(StaffAuditLog).filter(StaffAuditLog.action_type == "TELEGRAM_SEND").delete()
    w.db.commit()


def _logs(w):
    w.db.expire_all()
    return w.db.query(StaffAuditLog).filter(StaffAuditLog.action_type == "TELEGRAM_SEND").order_by(StaffAuditLog.id).all()


@pytest.mark.parametrize("kind,expected", [
    ("daily_report", ["BÁO CÁO NGÂN SÁCH", "#gid=111", "750,000"]),
    ("topup_reminder", ["750,000", "TXYZagencyWallet", "0123456789"]),
])
def test_staff_previews_and_sends_within_scope(ctx, kind, expected):
    w, mine, _, connector = ctx
    auth = headers(w.staff)
    body = {"customer_id": mine.id, "type": kind}
    preview = w.client.post(f"{BASE}/preview", headers=auth, json=body)
    assert preview.status_code == 200, preview.text
    data = preview.json()
    for part in expected:
        assert part in data["preview_text"], part
    assert data["connected"] and data["recipient"] == {"username": "cust0", "chat_id_masked": "•••9999"}
    assert connector.sent_messages == [] and _logs(w) == []

    sent = w.client.post(f"{BASE}/send", headers=auth, json={**body, "preview_digest": data["preview_digest"]})
    assert sent.status_code == 200, sent.text
    assert [(m["chat_id"], m["text"]) for m in connector.sent_messages] == [(mine.telegram_chat_id, data["preview_text"])]
    (log,) = _logs(w)
    assert (log.staff_id, log.status, log.recipient_info) == (w.staff.id, "SUCCESS", f"customer:{mine.id}:{kind}")
    assert f"#{mine.id}" in log.detail and f"type={kind}" in log.detail and log.created_at


def test_audit_log_is_visible_to_admin(ctx):
    w, mine, _, _ = ctx
    assert w.client.post(f"{BASE}/send", headers=headers(w.staff),
                         json={"customer_id": mine.id, "type": "daily_report"}).status_code == 200
    w.staff.role = "ADMIN"
    w.db.commit()
    rows = w.client.get("/api/v1/staff/audit-logs", headers=headers(w.staff), params={"action_type": "TELEGRAM_SEND"})
    assert rows.status_code == 200 and "Báo cáo ngày" in rows.text


@pytest.mark.parametrize("kind,extra,expected", [
    ("daily_report", {}, ["BÁO CÁO NGÂN SÁCH", "#gid=111", "750,000"]),
    ("topup_reminder", {}, ["750,000", "TXYZagencyWallet", "0123456789"]),
    ("custom_text", {"text": "  Chào <khách> & cảm ơn  "}, ["Chào &lt;khách&gt; &amp; cảm ơn"]),
])
def test_direct_send_without_preview_renders_audits_and_keeps_guards(ctx, kind, extra, expected):
    w, mine, other, connector = ctx
    auth = headers(w.staff)
    body = {"customer_id": mine.id, "type": kind, **extra}
    # Không gọi /preview và không truyền digest hoặc nội dung render từ client.
    sent = w.client.post(f"{BASE}/send", headers=auth, json=body)
    assert sent.status_code == 200, sent.text
    assert sent.json()["status"] == "SUCCESS"
    (telegram_message,) = connector.sent_messages
    assert telegram_message["chat_id"] == mine.telegram_chat_id
    for part in expected:
        assert part in telegram_message["text"]
    (log,) = _logs(w)
    assert (log.staff_id, log.status, log.recipient_info) == (w.staff.id, "SUCCESS", f"customer:{mine.id}:{kind}")
    assert log.detail and log.created_at
    if kind == "custom_text":
        assert "Nội dung: Chào <khách> & cảm ơn" in log.detail
    (history,) = w.client.get(f"{BASE}/history", headers=auth).json()
    assert (history["id"], history["type"], history["status"]) == (log.id, kind, "SUCCESS")

    repeated = w.client.post(f"{BASE}/send", headers=auth, json=body)
    assert repeated.status_code == 429
    assert 0 < int(repeated.headers["retry-after"]) <= 60
    assert w.client.post(f"{BASE}/send", headers=auth, json={**body, "customer_id": other.id}).status_code == 403
    assert w.client.post(f"{BASE}/send", headers=auth, json={**body, "chat_id": "666"}).status_code == 422
    assert len(connector.sent_messages) == len(_logs(w)) == 1


def test_customer_list_and_actions_are_scoped(ctx):
    w, mine, other, connector = ctx
    auth = headers(w.staff)
    assert [row["id"] for row in w.client.get(f"{BASE}/customers", headers=auth).json()] == [mine.id]
    for action in ("preview", "send"):
        for customer_id in (other.id, 999999):
            response = w.client.post(f"{BASE}/{action}", headers=auth,
                                     json={"customer_id": customer_id, "type": "daily_report"})
            assert response.status_code == 403, response.text
    assert connector.sent_messages == []


def test_crm_assignment_is_authoritative_for_linked_staff(ctx):
    w, mine, other, _ = ctx
    member = StaffMember(name="Linked", user_id=w.staff.id, status="ACTIVE")
    w.db.add(member)
    w.db.flush()
    w.db.add(StaffCustomerAssignment(staff_id=member.id, customer_id=other.id))
    w.db.commit()
    body = {"customer_id": mine.id, "type": "daily_report"}
    assert w.client.post(f"{BASE}/preview", headers=headers(w.staff), json=body).status_code == 403


def test_client_cannot_supply_chat_id(ctx):
    w, mine, _, connector = ctx
    response = w.client.post(f"{BASE}/send", headers=headers(w.staff),
                             json={"customer_id": mine.id, "type": "daily_report", "chat_id": "666"})
    assert response.status_code == 422 and connector.sent_messages == []


def test_staff_without_permission_is_forbidden(ctx):
    w, mine, _, _ = ctx
    w.staff.permissions = ["can_share_bm", "can_view_finance"]
    w.db.commit()
    auth = headers(w.staff)
    body = {"customer_id": mine.id, "type": "daily_report"}
    assert w.client.get(f"{BASE}/customers", headers=auth).status_code == 403
    assert w.client.post(f"{BASE}/preview", headers=auth, json=body).status_code == 403
    assert w.client.post(f"{BASE}/send", headers=auth, json=body).status_code == 403


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/v1/telegram/config"),
    ("PUT", "/api/v1/telegram/config"),
    ("POST", "/api/v1/telegram/commands/sync"),
    ("GET", "/api/v1/telegram/realtime-config"),
    ("PUT", "/api/v1/telegram/realtime-config"),
    ("PUT", "/api/v1/telegram/delivery"),
    ("GET", "/api/v1/telegram/daily-broadcast/config"),
    ("PUT", "/api/v1/telegram/daily-broadcast/config"),
    ("POST", "/api/v1/telegram/daily-broadcast/test"),
    ("PUT", "/api/v1/telegram/daily-report/config"),
    ("POST", "/api/v1/telegram/daily-report/test"),
    ("POST", "/api/v1/telegram/dispatch"),
    ("POST", "/api/v1/telegram/test-send"),
    ("PUT", "/api/v1/usdt/wallet"),
])
def test_sender_cannot_touch_bot_payment_or_broadcast(ctx, method, path):
    w, *_ = ctx
    assert w.client.request(method, path, headers=headers(w.staff), json={}).status_code == 403


def test_cooldown_per_customer_and_type(ctx):
    w, mine, _, connector = ctx
    auth = headers(w.staff)

    def send(kind):
        return w.client.post(f"{BASE}/send", headers=auth, json={"customer_id": mine.id, "type": kind})

    assert send("daily_report").status_code == 200
    repeat = send("daily_report")
    assert repeat.status_code == 429 and 0 < int(repeat.headers["retry-after"]) <= 60
    assert send("topup_reminder").status_code == 200
    assert len(connector.sent_messages) == 2
    # Hết 60 giây thì gửi lại được.
    from datetime import timedelta

    for log in _logs(w):
        log.created_at -= timedelta(seconds=61)
    w.db.commit()
    assert send("daily_report").status_code == 200


@pytest.mark.parametrize("error,status,log_status,retry", [
    (TelegramAPIError("x"), 502, "FAILED", 200),
    (httpx.ConnectError("https://api.telegram.org/botSECRET"), 502, "FAILED", 200),
    (httpx.ReadTimeout("slow"), 504, "UNKNOWN", 429),
])
def test_delivery_failure_is_logged(ctx, monkeypatch, error, status, log_status, retry):
    w, mine, _, connector = ctx
    body = {"customer_id": mine.id, "type": "daily_report"}
    original = connector.send_message

    def fail(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(connector, "send_message", fail)
    response = w.client.post(f"{BASE}/send", headers=headers(w.staff), json=body)
    assert response.status_code == status and "SECRET" not in response.text
    assert _logs(w)[-1].status == log_status
    monkeypatch.setattr(connector, "send_message", original)
    assert w.client.post(f"{BASE}/send", headers=headers(w.staff), json=body).status_code == retry


def test_send_is_refused_when_content_or_prerequisites_are_wrong(ctx, monkeypatch):
    w, mine, _, connector = ctx
    auth = headers(w.staff)

    def send(**extra):
        return w.client.post(f"{BASE}/send", headers=auth,
                             json={"customer_id": mine.id, "type": "daily_report", **extra})

    assert send(preview_digest="0" * 64).status_code == 409  # nội dung khác bản đã xem
    assert send(report_date="2999-01-01").status_code == 422
    monkeypatch.setattr(settings, "app_env", "production")  # connector mock = bot chưa có token
    assert send().status_code == 503
    monkeypatch.setattr(settings, "app_env", "local")
    mine.telegram_chat_id = None
    w.db.commit()
    assert send().status_code == 409
    mine.telegram_chat_id, mine.public_sheet_url = "555", None
    w.db.commit()
    assert send().status_code == 409
    assert connector.sent_messages == [] and _logs(w) == []


def test_custom_text_is_escaped_audited_and_listed_in_history(ctx):
    w, mine, _, connector = ctx
    auth = headers(w.staff)
    body = {"customer_id": mine.id, "type": "custom_text", "text": "  Chào anh <b>A</b> & chúc ngày tốt  "}
    preview = w.client.post(f"{BASE}/preview", headers=auth, json=body)
    assert preview.status_code == 200, preview.text
    assert preview.json()["preview_text"] == "Chào anh &lt;b&gt;A&lt;/b&gt; &amp; chúc ngày tốt"
    sent = w.client.post(f"{BASE}/send", headers=auth, json={**body, "preview_digest": preview.json()["preview_digest"]})
    assert sent.status_code == 200, sent.text
    assert [m["chat_id"] for m in connector.sent_messages] == [mine.telegram_chat_id]
    (log,) = _logs(w)
    assert log.status == "SUCCESS" and "Nội dung: Chào anh <b>A</b>" in log.detail
    assert w.client.post(f"{BASE}/send", headers=auth, json=body).status_code == 429
    (item,) = w.client.get(f"{BASE}/history", headers=auth).json()
    assert (item["customer_id"], item["type"], item["status"]) == (mine.id, "custom_text", "SUCCESS")
    assert item["customer_name"] == mine.name

    # Khách ra khỏi phạm vi thì biến khỏi lịch sử.
    w.staff.assigned_customer_ids = []
    w.db.commit()
    assert w.client.get(f"{BASE}/history", headers=auth).json() == []


def test_custom_text_keeps_every_guard(ctx):
    w, mine, other, connector = ctx
    auth = headers(w.staff)

    def post(action, **body):
        payload = {"customer_id": mine.id, "type": "custom_text", "text": "xin chào", **body}
        return w.client.post(f"{BASE}/{action}", headers=auth, json=payload)

    for action in ("preview", "send"):
        assert post(action, customer_id=other.id).status_code == 403
        assert post(action, chat_id="666").status_code == 422
        assert post(action, text="   ").status_code == 422
        assert post(action, text="x" * 3501).status_code == 422
        assert post(action, type="daily_report").status_code == 422  # loại khác không nhận text
    w.staff.permissions = []
    w.db.commit()
    assert post("send").status_code == 403
    assert w.client.get(f"{BASE}/history", headers=auth).status_code == 403
    assert connector.sent_messages == [] and _logs(w) == []


@pytest.mark.parametrize("role", ["OWNER", "ADMIN"])
def test_admin_reaches_every_active_customer_and_staff_stays_scoped(ctx, role):
    """Tab "Gửi tin & Nhắc nạp" của Admin: không cần quyền riêng hay phân công khách; Staff vẫn chỉ thấy khách của mình."""
    w, mine, other, connector = ctx
    w.owner.role, w.owner.permissions, w.owner.assigned_customer_ids = role, [], []
    w.db.commit()
    admin, staff = headers(w.owner), headers(w.staff)

    def ids(path, auth, key):
        response = w.client.get(f"{BASE}/{path}", headers=auth)
        assert response.status_code == 200, response.text
        data = response.json()
        return {row[key] for row in (data["items"] if isinstance(data, dict) else data)}

    assert ids("customers", admin, "id") == ids("topup-candidates", admin, "customer_id") == {mine.id, other.id}
    assert ids("customers", staff, "id") == ids("topup-candidates", staff, "customer_id") == {mine.id}
    single = {"customer_id": other.id}
    assert w.client.get(f"{BASE}/topup-candidates", headers=admin, params=single).status_code == 200
    assert w.client.get(f"{BASE}/topup-candidates", headers=staff, params=single).status_code == 403

    for kind, extra in (("daily_report", {}), ("topup_reminder", {}), ("custom_text", {"text": "xin chào"})):
        body = {"customer_id": other.id, "type": kind, **extra}
        for action in ("preview", "send"):
            assert w.client.post(f"{BASE}/{action}", headers=staff, json=body).status_code == 403
            response = w.client.post(f"{BASE}/{action}", headers=admin, json=body)
            assert response.status_code == 200, response.text
    assert [m["chat_id"] for m in connector.sent_messages] == [other.telegram_chat_id] * 3
    assert {log.staff_id for log in _logs(w)} == {w.owner.id}
    assert ids("history", admin, "customer_id") == {other.id} and ids("history", staff, "customer_id") == set()
