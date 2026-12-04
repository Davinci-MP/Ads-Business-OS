"""TTL phiên, cron giám sát, nút Extension, TKQC Live 2 bước, theo dõi thành viên nhóm."""
from __future__ import annotations

import time
import zipfile
from datetime import datetime, timedelta, timezone

import pytest

from app.connectors.meta import MetaAPIError
from app.connectors.telegram import ALLOWED_UPDATES, TelegramBotConnector
from app.core import extension_bundle
from app.core.config import Settings
from app.jobs.meta_risk_job import meta_risk_job
from app.jobs.meta_sync_job import realtime_campaign_monitor_job
from app.models.customer import Customer
from app.models.extension_auth import ExtensionAccessKey
from app.models.finance import AuditLog
from app.models.staff import StaffMember
from app.models.telegram import TelegramActivityLog, TelegramGroupMember, TelegramGroupMemberSnapshot
from app.models.via import SyncedAdAccount, ViaProfile
from app.services import meta_risk, telegram_group_watch as watch
from app.services.app_settings import save_realtime_monitor_config
from app.services.telegram_bot import TelegramBotAgent

GROUP = "-1009990001"
NOON_VN = datetime(2026, 12, 4, 5, 0, tzinfo=timezone.utc)
NIGHT_VN = datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc)  # 03:00 giờ VN


def bot(**kwargs):
    return TelegramBotConnector(use_mock=True, admin_chat_id="900", allowed_chat_ids=["900"], **kwargs)


@pytest.fixture()
def clean(db):
    def wipe():
        db.rollback()
        for model in (TelegramGroupMember, TelegramGroupMemberSnapshot, SyncedAdAccount, ExtensionAccessKey):
            db.query(model).delete()
        db.query(AuditLog).filter(AuditLog.action.like("META_RISK_LIST%")).delete(synchronize_session=False)
        db.query(AuditLog).filter(AuditLog.action == "TELEGRAM_USERNAME_CHANGED").delete()
        db.query(TelegramActivityLog).delete()
        db.query(ViaProfile).filter(ViaProfile.uid == "ops-via-1").delete()
        db.query(StaffMember).filter(StaffMember.name.like("OPS-%")).delete(synchronize_session=False)
        db.query(Customer).filter(Customer.name.like("OPS-%")).delete(synchronize_session=False)
        watch.save_config(db, [])
        save_realtime_monitor_config(db, {})
        db.commit()

    wipe()
    yield db
    wipe()


def add_customer(db, name, **kwargs):
    row = Customer(name=name, is_active=True, **kwargs)
    db.add(row)
    db.commit()
    return row


def test_default_session_lifetime_is_12_hours(monkeypatch):
    monkeypatch.delenv("ADSOS_STAFF_ACCESS_TOKEN_EXPIRES_MINUTES", raising=False)
    assert Settings(_env_file=None).staff_access_token_expires_minutes == 720
    monkeypatch.setenv("ADSOS_STAFF_ACCESS_TOKEN_EXPIRES_MINUTES", "60")
    assert Settings(_env_file=None).staff_access_token_expires_minutes == 60


@pytest.mark.parametrize("config,now,expected", [
    ({"cron_enabled": False}, NOON_VN, "DISABLED"),
    ({"cron_enabled": True}, NIGHT_VN, "OUTSIDE_ACTIVE_HOURS"),
])
def test_disabled_or_off_hours_cron_does_nothing(clean, monkeypatch, config, now, expected):
    from app.jobs import meta_risk_job as risk_module, meta_sync_job as sync_module

    save_realtime_monitor_config(clean, config)
    clean.commit()

    def forbidden(*_args, **_kwargs):
        raise AssertionError("job đã tắt không được quét hay gửi")

    monkeypatch.setattr(risk_module, "SessionLocal", lambda: _Borrowed(clean))
    monkeypatch.setattr(risk_module, "build_job_connector", forbidden)
    assert meta_risk_job(now=now)["status"] == expected

    monkeypatch.setattr(sync_module, "build_job_connector", lambda session: object())
    monkeypatch.setattr(sync_module, "mock_blocked", lambda connector: False)
    monkeypatch.setattr(sync_module, "run_realtime_campaign_monitor", forbidden)
    monkeypatch.setattr(sync_module, "flush_outbox", forbidden)
    monkeypatch.setattr("app.services.via_manager.sync_assigned_live_accounts_batch_insights", forbidden)
    assert realtime_campaign_monitor_job(session=clean, now=now, notifier=bot())["status"] == expected


class _Borrowed:
    def __init__(self, session):
        self.session = session

    def __enter__(self):
        return self.session

    def __exit__(self, *_):
        return False


def test_same_meta_error_alerts_once_per_hour_and_again_after_recovery(clean):
    class Meta:
        mode = "live"
        broken = True

        def get_ad_accounts(self):
            if self.broken:
                raise MetaAPIError("down")
            return []

    meta, telegram = Meta(), bot()

    def scan():
        meta_risk.scan_account_risks(clean, meta, telegram)
        clean.commit()
        return len(telegram.sent_messages)

    assert scan() == 1
    assert scan() == 1  # 5 phút sau, vẫn lỗi: im lặng
    last = clean.query(AuditLog).filter_by(action="META_RISK_LIST_FAILED").one()
    last.created_at -= timedelta(minutes=61)
    clean.commit()
    assert scan() == 2
    meta.broken = False
    assert scan() == 2
    meta.broken = True
    assert scan() == 3  # OK -> lỗi


def press(db, connector, data, user_id, chat_type="private", chat_id=None):
    TelegramBotAgent(telegram_connector=connector).process_update(db, {
        "update_id": time.time_ns(),
        "callback_query": {"id": "cb", "data": data, "from": {"id": user_id, "username": f"u{user_id}"},
                           "message": {"chat": {"id": chat_id or user_id, "type": chat_type}}},
    })
    return connector.sent_messages


def test_extension_button_works_for_db_verified_staff(clean, monkeypatch):
    member = StaffMember(name="OPS-Staff", telegram_chat_id="7001", status="ACTIVE")
    clean.add(member)
    clean.commit()
    documents = []
    connector = bot()  # 7001 KHÔNG nằm trong whitelist chat
    monkeypatch.setattr(connector, "send_document", lambda chat, doc, **kw: documents.append(chat) or {"ok": True})
    sent = press(clean, connector, "/ext", 7001)
    key = clean.query(ExtensionAccessKey).one()
    assert (key.role, key.staff_id, key.customer_id) == ("STAFF", member.id, None)
    assert key.key_value in sent[-1]["text"] and documents == [7001]

    # Key bị admin khóa: trả lời rõ, không tự cấp key mới.
    key.is_active = False
    clean.commit()
    assert "đã bị khóa" in press(clean, connector, "/ext", 7001)[-1]["text"]
    assert clean.query(ExtensionAccessKey).count() == 1


def test_extension_button_always_answers_and_never_posts_keys_to_groups(clean, monkeypatch):
    connector = bot()
    assert "chưa được liên kết" in press(clean, connector, "/ext", 7002)[-1]["text"]
    assert "nhắn riêng" in press(clean, connector, "/ext", 900, chat_type="group", chat_id=-1005)[-1]["text"]

    def boom(*_args, **_kwargs):
        raise IndexError("parents[4]")

    monkeypatch.setattr("app.services.app_settings.get_extension_distribution_config", boom)
    assert "do lỗi hệ thống" in press(clean, connector, "/ext", 900)[-1]["text"]
    assert not any("adsos_ext_" in m["text"] for m in connector.sent_messages)


def test_bundled_extension_works_without_repo_checkout(monkeypatch):
    """Container Railway chỉ có apps/api."""
    monkeypatch.setattr(extension_bundle, "find_in_repo", lambda *parts: None)
    path = extension_bundle.extension_zip_path()
    assert path == extension_bundle.BUNDLED_ZIP and path.is_file()
    with zipfile.ZipFile(path) as bundle:
        assert "manifest.json" in bundle.namelist()
    assert extension_bundle.extension_version()


def test_bundled_zip_matches_built_distribution():
    built = extension_bundle.find_in_repo("extensions", "dist", "adsos-ads-extension.zip")
    if built is None:
        pytest.skip("không có bản dist")
    assert built.read_bytes() == extension_bundle.BUNDLED_ZIP.read_bytes(), "chạy lại build_dist.mjs"


def test_live_accounts_are_chosen_customer_by_customer_within_scope(clean):
    agent = TelegramBotAgent(telegram_connector=bot())
    customers = [add_customer(clean, f"OPS-C{i:02d}") for i in range(10)]
    via = ViaProfile(uid="ops-via-1", profile_name="OPS VIA", profile_dir="ops-via-1", user_agent="test-agent", encrypted_credentials="x")
    clean.add(via)
    clean.commit()
    clean.add_all([
        SyncedAdAccount(via_profile_id=via.id, act_id="act_5001", name="Live One", status_dot="LIVE", customer_id=customers[0].id),
        SyncedAdAccount(via_profile_id=via.id, act_id="act_5002", name="Dead One", status_dot="DIE", customer_id=customers[0].id),
        SyncedAdAccount(via_profile_id=via.id, act_id="act_5003", name="Other Live", status_dot="LIVE", customer_id=customers[1].id),
    ])
    clean.commit()
    scope = [c.id for c in customers[:9]]

    def step(data, allowed=scope):
        text, markup = agent._handle_staff_callback(clean, data, allowed)
        return text, [b["callback_data"] for row in markup["inline_keyboard"] for b in row]

    text, buttons = step("staff:live")
    assert "Chọn khách" in text and "Live One" not in text
    assert sum(b.startswith("staff:live:c:") for b in buttons) == 8 and "staff:live:p:2" in buttons
    assert f"staff:live:c:{customers[8].id}" in step("staff:live:p:2")[1]

    text, _ = step(f"staff:live:c:{customers[0].id}")
    assert "Live One" in text and "Dead One" not in text and "Other Live" not in text
    assert "không thuộc phạm vi" in step(f"staff:live:c:{customers[9].id}")[0]
    admin_text, _ = step(f"staff:live:c:{customers[9].id}", allowed=None)
    assert "chưa có TKQC" in admin_text


def group_message(user_id, first_name, username):
    return {"update_id": time.time_ns(), "message": {
        "chat": {"id": int(GROUP), "type": "supergroup"}, "text": "chào cả nhà",
        "from": {"id": user_id, "first_name": first_name, "username": username}}}


def watch_group(db, auto_remind=True, group=GROUP):
    watch.save_config(db, [{"group_chat_id": group, "title": "Nhóm Demo", "auto_remind": auto_remind}])
    db.commit()


def test_only_watched_groups_are_recorded(clean):
    agent = TelegramBotAgent(telegram_connector=bot())
    agent.process_update(clean, group_message(1, "Ai Do", "aido"))
    assert clean.query(TelegramGroupMember).count() == 0
    watch_group(clean)
    agent.process_update(clean, group_message(1, "Ai Do", "aido"))
    agent.process_update(clean, {"update_id": time.time_ns(), "chat_member": {
        "chat": {"id": int(GROUP), "type": "supergroup"},
        "new_chat_member": {"status": "left", "user": {"id": 1, "first_name": "Ai Do", "username": "aido"}}}})
    row = clean.query(TelegramGroupMember).one()
    assert (row.telegram_user_id, row.username, row.is_member) == ("1", "aido", False)
    assert "chat_member" in ALLOWED_UPDATES


def test_unlinked_namesake_is_reminded_once_a_day(clean):
    watch_group(clean)
    add_customer(clean, "OPS-Hunter")
    add_customer(clean, "OPS-Linked", telegram_chat_id="22", telegram_username="linked_user")
    agent = TelegramBotAgent(telegram_connector=bot())
    for user_id, name, username in [(11, "OPS Hunter", "hunter_x"), (22, "OPS Linked", "linked_user"),
                                    (33, "Người Lạ", "stranger"), (900, "OPS Hunter", "admin_acc")]:
        agent.process_update(clean, group_message(user_id, name, username))
    connector = bot()
    first = watch.run_group_watch(clean, connector=connector, now=NOON_VN)["groups"][0]
    assert first["need_linking"] == ["hunter_x"] and first["reminded"] == 1
    (reminder,) = connector.sent_messages
    assert reminder["chat_id"] == GROUP and "@hunter_x" in reminder["text"] and "OPS-Hunter" not in reminder["text"]
    assert watch.run_group_watch(clean, connector=connector, now=NOON_VN + timedelta(hours=23))["groups"][0]["reminded"] == 0
    assert watch.run_group_watch(clean, connector=connector, now=NOON_VN + timedelta(hours=25))["groups"][0]["reminded"] == 1


def test_auto_remind_off_sends_nothing(clean):
    watch_group(clean, auto_remind=False)
    add_customer(clean, "OPS-Hunter")
    TelegramBotAgent(telegram_connector=bot()).process_update(clean, group_message(11, "OPS Hunter", "hunter_x"))
    connector = bot()
    result = watch.run_group_watch(clean, connector=connector, now=NOON_VN)["groups"][0]
    assert result["need_linking"] == ["hunter_x"] and connector.sent_messages == []


def test_username_change_is_reported_to_admin_once(clean):
    watch_group(clean, auto_remind=False)
    add_customer(clean, "OPS-Alex", telegram_chat_id="44", telegram_username="alex_old")
    agent = TelegramBotAgent(telegram_connector=bot())
    agent.process_update(clean, group_message(44, "Alex", "alex_old"))
    connector = bot()
    assert watch.run_group_watch(clean, connector=connector, now=NOON_VN)["groups"][0]["username_changes"] == 0
    agent.process_update(clean, group_message(44, "Alex", "alex_new"))
    tomorrow = NOON_VN + timedelta(days=1)
    assert watch.run_group_watch(clean, connector=connector, now=tomorrow)["groups"][0]["username_changes"] == 1
    assert watch.run_group_watch(clean, connector=connector, now=tomorrow)["groups"][0]["username_changes"] == 0
    (alert,) = connector.sent_messages
    assert alert["chat_id"] == "900"
    for part in ("OPS-Alex", "44", "@alex_old → @alex_new", "Nhóm Demo"):
        assert part in alert["text"], part


def test_silent_member_is_refreshed_through_get_chat_member(clean, monkeypatch):
    watch_group(clean, auto_remind=False)
    TelegramBotAgent(telegram_connector=bot()).process_update(clean, group_message(55, "Bo", "bo_old"))
    connector = bot()
    watch.run_group_watch(clean, connector=connector, now=NOON_VN)
    monkeypatch.setattr(connector, "get_chat_member",
                        lambda chat, user: {"status": "member", "user": {"first_name": "Bo", "username": "bo_new"}})
    result = watch.run_group_watch(clean, connector=connector, now=NOON_VN + timedelta(days=1))
    assert result["groups"][0]["username_changes"] == 1


def test_group_watch_api_is_admin_only_and_validates_ids(clean, monkeypatch):
    from fastapi.testclient import TestClient

    from app.db import get_db
    from app.main import app

    app.dependency_overrides[get_db] = lambda: clean
    try:
        local, remote = TestClient(app), TestClient(app, client=("203.0.113.9", 5000))
        assert remote.get("/api/v1/telegram/group-watch/config").status_code == 401
        assert remote.post("/api/v1/telegram/group-watch/check").status_code == 401
        bad = {"groups": [{"group_chat_id": "12345", "title": "x"}]}
        assert local.put("/api/v1/telegram/group-watch/config", json=bad).status_code == 422
        good = {"groups": [{"group_chat_id": GROUP, "title": "x", "auto_remind": True}]}
        saved = local.put("/api/v1/telegram/group-watch/config", json=good)
        assert saved.status_code == 200 and saved.json()["groups"][0]["auto_remind"] is True
    finally:
        app.dependency_overrides.clear()
