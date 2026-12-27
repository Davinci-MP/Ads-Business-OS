"""D-131: khách tạm ngưng/vô hiệu hóa, tạm hoãn khi cả đội chưa cập nhật Sheet, và nút thao tác của Admin trên Telegram."""
import itertools
from datetime import datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from app.models.finance import AuditLog
from app.models.staff import StaffMember, StaffUser
from app.services import daily_customer_report as report, telegram_daily_report_actions as buttons
from app.services.app_settings import AppSettingsError, get_telegram_daily_report_config, save_telegram_daily_report_config
from app.services.telegram_bot import TelegramBotAgent
from test_daily_report_manual_resend import actions, book, edit_sheet, summaries
from test_daily_report_public_sheet import (  # noqa: F401 — fixtures dùng lại
    ADMIN, FakeSheets, _key, add, at, customer_msgs, tab_rows, world,
)
from test_staff_dashboard_rbac import headers, workspace  # noqa: F401

NOW, STAFF_GROUP = at(27, 9, 10), "-1005550001"
_ids = itertools.count(990_000)


@pytest.fixture
def day(world, monkeypatch):
    db, tg = world
    save_telegram_daily_report_config(db, enabled=True, send_time="09:10", min_updated_ratio_pct=20)
    db.commit()
    monkeypatch.setattr(buttons, "_running", False)
    monkeypatch.setattr(buttons, "_finished", {})
    tg.answers = []
    monkeypatch.setattr(tg, "answer_callback_query", lambda qid, text=None: tg.answers.append(text) or {"ok": True})
    return db, tg


def team(db, total, updated):
    return [add(db, f"KH{i:02d}", f"91{i:02d}", book(f"KH{i:02d}", 1_000_000 if i < updated else None)) for i in range(total)]


def run(db, tg, now=NOW):
    return report.run_daily_customer_report_job(db, notifier=tg, now=now)


def retry(db, tg, now):
    return report.run_daily_report_retry_tick(db, notifier=tg, now=now)


def warnings(tg, chat=ADMIN):
    return [m for m in tg.sent_messages if m["chat_id"] == chat and "bot tạm hoãn" in m["text"]]


def click(db, tg, data, user=ADMIN, chat=None):
    """Bấm nút qua đúng luồng xử lý update của bot."""
    agent = TelegramBotAgent(telegram_connector=tg)
    return agent.process_update(db, {"update_id": next(_ids), "callback_query": {
        "id": "cb", "data": data, "from": {"id": int(user), "username": f"u{user}"},
        "message": {"message_id": 77, "chat": {"id": int(chat or user), "type": "private"}}}})


@pytest.fixture
def clock(monkeypatch):
    """process_update dùng giờ thật; cố định về ngày của test."""
    state = {"now": NOW}
    real = report._utc
    monkeypatch.setattr(report, "_utc", lambda now=None: real(now or state["now"]))
    return state


def button_data(message):
    return [b["callback_data"] for row in message["reply_markup"]["inline_keyboard"] for b in row]


# --- Mục 5: khách vô hiệu hóa / tạm ngưng ---

def test_inactive_and_paused_customers_are_out_of_every_flow(day):
    db, tg = day
    add(db, "LIVE", "9001", book("LIVE", 1_000_000))
    off = add(db, "TEST", "9002", {"TEST T11": tab_rows(["25/11"])})
    paused = add(db, "NGUNG", "9003", {"NGUNG T11": tab_rows(["25/11"])})
    off.is_active, paused.daily_report_paused = False, True
    db.commit()
    FakeSheets.requested.clear()

    checked = report.check_daily_report_sheets(db, now=NOW)
    assert [i["name"] for i in checked["customers"]] == ["LIVE"]
    assert (checked["has_yesterday_row"], checked["eligible_readable"]) == (1, 1)
    assert [c.name for c in report.paused_customers(db)] == ["NGUNG"]
    result = run(db, tg)
    assert result["status"] == "completed" and result["sent"] == 1
    resent = report.resend_updated_daily_report(db, actor="web:boss", notifier=tg, now=at(27, 10, 0), include_already_sent=True)
    assert [i["name"] for i in resent["customers"]] == ["LIVE"]
    assert not any("TEST" in m["text"] or "NGUNG" in m["text"] for m in tg.sent_messages)
    assert {sid for sid, _ in FakeSheets.requested} == {"PUBLICSHEET9001abcdefghijklmnopqrstuvwxyz"}
    assert actions(db, report.DAILY_REPORT_WAITING_ACTION) == []


@pytest.mark.parametrize("change", ["deactivate", "pause", "purge"])
def test_customer_removed_during_the_day_leaves_waiting_lists_and_summary(day, change):
    """Khách đã bị báo "Thiếu tab tháng" buổi sáng rồi mới bị xóa/tạm ngưng: không còn bám trong danh sách và tin tổng kết."""
    db, tg = day
    add(db, "LIVE", "9001", book("LIVE", 1_000_000))
    test = add(db, "TEST", "9002", {"TEST T11": tab_rows(["25/11"])})
    run(db, tg)
    assert report._waiting_customer_ids(db, "2026-12-27") == [test.id] and summaries(tg) == []
    if change == "purge":
        db.delete(test)
    elif change == "pause":
        test.daily_report_paused = True
    else:
        test.is_active = False
    db.commit()
    assert report._waiting_customer_ids(db, "2026-12-27") == []
    retry(db, tg, at(27, 9, 40))
    assert len(summaries(tg)) == 1 and "TEST" not in summaries(tg)[0] and "1/1 khách" in summaries(tg)[0]


def test_paused_customers_are_not_in_the_ratio_denominator(day):
    db, tg = day
    rows = team(db, 10, 1)  # 1/10 = 10% → hoãn; tạm ngưng 6 khách chưa có số → 1/4 = 25% → gửi
    for c in rows[4:]:
        c.daily_report_paused = True
    db.commit()
    assert run(db, tg)["status"] == "completed" and warnings(tg) == []


def test_pause_endpoint_is_admin_only_audited_and_idempotent(workspace):  # noqa: F811
    w = workspace
    cid = w.customers[0].id
    url = f"/api/v1/customers/{cid}/daily-report-paused"
    # Staff bị chặn kể cả với khách trong phạm vi được giao.
    assert w.client.patch(url, json={"paused": True}, headers=headers(w.staff)).status_code == 403
    w.db.refresh(w.customers[0])
    assert w.customers[0].daily_report_paused is False
    for _ in range(2):
        r = w.client.patch(url, json={"paused": True}, headers=headers(w.owner))
        assert r.status_code == 200 and r.json() == {"customer_id": cid, "daily_report_paused": True}
    listed = {c["id"]: c["daily_report_paused"] for c in w.client.get("/api/v1/customers", headers=headers(w.owner)).json()}
    assert listed == {cid: True, w.customers[1].id: False}
    assert w.client.patch(url, json={"paused": False}, headers=headers(w.owner)).json()["daily_report_paused"] is False
    rows = w.db.query(AuditLog).filter(AuditLog.action.like("customer_daily_report_%")).order_by(AuditLog.id).all()
    assert [(r.action, r.actor, r.entity_id) for r in rows] == [
        ("customer_daily_report_paused", "owner", str(cid)), ("customer_daily_report_resumed", "owner", str(cid))]
    assert w.client.patch(url, json={"paused": "yes"}, headers=headers(w.owner)).status_code == 422
    assert w.client.patch("/api/v1/customers/999999/daily-report-paused", json={"paused": True}, headers=headers(w.owner)).status_code == 404


def test_config_api_roundtrip_and_old_payload_keeps_new_fields(workspace):  # noqa: F811
    w = workspace
    url, body = "/api/v1/telegram/daily-report/config", {"enabled": True, "send_time": "09:10"}
    new = {"min_updated_ratio_pct": 30, "notify_staff_chat_id": STAFF_GROUP}
    assert w.client.put(url, json={**body, **new}, headers=headers(w.staff)).status_code == 403
    assert w.client.put(url, json={**body, **new}, headers=headers(w.owner)).status_code == 200
    assert w.client.put(url, json=body, headers=headers(w.owner)).status_code == 200
    got = w.client.get(url, headers=headers(w.owner)).json()
    assert {k: got[k] for k in new} == new and got["paused_customers"] == []
    for bad in ({"min_updated_ratio_pct": 101}, {"min_updated_ratio_pct": "20"}):
        assert w.client.put(url, json={**body, **bad}, headers=headers(w.owner)).status_code == 422
    assert w.client.put(url, json={**body, "notify_staff_chat_id": "abc"}, headers=headers(w.owner)).status_code == 400


def test_migration_roundtrip_keeps_customers(tmp_path):
    api_dir = Path(__file__).resolve().parents[1]
    url = f"sqlite:///{tmp_path / 'pause.db'}"
    config = Config(str(api_dir / "alembic.ini"))
    config.set_main_option("script_location", str(api_dir / "alembic"))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "f2e3f4a5b6c7")
    engine = sa.create_engine(url)
    try:
        table = sa.Table("customers", sa.MetaData(), autoload_with=engine)
        values = {c.name: "x" for c in table.columns if not c.nullable and c.server_default is None and c.name != "id"}
        for c in table.columns:
            if c.name in values and not isinstance(c.type, sa.String):
                values[c.name] = datetime(2026, 12, 1) if isinstance(c.type, sa.DateTime) else 1
        with engine.begin() as conn:
            conn.execute(table.insert().values(**{**values, "name": "GIU LAI"}))
        for _ in range(2):
            command.upgrade(config, "a3f4a5b6c7d8")
            with engine.connect() as conn:
                assert conn.execute(sa.text("SELECT name, daily_report_paused FROM customers")).all() == [("GIU LAI", 0)]
            command.downgrade(config, "f2e3f4a5b6c7")
            assert "daily_report_paused" not in {c["name"] for c in sa.inspect(engine).get_columns("customers")}
            with engine.connect() as conn:
                assert conn.execute(sa.text("SELECT name FROM customers")).scalar_one() == "GIU LAI"
    finally:
        engine.dispose()


# --- Mục 1: tạm hoãn ---

@pytest.mark.parametrize("updated", [0, 3])
def test_low_ratio_holds_everything_and_warns_admin_once(day, updated):
    db, tg = day
    team(db, 29, updated)
    assert run(db, tg)["status"] == "held"
    FakeSheets.requested.clear()
    for minute in range(11, 40):
        assert run(db, tg, at(27, 9, minute))["status"] == "held"
    assert FakeSheets.requested == []  # đang hoãn thì không đọc Sheet mỗi phút
    assert retry(db, tg, at(27, 9, 40))["status"] == "held" and FakeSheets.requested
    retry(db, tg, at(27, 17, 0))
    assert customer_msgs(tg) == [] and summaries(tg) == [] and len(tg.sent_messages) == 1
    (warning,) = warnings(tg)
    assert warning["text"] == (f"⚠️ Đã đến 09:10 nhưng mới có {updated}/29 khách có số liệu ngày 26/12. "
                               "Nghi ngờ nhân viên chưa cập nhật Sheet — bot tạm hoãn gửi báo cáo khách.")
    assert button_data(warning) == ["dr:chk:2026-12-27", "dr:snd:2026-12-27"]
    assert all(len(d.encode()) <= 64 for d in button_data(warning))
    assert [r.detail["status"] for r in actions(db, report.DAILY_REPORT_GATE_ACTION)] == ["HOLD_LOW_UPDATE_RATIO"]
    assert actions(db, report.DAILY_REPORT_SKIPPED_ACTION) == []  # không chốt "không chi tiêu"


@pytest.mark.parametrize("total,updated,held", [(29, 10, False), (10, 2, False), (29, 5, True), (29, 6, False)])
def test_threshold_boundary(day, total, updated, held):
    db, tg = day
    team(db, total, updated)
    result = run(db, tg)
    assert result["status"] == ("held" if held else "completed")
    assert len(customer_msgs(tg)) == (0 if held else updated) and len(summaries(tg)) == (0 if held else 1)


def test_zero_threshold_disables_hold_even_when_already_held(day):
    db, tg = day
    team(db, 5, 0)
    assert run(db, tg)["status"] == "held"
    save_telegram_daily_report_config(db, enabled=True, send_time="09:10", min_updated_ratio_pct=0)
    db.commit()
    assert run(db, tg, at(27, 9, 12))["status"] == "completed" and len(summaries(tg)) == 1


def test_retry_releases_hold_and_runs_full_pass_once(day):
    db, tg = day
    rows = team(db, 10, 1)
    run(db, tg)
    for i in (1, 2):
        edit_sheet(rows[i], book(f"KH{i:02d}", 2_000_000))
    result = retry(db, tg, at(27, 9, 40))
    assert result["sent"] == 3 and len(customer_msgs(tg)) == 3 and len(summaries(tg)) == 1
    run(db, tg, at(27, 9, 41))
    retry(db, tg, at(27, 10, 10))
    assert len(customer_msgs(tg)) == 3 and len(summaries(tg)) == 1 and len(warnings(tg)) == 1


def test_sheet_errors_are_outside_the_ratio_and_still_reported(day):
    db, tg = day
    team(db, 4, 0)
    add(db, "NOTAB", "9201", {"NOTAB T11": tab_rows(["25/11"])})
    run(db, tg)
    assert "0/4 khách" in warnings(tg)[0]["text"]
    errors = [m for m in tg.sent_messages if "NOTAB" in m["text"]]
    assert len(errors) == 1 and len(button_data(errors[0])) == 2


def test_staff_group_gets_plain_warning_without_buttons(day):
    db, tg = day
    save_telegram_daily_report_config(db, enabled=True, send_time="09:10", notify_staff_chat_id=STAFF_GROUP)
    db.commit()
    team(db, 5, 0)
    run(db, tg)
    run(db, tg, at(27, 9, 11))
    (staff,) = warnings(tg, STAFF_GROUP)
    assert not staff.get("reply_markup") and len(warnings(tg)) == 1


def test_config_defaults_validation_and_keep(day):
    db, _ = day
    save_telegram_daily_report_config(db, enabled=True, send_time="09:10", min_updated_ratio_pct=35, notify_staff_chat_id=STAFF_GROUP)
    save_telegram_daily_report_config(db, enabled=True, send_time="09:15")
    cfg = get_telegram_daily_report_config(db)
    assert (cfg["min_updated_ratio_pct"], cfg["notify_staff_chat_id"]) == (35, STAFF_GROUP)
    for bad in ({"min_updated_ratio_pct": 101}, {"min_updated_ratio_pct": -1}, {"notify_staff_chat_id": "@nhom"}):
        with pytest.raises(AppSettingsError):
            save_telegram_daily_report_config(db, enabled=True, send_time="09:10", **bad)


# --- Mục 2: nút Admin ---

def test_check_button_never_messages_customers(day, clock):
    db, tg = day
    rows = team(db, 6, 1)
    run(db, tg)
    edit_sheet(rows[1], book("KH01", 2_000_000))
    assert click(db, tg, "dr:chk:2026-12-27")["status"] == "processed"
    assert customer_msgs(tg) == [] and summaries(tg) == [] and tg.answers == ["Đang đọc Sheet…"]
    reply = [m for m in tg.sent_messages if "Kiểm tra số liệu ngày 26/12" in m["text"]][0]
    assert "2/6 khách" in reply["text"] and "Có chi tiêu: 2" in reply["text"] and "Sẽ gửi: 2" in reply["text"]
    assert button_data(reply) == ["dr:chk:2026-12-27", "dr:snd:2026-12-27"]


def test_send_button_sends_only_unsent_then_updated_summary_and_drops_button(day, clock):
    db, tg = day
    rows = team(db, 6, 0)
    run(db, tg)
    for i in range(3):
        edit_sheet(rows[i], book(f"KH{i:02d}", 2_000_000))
    clock["now"] = at(27, 9, 20)
    click(db, tg, "dr:snd:2026-12-27")
    assert len(customer_msgs(tg)) == 3
    assert len(summaries(tg)) == 1 and "(Cập nhật)" in summaries(tg)[0].split("\n")[0]
    reply = [m for m in tg.sent_messages if m["text"].startswith("📤 Đã gửi")][0]
    assert "Đã gửi 3 · Bỏ qua 3 · Lỗi 0" in reply["text"] and button_data(reply) == ["dr:chk:2026-12-27"]
    old = [m for m in tg.sent_messages if m.get("method") == "editMessageReplyMarkup"]
    assert old[-1]["reply_markup"] == {"inline_keyboard": []}
    assert actions(db, report.DAILY_REPORT_AUDIT_ACTION)[0].actor == f"tg:u{ADMIN}"
    # Bấm đúp: lượt 2 bị chặn; kể cả hết thời gian chờ thì khách cũng không nhận lại.
    assert click(db, tg, "dr:snd:2026-12-27")["status"] == "duplicate"
    buttons._finished.clear()
    click(db, tg, "dr:snd:2026-12-27")
    assert len(customer_msgs(tg)) == 3


def test_send_button_below_threshold_keeps_hold_and_never_locks_idle_customers(day, clock):
    db, tg = day
    rows = team(db, 10, 1)
    run(db, tg)
    clock["now"] = at(27, 9, 20)
    click(db, tg, "dr:snd:2026-12-27")
    assert len(customer_msgs(tg)) == 1 and actions(db, report.DAILY_REPORT_SKIPPED_ACTION) == []
    assert "Chưa có dòng số liệu hôm qua" in summaries(tg)[0] and "Không có chi tiêu" not in summaries(tg)[0]
    for i in (1, 2):
        edit_sheet(rows[i], book(f"KH{i:02d}", 2_000_000))
    retry(db, tg, at(27, 9, 40))
    assert len(customer_msgs(tg)) == 3 and len(summaries(tg)) == 2


def test_only_the_admin_who_clicks_is_accepted(day, clock):
    db, tg = day
    team(db, 5, 1)
    before = len(tg.sent_messages)
    # Người lạ và nhân viên trong whitelist, kể cả khi nút nằm trong khung chat của Admin.
    tg.allowed_chat_ids = [ADMIN, "2222"]
    for user, chat in (("5555", "5555"), ("5555", ADMIN), ("2222", ADMIN)):
        assert click(db, tg, "dr:snd:2026-12-27", user=user, chat=chat)["status"] == "rejected"
    assert len(tg.sent_messages) == before and customer_msgs(tg) == []
    assert tg.answers == ["⛔ Chỉ Admin mới có quyền dùng nút này."] * 3


@pytest.mark.parametrize("role,ok", [("ADMIN", True), ("OWNER", True), ("STAFF_OPS", False)])
def test_linked_staff_account_role_decides(day, clock, role, ok):
    db, tg = day
    user = StaffUser(username=f"gate-{role}", password_hash="x", role=role, is_active=True)
    db.add(user)
    db.flush()
    db.add(StaffMember(name=f"GATE-{role}", telegram_chat_id="7777", status="ACTIVE", user_id=user.id))
    db.commit()
    assert click(db, tg, "dr:chk:2026-12-27", user="7777")["status"] == ("processed" if ok else "rejected")


@pytest.mark.parametrize("data", ["dr:snd:2026-12-26", "dr:snd:x", "dr:xxx:2026-12-27", "dr:"])
def test_stale_or_malformed_button_does_nothing(day, clock, data):
    db, tg = day
    team(db, 2, 2)
    assert click(db, tg, data)["status"] == "error"
    assert tg.sent_messages == [] and len(tg.answers) == 1


def test_double_click_while_running_is_refused(day, clock, monkeypatch):
    db, tg = day
    team(db, 3, 3)
    agent = TelegramBotAgent(telegram_connector=tg)

    def press():
        return agent.process_update(db, {"update_id": next(_ids), "callback_query": {
            "id": "cb", "data": "dr:snd:2026-12-27", "from": {"id": int(ADMIN)},
            "message": {"message_id": 1, "chat": {"id": int(ADMIN), "type": "private"}}}}, True)

    assert press()["status"] == "processed"
    first, agent.deferred = agent.deferred, []
    assert press()["status"] == "duplicate" and agent.deferred == []
    agent.deferred = first
    agent.run_deferred(db)
    assert len(customer_msgs(tg)) == 3 and len(summaries(tg)) == 1


def test_failure_is_reported_and_can_be_retried(day, clock, monkeypatch):
    db, tg = day
    team(db, 1, 1)
    monkeypatch.setattr(report, "check_daily_report_sheets", lambda *a, **k: 1 / 0)
    click(db, tg, "dr:chk:2026-12-27")
    assert "không thành công" in tg.sent_messages[-1]["text"]
    monkeypatch.undo()
    assert buttons._claim("chk") is None
    buttons._release("chk", done=False)
