"""Kiểm thử tự động nhận diện và gán tab Google Sheet vào customer_id (3 lớp)."""

from datetime import datetime, timezone

from sqlalchemy import select

from app.models.customer import Customer
from app.models.sheet_reports import (
    SheetReportCustomerLink,
    SheetReportSnapshot,
    SheetReportSource,
    SheetReportTabDismissal,
)
from app.services.customer_sheets import auto_link_customer_tabs, normalize_tab_name


def _make_source(db, period: str, spreadsheet_id: str, tabs: list[dict]) -> SheetReportSource:
    src = SheetReportSource(
        period=period,
        spreadsheet_id=spreadsheet_id,
        name=f"Báo cáo {period}",
        mapping_version="v1",
        mapping_config={},
        active=True,
        sync_enabled=False,
    )
    db.add(src)
    db.flush()
    snap = SheetReportSnapshot(
        source_id=src.id,
        read_at=datetime.now(timezone.utc),
        mapping_version="v1",
        mapping_config={},
        quality="READY",
        report={"status": "READY", "customers": tabs},
    )
    db.add(snap)
    db.commit()
    return src


def test_normalize_tab_name_loai_dau_va_hau_to_thang():
    assert normalize_tab_name("Hunter_T11") == "HUNTER"
    assert normalize_tab_name("JOKER - 11/2026") == "JOKER"
    assert normalize_tab_name("Alex (11.2026)") == "ALEX"
    assert normalize_tab_name("Tổng Hợp") == "TONG HOP"
    assert normalize_tab_name("Đặng Minh") == "DANG MINH"


def test_auto_link_3_lop_khop_ten_ke_thua_he_thong_va_khong_ghi_de(db):
    c_hunter = Customer(name="Hunter", is_active=True)
    c_special = Customer(name="Công Ty ABC", is_active=True)
    c_manual = Customer(name="Khách Gán Tay", is_active=True)
    db.add_all([c_hunter, c_special, c_manual])
    db.flush()

    # Nguồn tháng trước (2026-10): tab "BIET_DANH_ABC" đã gán cho c_special
    prev_src = _make_source(
        db,
        "2026-10",
        "sheet_prev_10",
        [{"sheet_id": 10, "source_sheet": "BIET_DANH_ABC", "profile_status": "OK"}],
    )
    db.add(
        SheetReportCustomerLink(
            source_id=prev_src.id,
            sheet_id=10,
            source_title="BIET_DANH_ABC",
            customer_id=c_special.id,
            active=True,
        )
    )
    db.commit()

    # Nguồn tháng mới (2026-11):
    # - sheet_id 101: "Hunter_T11" -> khớp tên c_hunter (Ưu tiên 2)
    # - sheet_id 102: "BIET_DANH_ABC (11.2026)" -> kế thừa từ kỳ trước c_special (Ưu tiên 1)
    # - sheet_id 103: "TỔNG" -> tab hệ thống, tự bỏ qua (Ưu tiên 3)
    # - sheet_id 104: "TEMPLATE" -> tab hệ thống, tự bỏ qua (Ưu tiên 3)
    # - sheet_id 105: "Hunter" nhưng đã gán tay cho c_manual -> KHÔNG được ghi đè
    # - sheet_id 106: "KHACH_MOI_LA" -> chưa nhận diện được
    new_src = _make_source(
        db,
        "2026-11",
        "sheet_new_11",
        [
            {"sheet_id": 101, "source_sheet": "Hunter_T11", "profile_status": "OK"},
            {"sheet_id": 102, "source_sheet": "BIET_DANH_ABC (11.2026)", "profile_status": "OK"},
            {"sheet_id": 103, "source_sheet": "TỔNG", "profile_status": "OK"},
            {"sheet_id": 104, "source_sheet": "TEMPLATE", "profile_status": "OK"},
            {"sheet_id": 105, "source_sheet": "TAB_DA_GAN_TAY", "profile_status": "OK"},
            {"sheet_id": 106, "source_sheet": "KHACH_MOI_LA", "profile_status": "OK"},
        ],
    )
    db.add(
        SheetReportCustomerLink(
            source_id=new_src.id,
            sheet_id=105,
            source_title="TAB_DA_GAN_TAY",
            customer_id=c_manual.id,
            active=True,
        )
    )
    db.commit()

    stats = auto_link_customer_tabs(db, new_src)
    db.commit()

    assert stats["linked_from_previous"] == 1
    assert stats["linked_by_name"] == 1
    assert stats["total_auto_linked"] == 2
    assert stats["dismissed_count"] == 2
    assert stats["unmatched_count"] == 1
    assert stats["unmatched_tabs"] == [{"sheet_id": 106, "source_sheet": "KHACH_MOI_LA"}]

    links = {
        l.sheet_id: l.customer_id
        for l in db.scalars(
            select(SheetReportCustomerLink).where(
                SheetReportCustomerLink.source_id == new_src.id,
                SheetReportCustomerLink.active.is_(True),
            )
        ).all()
    }
    assert links[101] == c_hunter.id
    assert links[102] == c_special.id
    assert links[105] == c_manual.id  # không bị ghi đè

    dismissed = {
        d.sheet_id
        for d in db.scalars(
            select(SheetReportTabDismissal).where(
                SheetReportTabDismissal.source_id == new_src.id,
                SheetReportTabDismissal.active.is_(True),
            )
        ).all()
    }
    assert dismissed == {103, 104}
