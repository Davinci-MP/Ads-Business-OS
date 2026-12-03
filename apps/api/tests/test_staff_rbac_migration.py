"""RBAC migration preserves historical users and can be rolled back independently."""
import os
from pathlib import Path

import alembic.command
import alembic.config
import pytest
import sqlalchemy as sa


@pytest.mark.parametrize("backend", ["sqlite", "postgresql"])
def test_staff_rbac_migration_roundtrip(tmp_path, backend):
    url = f"sqlite:///{tmp_path / 'staff-rbac.db'}"
    if backend == "postgresql":
        url = os.environ.get("ADSOS_TEST_STAFF_MIGRATION_URL")
        if not url:
            pytest.skip("Requires a separate empty PostgreSQL test database.")
    api_dir = Path(__file__).resolve().parents[1]
    config = alembic.config.Config(str(api_dir / "alembic.ini"))
    config.set_main_option("script_location", str(api_dir / "alembic"))
    config.set_main_option("sqlalchemy.url", url)
    alembic.command.upgrade(config, "p5e6f7a8b9c0")
    engine = sa.create_engine(url)
    try:
        with engine.connect() as conn:
            before = conn.execute(sa.text("SELECT id, username, password_hash, role FROM staff_users")).all()
        assert before
        alembic.command.upgrade(config, "head")
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT id, username, password_hash, role FROM staff_users")).all() == before
            assert conn.execute(sa.text("SELECT token_version, team_ids, permissions FROM staff_users")).first() == (1, None, None)
        alembic.command.downgrade(config, "p5e6f7a8b9c0")
        assert "token_version" not in {c["name"] for c in sa.inspect(engine).get_columns("staff_users")}
        alembic.command.upgrade(config, "head")
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT id, username, password_hash, role FROM staff_users")).all() == before
    finally:
        engine.dispose()
