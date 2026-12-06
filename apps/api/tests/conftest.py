from datetime import datetime, timezone
from pathlib import Path

import alembic.command
import alembic.config
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import AdAccount, AdAccountAssignment, Base, Campaign, Customer
from app.models.campaign import RECOGNITION_CONFIRMED, RECOGNITION_UNRECOGNIZED
from app.models.customer import RECON_PROFIT_SHARE
from app.core.config import settings
from cryptography.fernet import Fernet

API_DIR = Path(__file__).resolve().parents[1]
TEST_DB_FILE = API_DIR / "test_adsos.db"


@pytest.fixture(autouse=True)
def default_test_fernet_key(monkeypatch):
    """Đảm bảo mọi test suite đều có Fernet test key hợp lệ, không phụ thuộc plaintext fallback."""
    if not getattr(settings, "exchange_master_key", ""):
        key = Fernet.generate_key().decode()
        monkeypatch.setattr(settings, "exchange_master_key", key)


@pytest.fixture(autouse=True)
def default_test_telegram_mock(monkeypatch):
    """Đảm bảo các unit test không gửi HTTP request thật tới Telegram Bot API khi .env có live token."""
    monkeypatch.setattr(settings, "telegram_bot_token", "")


@pytest.fixture(autouse=True)
def _no_via_meta_tokens(monkeypatch):
    """DB test dùng chung cả phiên: VIA ACTIVE do test khác tạo sẽ biến connector job thành
    live. Mặc định tắt nguồn token VIA; test nào cần thì tự bật lại (xem test_meta_tokens)."""
    from app.services import meta_tokens

    monkeypatch.setattr(meta_tokens, "via_token_sources", lambda session: ({}, []))


@pytest.fixture(autouse=True)
def _reset_sheets_shared_state():
    """Cooldown/pacing Google Sheets và cache đọc Sheet của dashboard là trạng thái toàn tiến trình:
    đặt lại trước/sau mỗi test (pacing = 0 cho nhanh; test pacing tự đặt lại khoảng giãn cách)."""
    from app.connectors import sheets
    from app.services import dashboard_customer_finance

    sheets._GATE.reset(min_interval=0.0)
    dashboard_customer_finance.clear_direct_read_cache()
    yield
    sheets._GATE.reset(min_interval=0.0)
    dashboard_customer_finance.clear_direct_read_cache()


@pytest.fixture(autouse=True)
def _local_admin_bypass(monkeypatch):
    """Bộ test cũ gọi API như máy dev không đăng nhập. Test default-deny tự tắt cờ này."""
    monkeypatch.setattr(settings, "local_admin_bypass", True)
    monkeypatch.setattr(settings, "app_env", "local")


def datetime_utc(year, month, day, hour=0, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


@pytest.fixture(scope="session")
def engine():
    url = f"sqlite:///{TEST_DB_FILE}"
    if TEST_DB_FILE.exists():
        TEST_DB_FILE.unlink()
    alembic_cfg = alembic.config.Config(str(API_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(API_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", url)
    alembic.command.upgrade(alembic_cfg, "head")
    engine = create_engine(url, future=True)
    yield engine
    engine.dispose()
    if TEST_DB_FILE.exists():
        TEST_DB_FILE.unlink()


@pytest.fixture()
def db(engine):
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture
def isolated_db():
    """Exact aggregate tests must not count committed rows from unrelated fixtures."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


@pytest.fixture
def admin_headers(db, monkeypatch):
    """JWT thật cho Admin của DB test; không override hoặc bỏ qua auth guard."""
    from uuid import uuid4
    from app.core.security import create_access_token
    from app.models.staff import StaffAuditLog, StaffUser

    monkeypatch.setattr(settings, "staff_auth_secret", "backend-admin-fixture-signing-key")
    admin = StaffUser(username=f"test_admin_{uuid4().hex}", full_name="Test Admin", role="ADMIN",
                      password_hash="unused-by-token-fixture", is_active=True)
    db.add(admin)
    db.commit()
    try:
        yield {"Authorization": f"Bearer {create_access_token(admin.id, token_version=admin.token_version)}"}
    finally:
        db.rollback()
        db.query(StaffAuditLog).filter_by(staff_id=admin.id).delete(synchronize_session=False)
        db.delete(admin)
        db.commit()


@pytest.fixture
def admin_client(db, admin_headers):
    from fastapi.testclient import TestClient
    from app.db import get_db
    from app.main import app

    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app, headers=admin_headers)
    try:
        yield client
    finally:
        client.close()
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)


@pytest.fixture
def isolated_dashboard_customers(db):
    """Operational totals must not include committed customers left by unrelated tests."""
    from app.models.app_setting import AppSetting
    from app.services.app_settings import GLOBAL_FX_RATES_KEY, FX_RATES_BY_MONTH_KEY, CUSTOMER_FEE_BY_MONTH_KEY
    keys = [GLOBAL_FX_RATES_KEY, FX_RATES_BY_MONTH_KEY, CUSTOMER_FEE_BY_MONTH_KEY]
    original_fx = {row.key: row.encrypted_value for row in db.query(AppSetting).filter(AppSetting.key.in_(keys)).all()}
    db.query(AppSetting).filter(AppSetting.key.like("dashboard_frozen:%") | AppSetting.key.in_(keys)).delete(synchronize_session=False)
    previous = {row.id: row.is_active for row in db.query(Customer).all()}
    db.query(Customer).update({Customer.is_active: False}, synchronize_session=False)
    db.commit()
    yield
    db.rollback()
    db.query(AppSetting).filter(AppSetting.key.like("dashboard_frozen:%") | AppSetting.key.in_(keys)).delete(synchronize_session=False)
    for key, value in original_fx.items():
        db.merge(AppSetting(key=key, encrypted_value=value))
    for row in db.query(Customer).all():
        row.is_active = previous.get(row.id, False)
    db.commit()


def make_customer(session, name, **kwargs):
    customer = Customer(name=name, **kwargs)
    session.add(customer)
    session.commit()
    return customer


def make_profit_share_customer(session, name):
    return make_customer(session, name, recon_mode=RECON_PROFIT_SHARE, profit_share_enabled=True)


def make_campaign(session, meta_campaign_id, customer=None, name="1025-KH", meta_status="ACTIVE", stopped_at=None):
    account = AdAccount(
        meta_ad_account_id=f"act_{meta_campaign_id}",
        name="acc",
        timezone_name="Asia/Ho_Chi_Minh",
    )
    session.add(account)
    session.flush()
    if customer is not None:
        session.add(
            AdAccountAssignment(customer_id=customer.id, ad_account_id=account.id, valid_from=datetime_utc(2026, 10, 1))
        )
        session.flush()
    campaign = Campaign(
        meta_campaign_id=meta_campaign_id,
        ad_account_id=account.id,
        customer_id=customer.id if customer is not None else None,
        name=name,
        recognition_status=RECOGNITION_CONFIRMED if customer is not None else RECOGNITION_UNRECOGNIZED,
        meta_status=meta_status,
        stopped_at=stopped_at,
    )
    session.add(campaign)
    session.commit()
    return campaign


def add_snapshot(session, campaign, at, amount, is_checkpoint_9h=False, data_status="VERIFIED"):
    from decimal import Decimal

    from app.models.spend import SpendSnapshot

    snapshot = SpendSnapshot(
        campaign_id=campaign.id,
        snapshot_at=at,
        spend_amount=Decimal(amount),
        is_checkpoint_9h=is_checkpoint_9h,
        data_status=data_status,
    )
    session.add(snapshot)
    session.commit()
    return snapshot
