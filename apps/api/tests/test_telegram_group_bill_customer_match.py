"""D-101: nhóm có 3-4 Trưởng phòng chuyển thay nhân viên; AI gợi ý khách từ ngữ cảnh, không bao giờ tự khóa khách."""
import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models.customer import Customer
from app.models.staff import StaffCustomerAssignment, StaffMember
from app.models.team import Team
from app.models.telegram import TelegramMessage, TopupSubmission
from app.services import telegram_bill_ai as bill_ai
from test_telegram_group_bill_ai import BILL, JPEG, NOW, UNLINKED, ctx, ingest, scan  # noqa: F401  (fixture dùng chung)

TEAM_GID = "-100820001"
LEADERS = {601: "tp_an", 602: "tp_binh", 603: "tp_chi"}


class ContextVision:
    """AI giả lập chỉ dùng đúng ngữ cảnh được truyền vào (kiểm chứng đường dữ liệu, không phải chất lượng model thật)."""

    def __init__(self, **bill):
        self.bill, self.contexts = {**BILL, **bill}, []

    def analyze(self, *, image, mime, text, context=None):
        self.contexts.append(context)
        if image is None:  # tin chữ của nhân viên xin nạp không phải bill
            return {"is_bill": False}
        sources = [("Nội dung CK có tên", self.bill.get("transfer_content") or ""), ("Caption có tên", text),
                   (f"Reply tin nhắn của {(context.get('reply') or {}).get('sender')} nhắc khách", (context.get("reply") or {}).get("text") or ""),
                   ("Tin gần đó nhắc khách", " ".join(m["text"] for m in context.get("nearby") or []))]
        for label, source in sources:
            for customer in context["customers"]:
                if customer["name"].lower() in source.lower():
                    return {**self.bill, "suggested_customer_id": customer["id"], "suggested_confidence": "high",
                            "match_reason": f"{label} {customer['name']}"}
        return dict(self.bill)


@pytest.fixture
def team(ctx):  # noqa: F811
    db = ctx.db
    t = Team(name="Team Alpha", group_chat_id=TEAM_GID, partner_leader_ids_json=json.dumps(["601", "@tp_binh", "603"]))
    db.add(t)
    db.flush()
    names = {"messi": "MESSI", "vkl": "VKL", "ron": "RONALDO"}
    custs = {key: Customer(name=name, team_id=t.id) for key, name in names.items()}
    outsider = Customer(name="NGOAITEAM")  # khách của team khác/không team
    db.add_all([*custs.values(), outsider])
    db.flush()
    hung = StaffMember(name="Hùng", telegram_chat_id="777", status="ACTIVE")
    db.add(hung)
    db.flush()
    db.add(StaffCustomerAssignment(staff_id=hung.id, customer_id=custs["messi"].id, is_active=True))
    db.commit()
    ctx.team, ctx.c, ctx.outsider = t, custs, outsider
    return ctx


def chat_update(mid, text=None, *, gid=TEAM_GID, sender=777, name="Hùng", offset=0, reply=None, photo=False, caption=None):
    msg = {"message_id": mid, "date": int((NOW + timedelta(seconds=offset)).timestamp()),
           "chat": {"id": int(gid), "type": "supergroup", "title": "Nhóm Alpha"},
           "from": {"id": sender, "first_name": name, "username": LEADERS.get(sender, f"u{sender}")}}
    if photo:
        msg["photo"] = [{"file_id": f"photo-{mid}"}]
        if caption:
            msg["caption"] = caption
    else:
        msg["text"] = text
    if reply:
        msg["reply_to_message"] = reply
    return {"update_id": 5000 + mid, "message": msg}


def submit_bill(ctx, mid, *, sender=601, name="Trưởng phòng An", caption=None, reply=None, offset=0):
    ctx.connector.mock_files[f"photo-{mid}"] = JPEG
    ingest(ctx, chat_update(mid, sender=sender, name=name, photo=True, caption=caption, reply=reply, offset=offset))


def sub_for(ctx, mid):
    ctx.db.expire_all()
    return ctx.db.scalar(select(TopupSubmission).where(TopupSubmission.telegram_message_id == mid))


def test_reply_to_staff_message_is_stored_and_suggests_that_customer(team):
    ctx = team
    ingest(ctx, chat_update(10, "nạp 5tr cho khách MESSI giúp em nhé", sender=777, name="Hùng"))
    reply = {"message_id": 10, "text": "nạp 5tr cho khách MESSI giúp em nhé", "from": {"id": 777, "first_name": "Hùng", "username": "hung"}}
    submit_bill(ctx, 11, reply=reply, offset=20)
    row = ctx.db.scalar(select(TelegramMessage).where(TelegramMessage.telegram_message_id == 11))
    assert (row.reply_to_message_id, row.reply_to_sender_telegram_id, row.reply_to_sender_name) == (10, "777", "Hùng")
    assert "MESSI" in row.reply_to_text
    vision = ContextVision(transfer_content="NAP")
    assert scan(ctx, vision, limit=5)["done"] == 1
    sub = sub_for(ctx, 11)
    assert sub.suggested_customer_id == ctx.c["messi"].id and sub.suggested_confidence == "high"
    assert "Reply tin nhắn của Hùng" in sub.match_reason and "MESSI" in sub.match_reason
    assert sub.status == "PENDING" and sub.customer_id is None  # chỉ gợi ý, không tự khóa khách
    context = vision.contexts[-1]
    assert context["reply"] == {"sender": "Hùng", "text": "nạp 5tr cho khách MESSI giúp em nhé"}
    assert sub.sender_display_name == "Trưởng phòng An" and sub.sender_user_id == "601"


@pytest.mark.parametrize("caption,transfer,expected", [("bill khách VKL", "NAP", "vkl"), (None, "NAP VKL 0612", "vkl"), ("RONALDO nạp", "NAP", "ron")])
def test_caption_or_transfer_content_names_the_customer(team, caption, transfer, expected):
    ctx = team
    submit_bill(ctx, 20, sender=602, name="Trưởng phòng Bình", caption=caption)
    scan(ctx, ContextVision(transfer_content=transfer))
    sub = sub_for(ctx, 20)
    assert sub.suggested_customer_id == ctx.c[expected].id and sub.match_reason
    # Caption trùng tên khách duy nhất đã được ghi nhận xác định từ D-098; AI không được đổi sang khách khác.
    assert sub.customer_id in (None, ctx.c[expected].id) and sub.status == "PENDING"


def test_plain_bill_in_shared_group_stays_unassigned_for_admin(team):
    ctx = team
    submit_bill(ctx, 30, sender=603, name="Trưởng phòng Chi")
    scan(ctx, ContextVision(transfer_content="chuyen khoan"))
    sub = sub_for(ctx, 30)
    assert sub.status == "PENDING" and sub.customer_id is None
    assert sub.suggested_customer_id is None and sub.suggested_confidence is None and sub.match_reason is None


def test_same_leader_is_not_pinned_to_one_customer_and_sender_is_marked(team):
    ctx = team
    submit_bill(ctx, 40, caption="VKL")
    submit_bill(ctx, 41, caption="MESSI", offset=600)
    submit_bill(ctx, 42, sender=602, name="Trưởng phòng Bình", caption="RONALDO", offset=1200)
    scan(ctx, ContextVision(), limit=10)
    assert [sub_for(ctx, m).suggested_customer_id for m in (40, 41, 42)] == [ctx.c["vkl"].id, ctx.c["messi"].id, ctx.c["ron"].id]
    rows = bill_ai.list_context(ctx.db, [sub_for(ctx, m) for m in (40, 42)])
    first, third = rows[sub_for(ctx, 40).id], rows[sub_for(ctx, 42).id]
    assert first["sender_is_leader"] is True and first["sender_bill_count"] == 2 and third["sender_bill_count"] == 1
    assert sorted(first["scope_customer_ids"]) == sorted(c.id for c in ctx.c.values())  # khách ngoài team không lẫn vào


def test_context_has_at_most_five_nearby_messages_within_two_minutes_and_scoped_customers(team):
    ctx = team
    for i in range(8):
        ingest(ctx, chat_update(50 + i, f"tin gần {i}", sender=777, offset=-10 * (i + 1)))
    ingest(ctx, chat_update(70, "tin quá xa", sender=777, offset=-300))
    ingest(ctx, chat_update(71, "tin sau bill", sender=777, offset=100))
    submit_bill(ctx, 72)
    vision = ContextVision()
    scan(ctx, vision, limit=20, message_ids=None)
    context = vision.contexts[-1]
    texts = [m["text"] for m in context["nearby"]]
    assert len(texts) == 5 and "tin quá xa" not in texts and all("tin gần" in t or t == "tin sau bill" for t in texts)
    assert {c["name"] for c in context["customers"]} == {"MESSI", "VKL", "RONALDO"}  # NGOAITEAM bị loại
    assert next(c for c in context["customers"] if c["name"] == "MESSI")["staff"] == "Hùng"
    assert "DANH SÁCH KHÁCH" in bill_ai.render_context(context) and "#%d | MESSI | Hùng" % ctx.c["messi"].id in bill_ai.render_context(context)


def test_group_without_team_offers_all_active_customers(ctx):  # noqa: F811
    ctx.connector.mock_files["photo-1"] = JPEG
    ingest(ctx, chat_update(1, gid=UNLINKED, photo=True))
    vision = ContextVision()
    scan(ctx, vision)
    assert {c["name"] for c in vision.contexts[0]["customers"]} >= {"Allowed", "Other"}


@pytest.mark.parametrize("answer", [
    {"suggested_customer_id": 987654, "suggested_confidence": "high", "match_reason": "bịa"},  # ID ngoài danh sách
    {"suggested_customer_id": "abc", "suggested_confidence": "high"},
    {"suggested_customer_id": True, "suggested_confidence": "high"},
])
def test_invented_or_malformed_customer_ids_are_dropped(team, answer):
    ctx = team
    submit_bill(ctx, 60)
    scan(ctx, ContextVision(**answer))
    sub = sub_for(ctx, 60)
    assert sub.suggested_customer_id is None and sub.suggested_confidence is None and sub.customer_id is None


def test_confident_guess_without_any_textual_evidence_is_downgraded_to_low(team):
    ctx = team
    submit_bill(ctx, 61)
    scan(ctx, ContextVision(suggested_customer_id=ctx.c["vkl"].id, suggested_confidence="high", match_reason="đoán theo người gửi"))
    sub = sub_for(ctx, 61)
    assert sub.suggested_customer_id == ctx.c["vkl"].id and sub.suggested_confidence == "low"
    assert "kiểm tra kỹ" in sub.match_reason and sub.customer_id is None


def test_admin_approval_audits_whether_suggestion_was_followed(team):
    from app.models.finance import AuditLog

    ctx = team
    submit_bill(ctx, 80, caption="VKL")
    scan(ctx, ContextVision())
    sub = sub_for(ctx, 80)
    r = ctx.client.post(f"/api/v1/telegram/topup-submissions/{sub.id}/review", headers=ctx.auth(ctx.admin),
                        json={"approve": True, "customer_id": ctx.c["messi"].id})  # Admin chọn khách khác gợi ý
    assert r.status_code == 200, r.text
    detail = ctx.db.scalars(select(AuditLog).where(AuditLog.action == "TOPUP_BILL_APPROVED")).one().detail
    assert detail["suggested_customer_id"] == ctx.c["vkl"].id and detail["followed_suggestion"] is False
    listing = ctx.client.get("/api/v1/telegram/topup-submissions?status=APPROVED", headers=ctx.auth(ctx.admin)).json()
    assert listing[0]["customer_id"] == ctx.c["messi"].id
