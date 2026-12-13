"""Roundtrip on an isolated DB; old inbox content and nullable identities survive."""
import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
import sqlalchemy as sa


@pytest.mark.parametrize("backend", ["sqlite", "postgresql"])
def test_group_history_migration_roundtrip(tmp_path, backend):
    url = f"sqlite:///{tmp_path / 'telegram-history.db'}"
    if backend == "postgresql":
        url = os.environ.get("ADSOS_TEST_TELEGRAM_HISTORY_URL")
        if not url:
            pytest.skip("Requires a separate empty PostgreSQL test database")
    api_dir = Path(__file__).resolve().parents[1]
    config = Config(str(api_dir / "alembic.ini"))
    config.set_main_option("script_location", str(api_dir / "alembic"))
    config.set_main_option("sqlalchemy.url", url)
    assert ScriptDirectory.from_config(config).get_heads() == ["y5d6e7f8a9b0"]
    command.upgrade(config, "x4c5d6e7f8a9")
    engine = sa.create_engine(url)
    with engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO telegram_messages (chat_id, direction, text, is_read, created_at) "
                             "VALUES ('-100700001', 'INBOUND', 'legacy retained', false, '2026-12-12 10:00:00')"))
    for attempt in range(2):
        command.upgrade(config, "head")
        columns = {c["name"] for c in sa.inspect(engine).get_columns("telegram_messages")}
        assert {"sender_telegram_id", "sender_display_name", "sender_role", "telegram_message_id", "sent_at", "edited_at"} <= columns
        with engine.begin() as conn:
            assert conn.execute(sa.text("SELECT text FROM telegram_messages ORDER BY id LIMIT 1")).scalar_one() == "legacy retained"
            conn.execute(sa.text("INSERT INTO telegram_messages (chat_id, direction, text, is_read, created_at, telegram_message_id) "
                                 "VALUES ('-100700001', 'INBOUND', 'new history', false, '2026-12-13 10:00:00', 55)"))
        with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
            conn.execute(sa.text("INSERT INTO telegram_messages (chat_id, direction, text, is_read, created_at, telegram_message_id) "
                                 "VALUES ('-100700001', 'INBOUND', 'duplicate', false, '2026-12-13 10:00:00', 55)"))
        if attempt == 0:
            command.downgrade(config, "x4c5d6e7f8a9")
            assert "sent_at" not in {c["name"] for c in sa.inspect(engine).get_columns("telegram_messages")}
            with engine.connect() as conn:
                assert conn.execute(sa.text("SELECT count(*) FROM telegram_messages")).scalar_one() == 2
    engine.dispose()
