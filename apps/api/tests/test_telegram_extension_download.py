"""Kiểm thử tải Extension .zip & tự động xuất Key cá nhân qua Bot Telegram + /api/v1/ext/version."""

from __future__ import annotations

import json
from pathlib import Path

from app.connectors.telegram import TelegramBotConnector
from app.models.customer import Customer
from app.models.extension_auth import ExtensionAccessKey
from app.models.staff import StaffMember
from app.services.telegram_bot import TelegramBotAgent


def test_telegram_ext_download_guest_customer_staff_and_version(db):
    cust = Customer(
        name="HUNTER_EXT_TG",
        telegram_chat_id="910001",
        telegram_username="hunter_tg",
        is_active=True,
    )
    staff = StaffMember(
        name="NV TEST EXT",
        telegram_chat_id="910002",
        telegram_username="nv_test_ext",
        status="ACTIVE",
    )
    db.add_all([cust, staff])
    db.commit()
    db.refresh(cust)
    db.refresh(staff)

    tg = TelegramBotConnector(
        use_mock=True,
        admin_chat_id="999000",
        allowed_chat_ids=["999000", "910002"],
    )
    agent = TelegramBotAgent(telegram_connector=tg)

    try:
        # 1. Khách mới chưa xác thực bấm /ext -> bị từ chối và gợi ý /myid
        res_guest = agent._process_update(
            db,
            {
                "update_id": 70001,
                "message": {
                    "chat": {"id": 910999, "type": "private"},
                    "from": {"id": 910999, "username": "guest_new"},
                    "text": "/ext",
                },
            },
        )
        assert res_guest is not None
        assert res_guest["status"] == "rejected"
        assert "/myid" in str(tg.sent_messages[-1].get("reply_markup") or "")

        # 2. Khách hàng liên kết (HUNTER) bấm /ext lần 1 -> tự tạo Key "Key - HUNTER" + gửi .zip
        tg.sent_messages.clear()
        res_cust1 = agent._process_update(
            db,
            {
                "update_id": 70002,
                "message": {
                    "chat": {"id": 910001, "type": "private"},
                    "from": {"id": 910001, "username": "hunter_tg"},
                    "text": "/ext",
                },
            },
        )
        assert res_cust1 is not None
        assert res_cust1["status"] == "processed"

        cust_keys = db.query(ExtensionAccessKey).filter(ExtensionAccessKey.customer_id == cust.id).all()
        assert len(cust_keys) == 1
        assert cust_keys[0].label == "Key - HUNTER_EXT_TG"
        assert cust_keys[0].key_value.startswith("adsos_ext_")

        # Phải có 1 tin nhắn chứa key + 1 document .zip
        assert any(cust_keys[0].key_value in (m.get("text") or "") for m in tg.sent_messages)
        assert any("adsos-ads-extension.zip" in str(m.get("document") or "") for m in tg.sent_messages)

        # 3. Khách hàng bấm nút callback /ext lần 2 -> dùng lại đúng Key cũ, không tạo trùng
        tg.sent_messages.clear()
        res_cust2 = agent._process_update(
            db,
            {
                "update_id": 70003,
                "callback_query": {
                    "id": "cb_ext_1",
                    "from": {"id": 910001, "username": "hunter_tg"},
                    "data": "/ext",
                    "message": {"chat": {"id": 910001, "type": "private"}},
                },
            },
        )
        assert res_cust2 is not None
        assert res_cust2["status"] == "processed"
        cust_keys_after = db.query(ExtensionAccessKey).filter(ExtensionAccessKey.customer_id == cust.id).all()
        assert len(cust_keys_after) == 1
        assert cust_keys_after[0].id == cust_keys[0].id

        # 4. Nhân viên bấm /ext -> tự tạo Key gắn staff_id + gửi .zip
        tg.sent_messages.clear()
        res_staff = agent._process_update(
            db,
            {
                "update_id": 70004,
                "message": {
                    "chat": {"id": 910002, "type": "private"},
                    "from": {"id": 910002, "username": "nv_test_ext"},
                    "text": "/ext",
                },
            },
        )
        assert res_staff is not None
        assert res_staff["status"] == "processed"
        staff_keys = db.query(ExtensionAccessKey).filter(ExtensionAccessKey.staff_id == staff.id).all()
        assert len(staff_keys) == 1
        assert staff_keys[0].label == "Key - NV TEST EXT"
        assert any("adsos-ads-extension.zip" in str(m.get("document") or "") for m in tg.sent_messages)

        # 5. Kiểm tra GET /api/v1/ext/version
        from fastapi.testclient import TestClient
        from app.db import get_db
        from app.main import app

        app.dependency_overrides[get_db] = lambda: db
        try:
            client = TestClient(app)
            v_res = client.get("/api/v1/ext/version")
            assert v_res.status_code == 200
            v_data = v_res.json()
            manifest = Path(__file__).resolve().parents[3] / "extensions" / "adsos-check-bridge" / "manifest.json"
            assert v_data["latest_bridge_version"] == json.loads(manifest.read_text(encoding="utf-8"))["version"]
            assert bool(v_data["web_build_id"])
            client.close()
        finally:
            app.dependency_overrides.clear()
    finally:
        db.query(ExtensionAccessKey).filter(
            (ExtensionAccessKey.customer_id == cust.id) | (ExtensionAccessKey.staff_id == staff.id)
        ).delete(synchronize_session=False)
        db.query(StaffMember).filter(StaffMember.id == staff.id).delete()
        db.query(Customer).filter(Customer.id == cust.id).delete()
        db.commit()
