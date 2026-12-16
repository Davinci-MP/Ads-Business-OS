import os
from pathlib import Path

from types import SimpleNamespace

import alembic.command
import alembic.config
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.models import Customer, SyncedAdAccount, ViaProfile


@pytest.mark.parametrize("backend", ["sqlite", "postgresql"])
def test_shared_campaign_migration_roundtrip_preserves_primary_customer(tmp_path, backend):
    url = f"sqlite:///{tmp_path / 'shared-campaigns.db'}"
    if backend == "postgresql":
        url = os.environ.get("ADSOS_TEST_SHARED_MIGRATION_URL")
        if not url:
            pytest.skip("Requires a separate empty PostgreSQL test database.")
    api_dir = Path(__file__).resolve().parents[1]
    config = alembic.config.Config(str(api_dir / "alembic.ini"))
    config.set_main_option("script_location", str(api_dir / "alembic"))
    config.set_main_option("sqlalchemy.url", url)
    alembic.command.upgrade(config, "w3b4c5d6e7f8")
    engine = sa.create_engine(url)
    try:
        with Session(engine) as db:
            # SQL thuần: ORM Customer có cột mới hơn revision cũ này (vd. internal_note, D-107).
            db.execute(sa.text("INSERT INTO customers (name, fee_rate, recon_mode, profit_share_enabled, is_active, allow_bot_inbox, "
                               "public_sheet_url_locked, created_at) VALUES ('Migration primary fixture', 0.04, 'SIMPLE_FEE', false, true, false, false, '2026-12-16 00:00:00')"))
            customer = SimpleNamespace(id=db.execute(sa.text("SELECT id FROM customers WHERE name='Migration primary fixture'")).scalar_one())
            via = ViaProfile(uid="migration-shared", profile_name="Fixture", profile_dir="fixture", user_agent="pytest", encrypted_credentials="")
            db.add(via); db.flush()
            account = SyncedAdAccount(act_id="796211631483777", name="Shared fixture", via_profile_id=via.id, customer_id=customer.id)
            db.add(account); db.commit()
            primary_id, account_id = customer.id, account.id
        for attempt in range(2):
            alembic.command.upgrade(config, "head")
            assert {"account_customer_links", "campaign_spend_batches", "campaign_daily_spend"}.issubset(sa.inspect(engine).get_table_names())
            assert "customer_assignment_source" in {c["name"] for c in sa.inspect(engine).get_columns("campaigns")}
            with engine.connect() as conn:
                assert conn.execute(sa.text("SELECT customer_id FROM synced_ad_accounts WHERE id=:id"), {"id": account_id}).scalar_one() == primary_id
            if attempt == 0:
                alembic.command.downgrade(config, "w3b4c5d6e7f8")
                assert "campaign_daily_spend" not in sa.inspect(engine).get_table_names()
                assert "customer_assignment_source" not in {c["name"] for c in sa.inspect(engine).get_columns("campaigns")}
    finally:
        engine.dispose()
