"""Thử ghi đồng bộ Sheet khách → Sheet nội bộ (D-133) trên BẢN SAO Sheet nội bộ, bằng chính writer của ứng dụng.

Chạy từ thư mục apps/api (trong container là /code), hướng dẫn: docs/SHEET_SYNC_COPY_TEST.md.
Dùng SQLite tạm. DB của ứng dụng chỉ được mở (chỉ đọc, một dòng khóa Service Account) khi có --credentials-from-app-settings. Mặc định chỉ xem trước; `--apply` mới ghi, và chỉ ghi được vào ID bản sao.
"""
from __future__ import annotations

import os
import sys

_APP_DATABASE_URL = ""
if __name__ == "__main__":  # trước mọi import app: ứng dụng nạp trong tiến trình này không biết địa chỉ DB thật
    if "--credentials-from-app-settings" in sys.argv:
        _APP_DATABASE_URL = os.environ.get("ADSOS_DATABASE_URL", "")
    os.environ["ADSOS_DATABASE_URL"] = "sqlite://"

import argparse
import re
import tempfile
from contextlib import contextmanager, nullcontext
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Iterator

from cryptography.fernet import InvalidToken
from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.connectors import sheets
from app.connectors.sheets import SheetsAPIError, parse_spreadsheet_url
from app.core.config import settings
from app.core.db_url import normalize_database_url
from app.core.google_service_account import SERVICE_ACCOUNT_DECRYPT_ERROR
from app.models import Base, Customer
from app.models.app_setting import AppSetting
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSource
from app.services import customer_sheet_sync_writer as writer
from app.services.app_settings import GOOGLE_SERVICE_ACCOUNT_KEY, AppSettingsError, _decrypt, _service_account_json
from app.services.customer_sheet_bill_sync import _quote_tab
from app.services.customer_sheet_sync_plan import LAST_COL, _own_refs, is_rate_formula
from app.services.customer_sheet_sync_preview import preview_customer_sheet_sync

A_TO_L = ("pedri", "lock", "tommy", "hunter")  # giới hạn đọc đã chốt với chủ dự án
_FIELDS = "sheets(merges,data(rowData.values(userEnteredValue,userEnteredFormat,effectiveValue)))"
_REF = re.compile(r"(?<![!A-Za-z0-9_])(\$?)([A-Z]{1,2})(\$?)(\d+)(?![\dA-Za-z_(])")


class Refused(Exception):
    """Vi phạm chốt an toàn: dừng, không ghi."""


class CopyClient(writer.InternalSheetClient):
    """Client của writer, khóa cứng vào một bản sao. Không có --apply thì lệnh ghi chỉ được ghi nhớ, không gửi."""

    def __init__(self, spreadsheet_id: str, *, copy_id: str, denied: set[str], apply: bool) -> None:
        if spreadsheet_id != copy_id or spreadsheet_id in denied:
            raise Refused("Writer đang trỏ tới Sheet không phải bản sao.")
        super().__init__(spreadsheet_id)
        self._apply = apply
        self.requests: dict[int, list[dict[str, Any]]] = {}

    def batch_update(self, requests: list[dict[str, Any]]) -> None:
        first = next(iter(requests[0].values()))
        sheet_id = first["sheetId"] if "sheetId" in first else first["range"]["sheetId"]
        self.requests[sheet_id] = requests
        if self._apply:
            super().batch_update(requests)

    def snapshot(self, title: str, rows: int, columns: int) -> dict[str, Any]:
        last = chr(64 + min(columns, column_limit(title)))
        data = self._request("GET", self._url, params={"ranges": f"{_quote_tab(title)}!A1:{last}{max(rows, 1)}", "fields": _FIELDS})
        return data["sheets"][0]


def column_limit(title: str) -> int:
    return 12 if title.strip().casefold() in A_TO_L else 16


# --- Kiểm tra trước/sau ------------------------------------------------------------------------------------------------

def _cells(sheet: dict[str, Any]) -> dict[tuple[int, int], dict[str, Any]]:
    """{(dòng 1-based, cột 0-based): {entered, format, value, error}}, bỏ ô hoàn toàn trống."""
    out = {}
    for r, row in enumerate((sheet.get("data") or [{}])[0].get("rowData") or [], 1):
        for c, cell in enumerate(row.get("values") or []):
            if cell:
                effective = cell.get("effectiveValue") or {}
                out[(r, c)] = {"entered": next(iter((cell.get("userEnteredValue") or {}).values()), None),
                               "format": {k: v for k, v in (cell.get("userEnteredFormat") or {}).items() if k != "borders" or c >= LAST_COL},
                               "value": effective.get("numberValue"), "error": "errorValue" in effective}
    return out


def _merges(sheet: dict[str, Any]) -> set[tuple[int, int, int, int]]:
    return {(m.get("startRowIndex", 0), m.get("endRowIndex", 0), m.get("startColumnIndex", 0), m.get("endColumnIndex", 0)) for m in sheet.get("merges") or []}


def _text(value: Any) -> str:
    return "" if value in (None, "") else writer._plain(value)


def _address(position: tuple[int, int]) -> str:
    return f"{chr(65 + position[1])}{position[0]}"


def verify(before: dict[str, Any], after: dict[str, Any], requests: list[dict[str, Any]]) -> list[tuple[str, list[str]]]:
    """[(tên kiểm tra, danh sách sai lệch)]. Tính độc lập ảnh "đáng lẽ phải có" từ ảnh trước và lệnh đã gửi."""
    old, new = _cells(before), _cells(after)
    merges, fresh, separators, inserts = _merges(before), [], [], []
    updated: dict[tuple[int, int], str] = {}
    for request in requests:
        (kind, body), = request.items()
        grid = body.get("range") or {}
        r0, r1, c0, c1 = (grid.get(k, 0) for k in ("startRowIndex", "endRowIndex", "startColumnIndex", "endColumnIndex"))
        if kind == "insertRange":
            n = r1 - r0
            merges = {(a + n, b + n, c, d) if a >= r0 and d <= LAST_COL else (a, b, c, d) for a, b, c, d in merges}
            fresh = [r + n if r > r0 else r for r in fresh] + list(range(r0 + 1, r1 + 1))
            separators = [r + n if r > r0 else r for r in separators]
            inserts.append((r0 + 1, n))
        elif kind == "unmergeCells":
            merges = {m for m in merges if not (m[0] >= r0 and m[1] <= r1 and m[2] >= c0 and m[3] <= c1)}
        elif kind == "mergeCells":
            merges.add((r0, r1, c0, c1))
            if c1 - c0 == 8:
                separators.append(r1)
        elif kind == "updateCells" and not inserts:  # sửa dòng có sẵn: luôn đứng trước mọi lệnh chèn
            for i, value in enumerate(body["rows"][0]["values"]):
                updated[(r1, c0 + i)] = _text(next(iter((value.get("userEnteredValue") or {}).values()), None))

    def moved(row: int) -> int:
        return row + sum(n for at, n in inserts if row >= at)

    def shift(entered: Any) -> str:
        if not (isinstance(entered, str) and entered.startswith("=")):
            return _text(entered)
        return _REF.sub(lambda m: f"{m[1]}{m[2]}{m[3]}{moved(int(m[4]))}" if len(m[2]) == 1 and m[2] <= "I" else m[0], entered)

    side, body_diff, money = [], [], []
    expected: set[tuple[int, int]] = set()
    for (r, c), cell in old.items():
        target = (moved(r) if c < LAST_COL else r, c)
        expected.add(target)
        got = new.get(target, {})
        want = updated.get((r, c), shift(cell["entered"]))
        broken = _text(got.get("entered")) != want or (c > 0 and (got.get("format") or {}) != cell["format"])
        if broken:
            (side if c >= LAST_COL else money if c in (6, 7) else body_diff).append(f"{_address((r, c))} → {_address(target)}")
    for (r, c) in updated:
        target = (moved(r), c)
        expected.add(target)
        if _text(new.get(target, {}).get("entered")) != updated[(r, c)]:
            body_diff.append(f"{_address(target)} chưa đúng số vừa ghi")
    for position, cell in new.items():
        if position not in expected and _text(cell["entered"]) and not (position[1] < LAST_COL and position[0] in fresh):
            (side if position[1] >= LAST_COL else body_diff).append(f"{_address(position)} có dữ liệu lạ")

    rows = sorted(set(fresh) - set(separators))
    rate = []
    for n in rows:
        entered = {c: new.get((n, c), {}).get("entered") for c in range(LAST_COL)}
        if not _own_refs(entered[6], n, {"F"}) or not _own_refs(entered[7], n, {"F", "G"}):
            money.append(f"G{n}:H{n} không phải công thức cùng dòng")
        if entered[4] not in (None, ""):
            value = new.get((n, 5), {}).get("value")
            product = (Decimal(str(entered[4]).replace(",", ".")) * Decimal(str(entered[8] or 0))).quantize(Decimal(1), rounding=ROUND_HALF_UP)
            if not is_rate_formula(entered[5], n) or value is None or Decimal(str(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP) != product:
                rate.append(f"F{n}")
    for (r, c), cell in old.items():
        if c == 5 and r >= 4 and is_rate_formula(cell["entered"], r) and not is_rate_formula(new.get((moved(r), 5), {}).get("entered"), moved(r)):
            rate.append(f"F{moved(r)}")
    green = [f"dòng {n}" for n in separators
             if (lambda f: not f or (f.get("red", 0), f.get("green", 0), f.get("blue", 0)) == (1, 1, 1))((new.get((n, 0), {}).get("format") or {}).get("backgroundColor"))]
    errors = [_address(p) for p, cell in new.items() if cell["error"]
              and not old.get(next((q for q in old if (moved(q[0]) if q[1] < LAST_COL else q[0], q[1]) == p), (0, 0)), {}).get("error")]
    actual = _merges(after)
    return [
        ("G:H vẫn là công thức đúng dòng", money),
        ("Dòng USD giữ công thức F = E×I", rate),
        ("Cột từ J trở đi giống hệt trước khi ghi", side),
        ("Các dòng A:I đã có không lệch, chỉ đổi ô được duyệt", body_diff),
        ("Vùng gộp ô đúng, ngày cũ giữ nguyên", [f"{_address((m[0] + 1, m[2]))}:{_address((m[1], m[3] - 1))}" for m in sorted(actual ^ merges)]),
        ("Dòng phân cách mới có màu nền", green),
        ("Không phát sinh ô lỗi (#REF!, #VALUE!...)", errors),
    ]


# --- Chạy --------------------------------------------------------------------------------------------------------------

@contextmanager
def _writer_unlocked() -> Iterator[None]:
    """Mở khóa writer CHỈ trong tiến trình này; không đổi biến môi trường hay máy chủ đang chạy."""
    saved = settings.app_env, settings.internal_sheet_sync_writes_enabled
    settings.app_env, settings.internal_sheet_sync_writes_enabled = "production", True
    try:
        yield
    finally:
        settings.app_env, settings.internal_sheet_sync_writes_enabled = saved


def _read_only_engine(raw_url: str) -> Engine:
    """Kết nối DB ứng dụng ở chế độ chỉ đọc do chính DB cưỡng chế, không chỉ dựa vào câu lệnh."""
    url = make_url(normalize_database_url(raw_url))
    if url.drivername.startswith("postgresql"):
        return create_engine(url, connect_args={"options": "-c default_transaction_read_only=on", "connect_timeout": 10})
    if url.drivername in ("sqlite", "sqlite+pysqlite") and url.database and url.database != ":memory:":
        return create_engine(f"sqlite:///file:{Path(url.database).resolve()}?mode=ro&uri=true")
    raise Refused("--credentials-from-app-settings chỉ hỗ trợ PostgreSQL hoặc tệp SQLite.")


@contextmanager
def _app_settings_credentials() -> Iterator[None]:
    """Đọc đúng một dòng khóa Service Account, giải mã và đặt vào env của riêng tiến trình này rồi trả lại như cũ.

    Mọi thông báo lỗi đều cố định: không kèm khóa, bản mã hóa hay địa chỉ DB."""
    if not _APP_DATABASE_URL:
        raise Refused("Không thấy ADSOS_DATABASE_URL nên không đọc được khóa trong Cài đặt → Tích hợp. Hãy chạy bên trong container api.")
    try:
        engine = _read_only_engine(_APP_DATABASE_URL)
        try:
            with engine.connect() as connection:
                stored = connection.execute(select(AppSetting.encrypted_value).where(AppSetting.key == GOOGLE_SERVICE_ACCOUNT_KEY)).scalar_one_or_none()
        finally:
            engine.dispose()
    except (SQLAlchemyError, RuntimeError) as exc:
        raise Refused(f"Không đọc được bảng app_settings ({type(exc).__name__}).") from None
    if stored is None:
        raise Refused("Cài đặt → Tích hợp chưa lưu Service Account JSON.")
    try:
        value = _service_account_json(_decrypt(stored))
    except (InvalidToken, UnicodeError):
        raise Refused(SERVICE_ACCOUNT_DECRYPT_ERROR) from None
    names = (sheets.SERVICE_ACCOUNT_JSON_ENV, sheets.SERVICE_ACCOUNT_FILE_ENV)
    saved = {name: os.environ.pop(name, None) for name in names}  # bỏ cả biến tệp vì nó được ưu tiên hơn JSON
    os.environ[sheets.SERVICE_ACCOUNT_JSON_ENV] = value
    try:
        print("Đã lấy Service Account từ Cài đặt → Tích hợp (chỉ đọc).")
        yield
    finally:
        for name, old in saved.items():
            os.environ.pop(name, None)
            if old is not None:
                os.environ[name] = old


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m scripts.sheet_sync_copy_test", description="Thử ghi D-133 trên BẢN SAO Sheet nội bộ.")
    parser.add_argument("--copy-sheet-id", required=True, help="ID hoặc link bản sao")
    parser.add_argument("--deny-sheet-id", required=True, action="append", help="ID hoặc link Sheet nội bộ THẬT; lặp lại được")
    parser.add_argument("--from", dest="start", required=True, type=date.fromisoformat, metavar="YYYY-MM-DD")
    parser.add_argument("--to", dest="end", required=True, type=date.fromisoformat, metavar="YYYY-MM-DD")
    parser.add_argument("--tab", required=True, action="append", metavar="TAB=LINK_SHEET_KHÁCH", help="tab trên bản sao và link Sheet khách tương ứng; lặp lại được")
    parser.add_argument("--include-unticked", action="store_true", help="chọn cả dòng không được tích sẵn: Lệch số tiền, khách theo dõi Chênh")
    parser.add_argument("--credentials-from-app-settings", action="store_true",
                        help="lấy Service Account đã lưu ở Cài đặt → Tích hợp (mở DB ứng dụng chỉ đọc, chỉ một dòng này)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="chỉ xem trước (mặc định)")
    mode.add_argument("--apply", action="store_true", help="ghi thật lên bản sao")
    return parser.parse_args(argv)


def _checked_ids(args: argparse.Namespace) -> tuple[str, set[str]]:
    copy_id = parse_spreadsheet_url(args.copy_sheet_id)
    denied = {parse_spreadsheet_url(value) for value in args.deny_sheet_id}
    if configured := settings.google_sheets_spreadsheet_id or os.environ.get(sheets.SPREADSHEET_ID_ENV, ""):
        denied.add(parse_spreadsheet_url(configured))
    if copy_id in denied:
        raise Refused("ID bản sao TRÙNG Sheet nội bộ thật. Dừng, chưa đọc hay ghi gì.")
    return copy_id, denied


def _tabs(args: argparse.Namespace, copy_id: str, denied: set[str]) -> dict[str, str]:
    tabs = {}
    for value in args.tab:
        title, _, link = value.partition("=")
        if not title.strip() or not link.strip():
            raise Refused(f"--tab phải có dạng TAB=LINK_SHEET_KHÁCH: {title!r}")
        if parse_spreadsheet_url(link) in {copy_id, *denied}:
            raise Refused(f"Link Sheet khách của tab {title.strip()} đang trỏ vào Sheet nội bộ.")
        if title.strip().casefold() in tabs:
            raise Refused(f"Tab {title.strip()} bị lặp.")
        tabs[title.strip().casefold()] = link.strip()
    return tabs


def run(args: argparse.Namespace, session: Session) -> int:
    copy_id, denied = _checked_ids(args)
    tabs = _tabs(args, copy_id, denied)
    connector = sheets.GoogleSheetsConnector(spreadsheet_id=copy_id, use_mock=False)
    metas = {str(m["title"]).strip().casefold(): m for m in connector.list_sheets()}
    if missing := [t for t in tabs if t not in metas]:
        raise Refused(f"Bản sao không có tab: {', '.join(missing)}")
    source = SheetReportSource(period=args.start.strftime("%Y-%m"), spreadsheet_id=copy_id, name="Bản sao thử ghi", mapping_version="copy-test", mapping_config={})
    session.add(source)
    session.flush()
    for key, link in tabs.items():
        customer = Customer(name=str(metas[key]["title"]).strip(), is_active=True, public_sheet_url=link)
        session.add(customer)
        session.flush()
        session.add(SheetReportCustomerLink(source_id=source.id, sheet_id=int(metas[key]["sheet_id"]), source_title=str(metas[key]["title"]), customer_id=customer.id))
    session.commit()

    print(f"Chế độ: {'GHI LÊN BẢN SAO' if args.apply else 'XEM TRƯỚC, không ghi'} · bản sao {copy_id} · {args.start} → {args.end}")
    items = preview_customer_sheet_sync(session, source, date_from=args.start, date_to=args.end)["items"]
    chosen = [i for i in items if i["status"] in ("ADD", "CONFLICT") and not i["blocked"] and (i["default_selected"] or args.include_unticked)]
    for item in items:
        mark = "[x]" if item in chosen else "[ ]"
        money = f"{item['customer_vnd'] or '-'} đ ({item['customer_usd'] or '-'} USD) / nội bộ {item['internal_vnd'] or '-'} đ ({item['internal_usd'] or '-'} USD)"
        note = "; ".join(filter(None, (item["blocked"], item["warning"], item["message"])))
        print(f" {mark} {item['name']:<10} {item['date'] or '-':<10} {item['ad_account_id'] or '-':<17} {item['status']:<13} {money}{' · ' + note if note else ''}")
    if not chosen:
        print("KẾT QUẢ: không có dòng nào để ghi nên chưa kiểm tra được gì. Thử khoảng ngày khác hoặc thêm --include-unticked.")
        return 2

    client = CopyClient(copy_id, copy_id=copy_id, denied=denied, apply=args.apply)
    metas_by_id = {int(metas[key]["sheet_id"]): metas[key] for key in tabs}

    def snapshots() -> dict[int, dict[str, Any]]:
        current = {int(m["sheet_id"]): m for m in connector.list_sheets()}  # số dòng của tab có thể đã tăng sau khi chèn
        return {i: client.snapshot(str(m["title"]), int(current[i].get("grid_rows") or 0), int(current[i].get("grid_columns") or 0)) for i, m in metas_by_id.items()}

    before = snapshots() if args.apply else {}
    selected = [{k: i[k] for k in ("customer_id", "date", "ad_account_id", *writer._SEEN)} for i in chosen]
    with _writer_unlocked():
        result = writer.execute_customer_sheet_sync(session, source, date_from=args.start, date_to=args.end, selected=selected, actor="copy-test",
                                                    client_factory=lambda _: client)
    summary = result["summary"]
    for row in result["results"]:
        if row["message"]:
            print(f" ! {row['name']} {row['date']} {row['ad_account_id']}: {row['result']} — {row['message']}")
    if not args.apply:
        for sheet_id, requests in client.requests.items():
            kinds = [next(iter(r)) for r in requests]
            print(f" {metas_by_id[sheet_id]['title']}: sẽ gửi {len(kinds)} lệnh ({', '.join(f'{k}×{kinds.count(k)}' for k in dict.fromkeys(kinds))})")
        print(f"KẾT QUẢ XEM TRƯỚC: sẽ thêm {summary['added']}, sửa {summary['updated']}, bỏ qua {summary['skipped']}. Chưa ghi gì. Thêm --apply để ghi lên bản sao.")
        return 1 if summary["failed"] or summary["unknown"] else 0

    after, failed = snapshots(), False
    for sheet_id, meta in metas_by_id.items():
        print(f"\n[{meta['title']}]")
        for label, problems in verify(before[sheet_id], after[sheet_id], client.requests.get(sheet_id, [])):
            failed |= bool(problems)
            print(f" {'SAI ' if problems else 'ĐẠT '} {label}{': ' + ', '.join(problems[:8]) if problems else ''}{f' (+{len(problems) - 8})' if len(problems) > 8 else ''}")
    written = {(r["customer_id"], r["date"], r["ad_account_id"]) for r in result["results"] if r["result"] in (writer.ADDED, writer.UPDATED)}
    rescan = {(i["customer_id"], i["date"], i["ad_account_id"]): i["status"]
              for i in preview_customer_sheet_sync(session, source, date_from=args.start, date_to=args.end)["items"]}
    unmatched = [key for key in written if rescan.get(key) != "MATCHED"]
    print(f"\n {'SAI ' if unmatched else 'ĐẠT '} Quét lại: {len(written) - len(unmatched)}/{len(written)} dòng vừa ghi đã khớp Sheet khách")
    failed |= bool(unmatched or summary["failed"] or summary["unknown"] or not written)
    print(f"KẾT QUẢ: {'CÓ LỖI, chưa nên bật ghi thật' if failed else 'ĐẠT'} · thêm {summary['added']}, sửa {summary['updated']}, bỏ qua {summary['skipped']}, "
          f"lỗi {summary['failed']}, chưa rõ {summary['unknown']}")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    try:
        _tabs(args, *_checked_ids(args))  # chặn trước khi tạo bất cứ kết nối nào
        with _app_settings_credentials() if args.credentials_from_app_settings else nullcontext(), tempfile.TemporaryDirectory(prefix="sheet-sync-copy-") as folder:
            engine = create_engine(f"sqlite:///{Path(folder) / 'temp.db'}")
            try:
                Base.metadata.create_all(engine)
                with Session(engine, expire_on_commit=False) as session:
                    return run(args, session)
            finally:
                engine.dispose()
    except (Refused, ValueError, SheetsAPIError, writer.InternalSheetError, AppSettingsError) as exc:
        print(f"DỪNG: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
