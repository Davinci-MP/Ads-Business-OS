"""upgrade -> downgrade -> upgrade trên DB riêng; dữ liệu cũ (tin nhắn, phiếu bill Leader) không mất."""
import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
import sqlalchemy as sa


@pytest.mark.parametrize("backend", ["sqlite", "postgresql"])
def test_group_bill_ai_migration_roundtrip(tmp_path, backend):
    url = f"sqlite:///{tmp_path / 'bill-ai.db'}"
    if backend == "postgresql":
        url = os.environ.get("ADSOS_TEST_TELEGRAM_BILL_URL")
        if not url:
            pytest.skip("Requires a separate empty PostgreSQL test database")
    api_dir = Path(__file__).resolve().parents[1]
    config = Config(str(api_dir / "alembic.ini"))
    config.set_main_option("script_location", str(api_dir / "alembic"))
    config.set_main_option("sqlalchemy.url", url)
    assert ScriptDirectory.from_config(config).get_heads() == ["f2e3f4a5b6c7"]
    command.upgrade(config, "y5d6e7f8a9b0")
    engine = sa.create_engine(url)
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO topup_submissions (group_chat_id, status, created_at) VALUES ('-100900001', 'PENDING', '2026-12-12 10:00:00')"))
        conn.execute(sa.text("INSERT INTO telegram_messages (chat_id, direction, text, is_read, created_at, telegram_message_id) "
                             "VALUES ('-100900001', 'INBOUND', 'legacy retained', false, '2026-12-12 10:00:00', 1)"))
    for attempt in range(2):
        command.upgrade(config, "head")
        insp = sa.inspect(engine)
        assert {"media_type", "telegram_file_id", "bill_scan_status", "bill_scan_attempts", "group_title", "reply_to_message_id", "reply_to_text", "reply_to_sender_name", "reply_to_sender_telegram_id"} <= {c["name"] for c in insp.get_columns("telegram_messages")}
        assert {"sent_by_user_id", "status", "send_error", "read_at", "read_by_user_id"} <= {c["name"] for c in insp.get_columns("telegram_messages")}
        with engine.begin() as conn:  # D-102: tin cũ mặc định SENT
            assert conn.execute(sa.text("SELECT status FROM telegram_messages ORDER BY id LIMIT 1")).scalar_one() == "SENT"
        assert {"source", "amount", "ai_amount", "transaction_ref", "duplicate_warning", "telegram_message_id", "suggested_customer_id", "suggested_confidence", "match_reason", "sender_display_name"} <= {c["name"] for c in insp.get_columns("topup_submissions")}
        with engine.begin() as conn:
            assert conn.execute(sa.text("SELECT source FROM topup_submissions ORDER BY id LIMIT 1")).scalar_one() == "LEADER"
            assert conn.execute(sa.text("SELECT bill_scan_attempts FROM telegram_messages ORDER BY id LIMIT 1")).scalar_one() == 0
            conn.execute(sa.text("INSERT INTO topup_submissions (group_chat_id, telegram_message_id, status, created_at, source) "
                                 "VALUES ('-100900001', 9, 'PENDING', '2026-12-13 10:00:00', 'AI_GROUP')"))
        with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:  # chống trùng (nhóm, tin)
            conn.execute(sa.text("INSERT INTO topup_submissions (group_chat_id, telegram_message_id, status, created_at, source) "
                                 "VALUES ('-100900001', 9, 'PENDING', '2026-12-13 10:00:00', 'AI_GROUP')"))
        assert "push_subscriptions" in sa.inspect(engine).get_table_names()  # D-106
        assert "internal_note" in {c["name"] for c in sa.inspect(engine).get_columns("customers")}  # D-107
        assert {"material_buyers", "material_vias", "material_sales", "material_purchases", "material_fund_entries",
                "material_ad_account_assignments", "material_settings"} <= set(sa.inspect(engine).get_table_names())  # D-113
        d112 = {"exchange_rate", "converted_vnd_amount", "sheet_sync_status", "sheet_tab_name", "sheet_row", "sheet_synced_at", "sheet_sync_error"}
        assert d112 <= {c["name"] for c in sa.inspect(engine).get_columns("topup_submissions")}  # D-112
        if attempt == 0:
            command.downgrade(config, "e1d2e3f4a5b6")  # chỉ gỡ module Kho nguyên liệu (D-113)
            assert not [t for t in sa.inspect(engine).get_table_names() if t.startswith("material_")]
            assert "customers" in sa.inspect(engine).get_table_names()
            command.downgrade(config, "d0c1d2e3f4a5")  # chỉ gỡ tỉ giá/ghi Sheet
            assert not d112 & {c["name"] for c in sa.inspect(engine).get_columns("topup_submissions")}
            assert "suggested_customer_id" in {c["name"] for c in sa.inspect(engine).get_columns("topup_submissions")}
            command.downgrade(config, "c9b0c1d2e3f4")  # chỉ gỡ ghi chú nội bộ
            assert "internal_note" not in {c["name"] for c in sa.inspect(engine).get_columns("customers")}
            assert "push_subscriptions" in sa.inspect(engine).get_table_names()
            command.downgrade(config, "b8a9b0c1d2e3")  # chỉ gỡ Web Push
            assert "push_subscriptions" not in sa.inspect(engine).get_table_names()
            assert "sent_by_user_id" in {c["name"] for c in sa.inspect(engine).get_columns("telegram_messages")}
            command.downgrade(config, "a7f8a9b0c1d2")  # chỉ gỡ D-102 (Live Chat)
            assert "sent_by_user_id" not in {c["name"] for c in sa.inspect(engine).get_columns("telegram_messages")}
            assert "suggested_customer_id" in {c["name"] for c in sa.inspect(engine).get_columns("topup_submissions")}
            command.downgrade(config, "z6e7f8a9b0c1")  # chỉ gỡ D-101, dữ liệu D-099 còn nguyên
            assert "suggested_customer_id" not in {c["name"] for c in sa.inspect(engine).get_columns("topup_submissions")}
            assert "amount" in {c["name"] for c in sa.inspect(engine).get_columns("topup_submissions")}
            command.downgrade(config, "y5d6e7f8a9b0")
            assert "amount" not in {c["name"] for c in sa.inspect(engine).get_columns("topup_submissions")}
            with engine.connect() as conn:
                assert conn.execute(sa.text("SELECT count(*) FROM telegram_messages")).scalar_one() == 1
                assert conn.execute(sa.text("SELECT count(*) FROM topup_submissions")).scalar_one() == 2
    engine.dispose()
