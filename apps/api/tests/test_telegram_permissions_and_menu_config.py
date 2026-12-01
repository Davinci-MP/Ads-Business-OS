"""Kiểm thử Ma trận Quyền Telegram Bot (4 vai trò) & Cấu hình Menu Lệnh (4 scope)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.connectors.telegram import TelegramBotConnector
from app.db import get_db
from app.main import app
from app.models.campaign import Campaign, RECOGNITION_CONFIRMED
from app.models.customer import Customer
from app.models.ad_account import AdAccount
from app.models.telegram import TelegramBotConfig
from app.services.app_settings import TELEGRAM_COMMAND_MENUS_KEY, TELEGRAM_ROLE_PERMISSIONS_KEY
from app.models.app_setting import AppSetting
from app.services.telegram_bot import TelegramBotAgent


def test_role_permissions_matrix_locks_and_blocks_disabled_customer_stopads(db):
    tg_cfg = TelegramBotConfig(admin_chat_id="1000", allowed_chat_ids="1000,2000", is_active=True)
    db.add(tg_cfg)
    cust = Customer(
        name="PERM_CUST_01",
        telegram_chat_id="555001",
        telegram_username="perm_cust_01",
        is_active=True,
    )
    db.add(cust)
    db.flush()

    acc = AdAccount(meta_ad_account_id="act_555001", name="TK PERM", timezone_name="Asia/Ho_Chi_Minh", status="ACTIVE")
    db.add(acc)
    db.flush()
    camp = Campaign(
        meta_campaign_id="cmp_perm_1",
        ad_account_id=acc.id,
        customer_id=cust.id,
        name="Camp PERM",
        meta_status="ACTIVE",
        recognition_status=RECOGNITION_CONFIRMED,
    )
    db.add(camp)
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)

        # 1. Kiểm tra khóa cứng bảo mật khi cố bật quyền nội bộ cho Khách / Nhân viên hoặc tắt quyền Admin
        res = client.put(
            "/api/v1/telegram/permissions-config",
            json={
                "permissions": {
                    "admin": {"cmd_start_menu": False, "admin_treasury_and_broadcast": False},
                    "staff": {"admin_treasury_and_broadcast": True, "staff_risk_alerts": True},
                    "customer_linked": {
                        "cmd_stopads": False,
                        "admin_treasury_and_broadcast": True,
                        "staff_risk_alerts": True,
                    },
                    "customer_guest": {"cmd_balance": True, "admin_new_camp_alerts": True},
                }
            },
        )
        assert res.status_code == 200
        perms = res.json()["permissions"]
        assert perms["admin"]["cmd_start_menu"] is True
        assert perms["admin"]["admin_treasury_and_broadcast"] is True
        assert perms["staff"]["admin_treasury_and_broadcast"] is False
        assert perms["customer_linked"]["admin_treasury_and_broadcast"] is False
        assert perms["customer_linked"]["staff_risk_alerts"] is False
        assert perms["customer_linked"]["cmd_stopads"] is False
        assert perms["customer_guest"]["cmd_balance"] is False

        # 2. Khi cmd_stopads bị tắt cho customer_linked -> bot từ chối lệnh /stopads
        tg = TelegramBotConnector(bot_token="x", admin_chat_id="1000", allowed_chat_ids=["1000"], use_mock=True)
        agent = TelegramBotAgent(telegram_connector=tg)
        out_blocked = agent._process_update(
            db,
            {
                "update_id": 90001,
                "message": {
                    "message_id": 1,
                    "chat": {"id": 555001, "type": "private"},
                    "from": {"id": 555001, "username": "perm_cust_01"},
                    "text": "/stopads",
                },
            },
        )
        assert out_blocked is not None
        assert out_blocked["status"] == "rejected"
        assert out_blocked["reason"] == "permission_denied"
        assert "tạm khóa" in tg.sent_messages[-1]["text"]

        # 3. Bật lại cmd_stopads -> bot cho phép xác nhận tắt quảng cáo
        client.put(
            "/api/v1/telegram/permissions-config",
            json={"permissions": {"customer_linked": {"cmd_stopads": True}}},
        )
        out_ok = agent._process_update(
            db,
            {
                "update_id": 90002,
                "message": {
                    "message_id": 2,
                    "chat": {"id": 555001, "type": "private"},
                    "from": {"id": 555001, "username": "perm_cust_01"},
                    "text": "/stopads",
                },
            },
        )
        assert out_ok is not None
        assert out_ok["status"] == "processed"
        assert "XÁC NHẬN TẮT KHẨN CẤP" in tg.sent_messages[-1]["text"]
        client.close()
    finally:
        app.dependency_overrides.clear()
        db.query(AppSetting).filter(AppSetting.key == TELEGRAM_ROLE_PERMISSIONS_KEY).delete()
        db.query(Campaign).filter(Campaign.id == camp.id).delete()
        db.query(AdAccount).filter(AdAccount.id == acc.id).delete()
        db.query(Customer).filter(Customer.id == cust.id).delete()
        db.query(TelegramBotConfig).filter(TelegramBotConfig.id == tg_cfg.id).delete()
        db.commit()


def test_command_menus_config_and_sync_pushes_only_enabled_commands(db, monkeypatch):
    tg_cfg = TelegramBotConfig(admin_chat_id="1000", allowed_chat_ids="1000,2000", is_active=True)
    db.add(tg_cfg)
    db.commit()

    deleted_scopes: list[dict] = []
    pushed_private: list[dict] = []
    pushed_group: list[dict] = []
    pushed_chats: dict[str, list[dict]] = {}

    monkeypatch.setattr(
        TelegramBotConnector,
        "delete_my_commands",
        lambda self, scope=None: deleted_scopes.append(scope or {}),
    )
    monkeypatch.setattr(
        TelegramBotConnector,
        "set_private_commands",
        lambda self, cmds: pushed_private.extend(cmds),
    )
    monkeypatch.setattr(
        TelegramBotConnector,
        "set_group_commands",
        lambda self, cmds: pushed_group.extend(cmds),
    )
    monkeypatch.setattr(
        TelegramBotConnector,
        "set_chat_commands",
        lambda self, cid, cmds: pushed_chats.__setitem__(str(cid), list(cmds)),
    )
    monkeypatch.setattr(
        TelegramBotConnector,
        "get_my_commands",
        lambda self, scope=None: (
            pushed_private if (scope or {}).get("type") == "all_private_chats" else []
        ),
    )

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        res = client.post(
            "/api/v1/telegram/commands/sync",
            json={
                "menus": {
                    "private_customer": [
                        {"command": "start", "description": "Bắt đầu", "enabled": True},
                        {"command": "myid", "description": "Lấy ID", "enabled": True},
                        {"command": "stopads", "description": "Tắt quảng cáo", "enabled": False},
                        {"command": "promo", "description": "Xem ưu đãi", "enabled": True},
                    ],
                    "group": [],
                    "staff": [
                        {"command": "menu", "description": "Menu NV", "enabled": True},
                    ],
                    "admin": [
                        {"command": "menu", "description": "Menu Admin", "enabled": True},
                        {"command": "start", "description": "Bắt đầu", "enabled": True},
                    ],
                }
            },
        )
        assert res.status_code == 200
        body = res.json()

        assert {"type": "all_group_chats"} in deleted_scopes
        assert {"type": "all_private_chats"} in deleted_scopes
        assert [c["command"] for c in pushed_private] == ["start", "myid", "promo"]
        assert pushed_group == []
        assert [c["command"] for c in pushed_chats["1000"]] == ["menu", "start"]
        assert [c["command"] for c in pushed_chats["2000"]] == ["menu"]
        assert [c["command"] for c in body["synced_commands"]["private_customer"]] == ["start", "myid", "promo"]
        client.close()
    finally:
        app.dependency_overrides.clear()
        db.query(AppSetting).filter(AppSetting.key == TELEGRAM_COMMAND_MENUS_KEY).delete()
        db.query(TelegramBotConfig).filter(TelegramBotConfig.id == tg_cfg.id).delete()
        db.commit()
