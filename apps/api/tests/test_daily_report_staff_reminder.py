"""D-132: nhắc nhóm nhân viên cập nhật Sheet, nút "Đã cập nhật xong" / /done_sheet và đối chiếu nội bộ nghi quên nhập."""
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from app.models.finance import TelegramOutbox
from app.models.shared_account import AccountCustomerLink
from app.models.via import SyncedAdAccount, ViaProfile
from app.connectors.sheets import _READ_BATCH_CACHE
from app.connectors.telegram import TelegramAPIError
from app.services import daily_customer_report as report, telegram_daily_report_actions as buttons
from app.services.app_settings import AppSettingsError, get_telegram_daily_report_config, save_telegram_daily_report_config
from app.services.customer_campaign_spend import record_campaign_sync_error, store_campaign_spend
from app.services.daily_report_cross_check import NO_SPEND, POSSIBLE_MISSING_INPUT, UNKNOWN, cross_check_spend
from app.services.telegram_bot import TelegramBotAgent
from app.services.via_manager import upsert_daily_account_snapshot
from test_daily_report_manual_resend import actions, book, edit_sheet, summaries
from test_daily_report_public_sheet import (  # noqa: F401 — fixtures dùng lại
    ADMIN, _key, add, at, tab_rows, world,
)
from test_daily_report_update_gate import (  # noqa: F401
    STAFF_GROUP, _ids, button_data, click, clock, day, retry, run, team, warnings,
)
from test_staff_dashboard_rbac import headers, workspace  # noqa: F401

DONE = "dr:done:2026-12-27"
YESTERDAY = date(2026, 12, 26)
MORNING_AFTER = datetime(2026, 12, 27, 1, 0, tzinfo=timezone.utc)  # 08:00 27/12 giờ VN


@pytest.fixture
def staff(day, clock):  # noqa: F811
    db, tg = day
    save_telegram_daily_report_config(db, enabled=True, send_time="09:10", min_updated_ratio_pct=20, notify_staff_chat_id=STAFF_GROUP,
                                      staff_reminder_enabled=True, staff_reminder_time="08:50")
    db.commit()
    return db, tg


def remind(db, tg, hour=8, minute=50, day_=27):
    return buttons.run_staff_reminder_job(db, notifier=tg, now=at(day_, hour, minute))["status"]


def in_group(tg):
    return [m for m in tg.sent_messages if m["chat_id"] == STAFF_GROUP and m.get("method") is None]


def to_customers(tg):
    return [m for m in tg.sent_messages if m["chat_id"] not in (ADMIN, STAFF_GROUP)]


def command(db, tg, *, user, chat, kind="supergroup", text="/done_sheet"):
    return TelegramBotAgent(telegram_connector=tg).process_update(db, {"update_id": next(_ids), "message": {
        "message_id": 5, "text": text, "from": {"id": int(user), "username": f"u{user}"}, "chat": {"id": int(chat), "type": kind}}})


# --- Mục 3: nhắc sáng ---

def test_reminder_is_sent_once_per_day_with_done_button(staff):
    db, tg = staff
    assert remind(db, tg, 8, 49) == "outside_window" and tg.sent_messages == []
    assert remind(db, tg) == "sent"
    for minute in (51, 52, 59):
        assert remind(db, tg, 8, minute) == "already_sent"
    (msg,) = tg.sent_messages
    assert msg["chat_id"] == STAFF_GROUP and "26/12" in msg["text"] and button_data(msg) == [DONE] and len(DONE.encode()) <= 64
    assert remind(db, tg, day_=28) == "sent" and len(actions(db, buttons.STAFF_REMINDER_ACTION)) == 2


@pytest.mark.parametrize("change", [{"staff_reminder_enabled": False}, {"enabled": False}])
def test_reminder_is_off_when_switch_or_daily_report_is_off(staff, change):
    db, tg = staff
    save_telegram_daily_report_config(db, **{"enabled": True, "send_time": "09:10", **change})
    db.commit()
    assert remind(db, tg) == "disabled" and tg.sent_messages == []


def test_late_start_skips_and_failed_send_is_queued_not_repeated(staff, monkeypatch):
    db, tg = staff
    assert remind(db, tg, 9, 21) == "outside_window"

    def fail(*a, **k):
        raise TelegramAPIError("mất mạng")
    monkeypatch.setattr(tg, "send_message", fail)
    assert remind(db, tg) == "queued" and remind(db, tg, 8, 51) == "already_sent"
    assert db.query(TelegramOutbox).filter_by(chat_id=STAFF_GROUP).count() == 1


def test_config_defaults_validation_and_keep(day):  # noqa: F811
    db, _ = day
    cfg = get_telegram_daily_report_config(db)
    assert (cfg["staff_reminder_enabled"], cfg["staff_reminder_time"]) == (False, "08:50")
    base = {"enabled": True, "send_time": "09:10"}
    with pytest.raises(AppSettingsError, match="Chat ID nhóm nhân viên"):
        save_telegram_daily_report_config(db, **base, staff_reminder_enabled=True)
    save_telegram_daily_report_config(db, **base, notify_staff_chat_id=STAFF_GROUP, staff_reminder_enabled=True, staff_reminder_time="08:30")
    save_telegram_daily_report_config(db, **base)  # payload cũ giữ nguyên trường mới
    cfg = get_telegram_daily_report_config(db)
    assert (cfg["staff_reminder_enabled"], cfg["staff_reminder_time"]) == (True, "08:30")
    for bad in ({"staff_reminder_time": "8:50"}, {"staff_reminder_time": ""}, {"notify_staff_chat_id": ""}):
        with pytest.raises(AppSettingsError):
            save_telegram_daily_report_config(db, **base, **bad)


def test_config_api_is_admin_only(workspace):  # noqa: F811
    w = workspace
    url = "/api/v1/telegram/daily-report/config"
    body = {"enabled": True, "send_time": "09:10", "notify_staff_chat_id": STAFF_GROUP, "staff_reminder_enabled": True, "staff_reminder_time": "08:45"}
    assert w.client.put(url, json=body, headers=headers(w.staff)).status_code == 403
    assert w.client.put(url, json=body, headers=headers(w.owner)).status_code == 200
    got = w.client.get(url, headers=headers(w.owner)).json()
    assert (got["staff_reminder_enabled"], got["staff_reminder_time"]) == (True, "08:45")
    assert w.client.put(url, json={**body, "staff_reminder_time": "25:00"}, headers=headers(w.owner)).status_code == 422
    assert w.client.put(url, json={**body, "notify_staff_chat_id": ""}, headers=headers(w.owner)).status_code == 400


def test_reminder_job_is_scheduled_every_minute():
    from app.jobs.scheduler import build_scheduler
    job = {j.id: j for j in build_scheduler().get_jobs()}["daily_report_staff_reminder"]
    assert job.func is buttons.run_staff_reminder_job and job.trigger.interval.total_seconds() == 60


# --- Mục 3: nút chốt và lệnh ---

def test_done_below_threshold_answers_in_group_and_sends_nothing(staff):
    db, tg = staff
    team(db, 10, 1)
    assert click(db, tg, DONE, user="5555", chat=STAFF_GROUP)["status"] == "processed"
    (reply,) = in_group(tg)
    assert "1/10 khách" in reply["text"] and "CHƯA gửi" in reply["text"]
    assert len(tg.sent_messages) == 1 and tg.answers == ["Đang kiểm tra Sheet…"]  # nút nhắc vẫn còn để bấm lại
    assert actions(db, report.DAILY_REPORT_AUDIT_ACTION) == []


def test_done_after_hold_sends_customers_confirms_group_and_summarises_to_admin(staff, clock, monkeypatch):  # noqa: F811
    db, tg = staff
    rows = team(db, 10, 0)
    assert run(db, tg)["status"] == "held"
    for i in range(4):
        edit_sheet(rows[i], book(f"KH{i:02d}", 2_000_000))
    clock["now"] = at(27, 9, 25)
    caches, read = [], report._read_manual_batch
    monkeypatch.setattr(report, "_read_manual_batch", lambda *a: caches.append(_READ_BATCH_CACHE.get()) or read(*a))
    click(db, tg, DONE, user="5555", chat=STAFF_GROUP)
    assert len(to_customers(tg)) == 4 and len(summaries(tg)) == 1
    assert len(caches) == 2 and caches[0] is not None and caches[0] is caches[1]  # kiểm tra + gửi dùng chung một lần đọc Sheet
    confirm = in_group(tg)[-1]["text"]
    assert confirm.startswith("✅") and "4/10 khách" in confirm and "4 khách" in confirm
    assert "KH00" not in confirm and "2.000.000" not in confirm and "2,000,000" not in confirm  # nhóm nhân viên không nhận số tiền
    assert actions(db, report.DAILY_REPORT_AUDIT_ACTION)[0].actor == "tg:u5555"
    assert [m for m in tg.sent_messages if m.get("method") == "editMessageReplyMarkup"][-1]["chat_id"] == STAFF_GROUP
    # Hết thời gian chờ rồi bấm lại, và các lượt tự động sau đó: không khách nào nhận trùng.
    buttons._finished.clear()
    click(db, tg, DONE, user="5555", chat=STAFF_GROUP)
    run(db, tg, at(27, 9, 26))
    retry(db, tg, at(27, 9, 40))
    assert len(to_customers(tg)) == 4


def test_done_before_send_time_does_not_block_the_main_run(staff, clock):  # noqa: F811
    db, tg = staff
    rows = team(db, 5, 3)
    clock["now"] = at(27, 8, 55)
    click(db, tg, DONE, user="5555", chat=STAFF_GROUP)
    assert len(to_customers(tg)) == 3
    edit_sheet(rows[4], book("KH04", 1_500_000))
    run(db, tg)
    assert len(to_customers(tg)) == 4


def test_done_cooldown_is_two_minutes(staff, monkeypatch):
    db, tg = staff
    team(db, 10, 1)
    clock_ = [1000.0]
    monkeypatch.setattr(buttons.time, "monotonic", lambda: clock_[0])
    click(db, tg, DONE, user="5555", chat=STAFF_GROUP)
    clock_[0] += 119
    assert click(db, tg, DONE, user="6666", chat=STAFF_GROUP)["status"] == "duplicate" and len(in_group(tg)) == 1
    assert command(db, tg, user="6666", chat=STAFF_GROUP)["status"] == "duplicate"
    clock_[0] += 2
    assert click(db, tg, DONE, user="5555", chat=STAFF_GROUP)["status"] == "processed"


def test_done_button_and_command_only_from_staff_group_or_admin(staff):
    db, tg = staff
    team(db, 2, 2)
    assert click(db, tg, DONE, user="5555", chat="-1009999")["status"] == "rejected"
    # Thành viên nhóm nhân viên không dùng được nút gửi của Admin.
    assert click(db, tg, "dr:snd:2026-12-27", user="5555", chat=STAFF_GROUP)["status"] == "rejected"
    command(db, tg, user="5555", chat="-1009999")
    command(db, tg, user="5555", chat="5555", kind="private")
    assert to_customers(tg) == [m for m in tg.sent_messages if m["chat_id"] == "5555"] and summaries(tg) == []
    assert actions(db, report.DAILY_REPORT_AUDIT_ACTION) == []
    assert command(db, tg, user=ADMIN, chat=ADMIN, kind="private")["status"] == "processed"
    assert len(actions(db, report.DAILY_REPORT_AUDIT_ACTION)) == 2


def test_command_from_staff_group_with_bot_suffix(staff):
    db, tg = staff
    team(db, 3, 3)
    assert command(db, tg, user="5555", chat=STAFF_GROUP, text="/done_sheet@davinci_bot")["status"] == "processed"
    assert len(to_customers(tg)) == 3 and in_group(tg)[0]["text"].startswith("✅")


def test_no_configured_group_means_nobody_but_admin(day, clock):  # noqa: F811
    db, tg = day
    assert click(db, tg, DONE, user="5555", chat="5555")["status"] == "rejected"


def test_done_when_daily_report_is_off_or_nothing_readable(staff):
    db, tg = staff
    add(db, "NOTAB", "9201", {"NOTAB T11": tab_rows(["25/11"])})
    click(db, tg, DONE, user="5555", chat=STAFF_GROUP)
    assert "chưa đọc được Sheet" in in_group(tg)[-1]["text"]
    save_telegram_daily_report_config(db, enabled=False, send_time="09:10")
    db.commit()
    buttons._finished.clear()
    click(db, tg, DONE, user="5555", chat=STAFF_GROUP)
    assert "đang tắt" in in_group(tg)[-1]["text"] and len(tg.sent_messages) == 2


# --- Mục 4: đối chiếu nội bộ ---

def account(db, customer, act, *, total_spend=0.0):
    via = db.query(ViaProfile).filter_by(uid="cross-check").first()
    if via is None:
        via = ViaProfile(uid="cross-check", profile_name="x", profile_dir="x", user_agent="x", encrypted_credentials="x")
        db.add(via)
        db.flush()
    acc = SyncedAdAccount(act_id=act, via_profile_id=via.id, customer_id=customer.id, name=act, currency="VND",
                          total_spend=total_spend, amount_spent=total_spend, spend_today=total_spend)
    db.add(acc)
    db.commit()
    return acc


def dated(db, acc, amount, *, when=MORNING_AFTER, day_=YESTERDAY):
    upsert_daily_account_snapshot(db, acc, day_, Decimal(amount), now=when)
    db.commit()


def test_cross_check_only_trusts_verified_spend_of_that_day(day):  # noqa: F811
    db, _ = day
    names = ["SPENT", "ZERO", "MIDDAY0", "OLD", "LIFETIME", "NOACC", "PARTIAL"]
    c = {n: add(db, n, f"93{i:02d}", book(n)) for i, n in enumerate(names)}
    dated(db, account(db, c["SPENT"], "700000001"), "777123")
    dated(db, account(db, c["ZERO"], "700000002"), "0")
    dated(db, account(db, c["MIDDAY0"], "700000003"), "0", when=datetime(2026, 12, 26, 5, 0, tzinfo=timezone.utc))  # trưa 26/12: ngày chưa hết
    dated(db, account(db, c["OLD"], "700000004"), "999999", day_=date(2026, 12, 25))
    account(db, c["LIFETIME"], "700000005", total_spend=88_000_000.0)  # chỉ có tổng lũy kế kiểu SMIT, không có ngày
    dated(db, account(db, c["PARTIAL"], "700000006"), "0")
    account(db, c["PARTIAL"], "700000007")
    checks = cross_check_spend(db, list(c.values()), YESTERDAY)
    assert {n: checks[x.id] for n, x in c.items()} == {
        "SPENT": POSSIBLE_MISSING_INPUT, "ZERO": NO_SPEND, "MIDDAY0": UNKNOWN, "OLD": UNKNOWN,
        "LIFETIME": UNKNOWN, "NOACC": UNKNOWN, "PARTIAL": UNKNOWN}


def test_shared_account_counts_only_the_customers_own_campaigns(day):  # noqa: F811
    db, _ = day
    alpha, beta = add(db, "ALPHA", "9401", book("ALPHA")), add(db, "BETA", "9402", book("BETA"))
    acc = account(db, alpha, "700000011")
    db.add(AccountCustomerLink(account_id=acc.id, customer_id=beta.id, active=True))
    db.commit()
    db.refresh(acc)
    both = [alpha, beta]
    assert set(cross_check_spend(db, both, YESTERDAY).values()) == {UNKNOWN}
    store_campaign_spend(db, acc, YESTERDAY, YESTERDAY, {"campaigns": [{"id": "81", "name": "ALPHA sale"}, {"id": "82", "name": "BETA sale"}],
        "insights": [{"campaign_id": "81", "date_start": "2026-12-26", "date_stop": "2026-12-26", "spend": "500000", "account_currency": "VND"}]},
        fetched_at=MORNING_AFTER)
    db.commit()
    assert cross_check_spend(db, both, YESTERDAY) == {alpha.id: POSSIBLE_MISSING_INPUT, beta.id: NO_SPEND}
    record_campaign_sync_error(db, acc, YESTERDAY, YESTERDAY, RuntimeError("x"))
    db.commit()
    assert cross_check_spend(db, both, YESTERDAY)[beta.id] == UNKNOWN


def test_flag_is_shown_to_admin_and_internal_amount_never_leaves(staff):
    db, tg = staff
    team(db, 5, 5)
    forgot = add(db, "FORGOT", "9501", book("FORGOT"))
    debt = add(db, "DEBT", "9502", book("DEBT", balance=-700_000))
    add(db, "IDLE", "9503", book("IDLE"))
    dated(db, account(db, forgot, "700000021"), "777123")
    dated(db, account(db, debt, "700000022"), "888456")

    checked = report.check_daily_report_sheets(db, now=at(27, 9, 5))
    flags = {i["name"]: i["missing_input_check"] for i in checked["customers"]}
    assert flags["FORGOT"] == flags["DEBT"] == POSSIBLE_MISSING_INPUT and flags["IDLE"] == UNKNOWN and flags["KH00"] is None
    assert checked["counts"]["possible_missing_input"] == 2 and tg.sent_messages == []
    assert run(db, tg)["missing_input_notified"] is True
    run(db, tg, at(27, 9, 11))
    retry(db, tg, at(27, 9, 40))
    notices = [m for m in tg.sent_messages if "Nghi quên nhập (SMIT có tiêu): 2 khách" in m["text"]]
    assert len(notices) == 1 and notices[0]["chat_id"] == ADMIN and "IDLE" not in notices[0]["text"]
    assert len(button_data(notices[0])) == 2
    assert not [m for m in to_customers(tg) if m["chat_id"] == "9501"] and not [m for m in to_customers(tg) if m["chat_id"] == "9502"]
    everything = " ".join(m["text"] for m in tg.sent_messages) + str(checked)
    for leaked in ("777123", "777,123", "777.123", "888456", "888,456", "888.456"):
        assert leaked not in everything


def test_hold_warning_lists_suspects_for_admin_only(staff):
    db, tg = staff
    rows = team(db, 10, 0)
    dated(db, account(db, rows[0], "700000031"), "777123")
    run(db, tg)
    assert "Nghi quên nhập (SMIT có tiêu): 1 khách" in warnings(tg)[0]["text"] and "• KH00" in warnings(tg)[0]["text"]
    assert "Nghi quên nhập" not in warnings(tg, STAFF_GROUP)[0]["text"]
    retry(db, tg, at(27, 9, 40))
    assert len([m for m in tg.sent_messages if "Nghi quên nhập" in m["text"]]) == 1


def test_check_button_lists_suspects_and_no_data_is_never_a_false_alarm(staff):
    db, tg = staff
    rows = team(db, 3, 1)
    click(db, tg, "dr:chk:2026-12-27")
    assert "Nghi quên nhập" not in tg.sent_messages[0]["text"]
    dated(db, account(db, rows[2], "700000041"), "777123")
    buttons._finished.clear()
    before = len(tg.sent_messages)
    click(db, tg, "dr:chk:2026-12-27")
    assert "• KH02" in tg.sent_messages[before]["text"]


# --- Giữ lại khách nghi quên nhập có số dư thấp ---

def low_balance(db, name, chat, act, *, spend="777123"):
    cust = add(db, name, chat, book(name, balance=-700_000))
    if spend is not None:
        dated(db, account(db, cust, act), spend)
    return cust


def test_low_balance_suspect_waits_and_is_sent_after_input(staff):
    db, tg = staff
    team(db, 5, 5)
    debt = low_balance(db, "DEBT", "9601", "700000051")
    low_balance(db, "NODATA", "9602", None, spend=None)
    low_balance(db, "REALZERO", "9603", "700000053", spend="0")
    got = lambda chat: [m for m in to_customers(tg) if m["chat_id"] == chat]  # noqa: E731
    assert run(db, tg)["waiting"] == 1
    assert got("9601") == [] and len(got("9602")) == len(got("9603")) == 1  # không nghi ngờ: nhắc số dư như D-128
    run(db, tg, at(27, 9, 11))
    retry(db, tg, at(27, 9, 40))
    assert got("9601") == [] and summaries(tg) == []
    edit_sheet(debt, book("DEBT", 1_500_000, balance=-700_000))
    retry(db, tg, at(27, 10, 10))
    retry(db, tg, at(27, 10, 40))
    assert len(got("9601")) == 1 and "1.500.000" in got("9601")[0]["text"].replace(",", ".")
    assert len(summaries(tg)) == 1


def test_held_customer_not_entered_by_end_of_day_is_reported_to_admin_only(staff):
    db, tg = staff
    team(db, 5, 5)
    low_balance(db, "DEBT", "9601", "700000051")
    run(db, tg)
    retry(db, tg, at(27, 17, 0))
    assert not [m for m in to_customers(tg) if m["chat_id"] == "9601"]
    assert "DEBT: Nghi quên nhập, chờ nhân viên cập nhật Sheet" in summaries(tg)[0]


@pytest.mark.parametrize("hour,minute", [(8, 55), (9, 25)])
@pytest.mark.parametrize("include_sent", [False, True])
def test_manual_resend_holds_suspect_then_auto_run_sends_it(staff, hour, minute, include_sent):
    db, tg = staff
    team(db, 5, 5)
    debt = low_balance(db, "DEBT", "9601", "700000051")
    result = report.resend_updated_daily_report(db, actor="t", include_already_sent=include_sent, notifier=tg, now=at(27, hour, minute))
    item = {i["name"]: i for i in result["customers"]}["DEBT"]
    assert (item["held_for_input"], item["will_send"], item["matches_filter"]) == (True, False, False)
    assert result["held_for_input"] == 1 and result["sent"] == 5
    assert not [m for m in to_customers(tg) if m["chat_id"] == "9601"]
    edit_sheet(debt, book("DEBT", 1_500_000, balance=-700_000))
    run(db, tg, at(27, 9, 26))
    retry(db, tg, at(27, 9, 40))
    assert len([m for m in to_customers(tg) if m["chat_id"] == "9601"]) == 1


def test_done_reply_tells_staff_how_many_are_held_without_names(staff):
    db, tg = staff
    team(db, 5, 5)
    low_balance(db, "DEBT", "9601", "700000051")
    click(db, tg, DONE, user="5555", chat=STAFF_GROUP)
    text = in_group(tg)[-1]["text"]
    assert "1 khách nghi còn thiếu số liệu" in text and "DEBT" not in text
