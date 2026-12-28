"""Script thử ghi trên bản sao: chốt an toàn và bộ kiểm tra trước/sau. Chỉ dùng workbook giả."""
import copy
import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.models.app_setting import AppSetting
from scripts import sheet_sync_copy_test as script
from tests.fake_internal_sheet import FakeWorkbook
from tests.test_customer_sheet_sync_preview import A1, A2, A3, Book, merge, row, tab
from tests.test_customer_sheet_sync_writer import receipts, separator, usd_row

COPY, REAL = "COPYSHEETabcdefghijklmnopqrstuvwxyz", "REALSHEETabcdefghijklmnopqrstuvwxyz"
PUBLIC = {"SAGA": "PUBLICSAGAabcdefghijklmnopqrstuvwxyz", "BOWL": "PUBLICBOWLabcdefghijklmnopqrstuvwxyz"}


class Workbook(FakeWorkbook):
    corrupt = None

    def list_sheets(self):
        return [{**m, "grid_rows": self.rows[m["title"]], "grid_columns": 26} for m in super().list_sheets()]

    def snapshot(self, title, columns):
        def cell(r, c):
            got = self.grid[title].get((r, c))
            if not got:
                return {}
            value = self.value(title, r, c)
            return {"userEnteredValue": {"x": got["entered"]} if got["entered"] is not None else {}, "userEnteredFormat": copy.deepcopy(got["fmt"]),
                    "effectiveValue": {} if value is None else {"stringValue" if isinstance(value, str) else "numberValue": value}}
        return {"merges": self.read_tab(title, 1)["merges"],
                "data": [{"rowData": [{"values": [cell(r, c) for c in range(columns)]} for r in range(1, self.rows[title] + 1)]}]}


@pytest.fixture
def books(monkeypatch):
    internal = {
        "SAGA": tab([receipts(row(4, 9, A1, 100), 4), separator(5), receipts(row(6, 10, A1, 200), 6), separator(7)], extra_header=()),
        "BOWL": tab([receipts(row(4, 10, A1, 1), 4), receipts(usd_row(5, None, A2, Decimal("24.73"), 27000), 5), separator(6)], extra_header=()),
    }
    book = Workbook(internal, {"SAGA": [merge(5, 5, 8), merge(7, 7, 8)], "BOWL": [merge(4, 5), merge(6, 6, 8)]})
    store = {
        COPY: book,
        PUBLIC["SAGA"]: Book({"T12": tab([row(4, 11, A1, 300), row(5, None, A3, 400)])}, {"T12": [merge(4, 5)]}),
        PUBLIC["BOWL"]: Book({"T12": tab([row(4, 10, A1, 1), usd_row(5, None, A2, Decimal("27.11"), 27000), usd_row(6, 11, A2, Decimal("3.06"), 27000)])}, {"T12": [merge(4, 5)]}),
    }
    monkeypatch.setattr("app.connectors.sheets.GoogleSheetsConnector", lambda spreadsheet_id=None, **_: store[spreadsheet_id])
    monkeypatch.setattr(settings, "google_sheets_spreadsheet_id", "")
    monkeypatch.setattr(script.CopyClient, "read_tab", lambda self, title, rows: book.read_tab(title, rows))
    monkeypatch.setattr(script.CopyClient, "snapshot", lambda self, title, rows, columns: book.snapshot(title, min(columns, script.column_limit(title))))

    def send(self, requests):
        book.batch_update(requests)
        if book.corrupt:
            book.corrupt()
    monkeypatch.setattr(script.writer.InternalSheetClient, "batch_update", send)
    return store


def arguments(*extra, copy_id=COPY, deny=REAL):
    return ["--copy-sheet-id", copy_id, "--deny-sheet-id", deny, "--from", "2026-12-10", "--to", "2026-12-11",
            *(x for name, key in PUBLIC.items() for x in ("--tab", f"{name}=https://docs.google.com/spreadsheets/d/{key}/edit#gid=0")), *extra]


def test_dry_run_is_default_and_writes_nothing(books, capsys):
    grid = copy.deepcopy(books[COPY].grid)
    assert script.main(arguments("--include-unticked")) == 0
    out = capsys.readouterr().out
    assert "XEM TRƯỚC" in out and "sẽ thêm 3, sửa 1" in out and "insertRange" in out
    assert books[COPY].grid == grid and not books[COPY].batches


def test_apply_writes_copy_and_every_check_passes(books, capsys):
    before = settings.app_env, settings.internal_sheet_sync_writes_enabled
    assert script.main(arguments("--apply", "--include-unticked")) == 0
    out = capsys.readouterr().out
    assert "SAI" not in out and out.count("ĐẠT  ") == 15 and "4/4 dòng vừa ghi đã khớp" in out
    assert books[COPY].line("BOWL", 7, "AEFI")[1:] == [Decimal("3.06"), "=E7*I7", 27000] and books[COPY].line("BOWL", 5, "EF") == [Decimal("27.11"), "=E5*I5"]
    assert (settings.app_env, settings.internal_sheet_sync_writes_enabled) == before  # khóa của ứng dụng không bị mở
    assert script.main(arguments("--apply", "--include-unticked")) == 2  # chạy lại: không còn gì để ghi
    assert len(books[COPY].batches) == 2


def test_unticked_rows_need_the_flag(books, capsys):
    assert script.main(arguments("--apply")) == 0
    assert books[COPY].line("BOWL", 5, "E") == [Decimal("24.73")] and "sửa 0" in capsys.readouterr().out


@pytest.mark.parametrize(("tab_name", "cell", "value", "label"), [
    ("SAGA", (8, 6), 15, "G:H vẫn là công thức"), ("SAGA", (4, 7), 105, "G:H vẫn là công thức"),
    ("BOWL", (7, 5), 82620, "F = E×I"), ("BOWL", (5, 5), 731970, "F = E×I"),
    ("SAGA", (6, 9), 301, "Cột từ J"), ("SAGA", (12, 12), "lạ", "Cột từ J"),
    ("SAGA", (6, 5), 201, "không lệch"), ("SAGA", "merge", None, "Vùng gộp"), ("SAGA", "bg", None, "màu nền"),
])
def test_each_kind_of_damage_is_detected(books, capsys, tab_name, cell, value, label):
    book = books[COPY]

    def corrupt():
        if cell == "merge":
            book.merged[tab_name] = book.merged[tab_name][1:]
        elif cell == "bg":
            for r in range(8, 12):
                book.grid[tab_name].get((r, 0), {"fmt": {}})["fmt"].pop("backgroundColor", None)
        else:
            book.grid[tab_name].setdefault(cell, {"fmt": {}})["entered"] = value
    book.corrupt = corrupt
    assert script.main(arguments("--apply", "--include-unticked")) == 1
    out = capsys.readouterr().out
    assert any(line.startswith(" SAI") and label in line for line in out.splitlines()), out
    assert "chưa nên bật ghi thật" in out


@pytest.mark.parametrize("deny", [COPY, f"https://docs.google.com/spreadsheets/d/{COPY}/edit?gid=1"])
def test_same_id_as_real_sheet_stops_before_any_read(books, capsys, deny):
    assert script.main(arguments("--apply", deny=deny)) == 3
    assert "TRÙNG" in capsys.readouterr().err and books[COPY].calls["read_grid"] == 0 and not books[COPY].batches


def test_configured_real_sheet_and_public_link_to_internal_are_refused(books, monkeypatch):
    monkeypatch.setattr(settings, "google_sheets_spreadsheet_id", COPY)
    assert script.main(arguments("--apply")) == 3
    monkeypatch.setattr(settings, "google_sheets_spreadsheet_id", "")
    for bad in (REAL, COPY):
        assert script.main([*arguments("--apply"), "--tab", f"KHAC={bad}"]) == 3
    with pytest.raises(script.Refused):
        script.CopyClient(REAL, copy_id=COPY, denied={REAL}, apply=True)
    assert not books[COPY].batches


def test_restricted_tabs_are_read_to_column_l_only():
    assert [script.column_limit(t) for t in ("PEDRI", "lock", "Tommy ", "HUNTER", "SAGA")] == [12, 12, 12, 12, 16]


def test_command_line_never_uses_the_configured_database():
    """Chạy như thật: DB cấu hình trỏ nơi không tồn tại vẫn dừng đúng mã lỗi, không lộ credentials."""
    env = {**os.environ, "ADSOS_DATABASE_URL": "postgresql+psycopg://x:db-secret@127.0.0.1:1/real", "ADSOS_GOOGLE_SERVICE_ACCOUNT_JSON": '{"private_key":"key-secret"}',
           "ADSOS_GOOGLE_SHEETS_SPREADSHEET_ID": ""}
    root = Path(__file__).resolve().parents[1]
    done = subprocess.run([sys.executable, "-m", "scripts.sheet_sync_copy_test", *arguments(deny=COPY)], cwd=root, env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 3 and "TRÙNG" in done.stderr
    probe = "import runpy,sys;sys.argv=['x','--help']\ntry: runpy.run_module('scripts.sheet_sync_copy_test',run_name='__main__')\nexcept SystemExit: pass\nfrom app.core.config import settings;print('DB='+settings.database_url)"
    done = subprocess.run([sys.executable, "-c", probe], cwd=root, env=env, capture_output=True, text=True, timeout=60)
    assert "DB=sqlite://" in done.stdout and "secret" not in done.stdout + done.stderr


# --- --credentials-from-app-settings ---

KEY = {"type": "service_account", "client_email": "bot@example.test", "private_key": "-----BEGIN PRIVATE KEY-----\nSECRETBODY\n-----END PRIVATE KEY-----\n"}
FLAG = "--credentials-from-app-settings"


@pytest.fixture
def app_db(tmp_path, monkeypatch):
    """DB ứng dụng giả có khóa mã hóa; env chứa chuỗi hex hỏng như trên máy chủ."""
    master = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "exchange_master_key", master)
    monkeypatch.setenv(script.sheets.SERVICE_ACCOUNT_JSON_ENV, "deadbeef" * 5)
    monkeypatch.setenv(script.sheets.SERVICE_ACCOUNT_FILE_ENV, "/khong/ton/tai.json")
    path = tmp_path / "app.db"

    def store(value=json.dumps(KEY), key=master):
        engine = create_engine(f"sqlite:///{path}")
        AppSetting.__table__.create(engine, checkfirst=True)
        with engine.begin() as connection:
            connection.execute(AppSetting.__table__.delete())
            connection.execute(AppSetting.__table__.insert(), [
                {"key": script.GOOGLE_SERVICE_ACCOUNT_KEY, "encrypted_value": Fernet(key).encrypt(value.encode()).decode()},
                {"key": "FACEBOOK_APP_SECRET", "encrypted_value": "other-secret"}])
        engine.dispose()
        monkeypatch.setattr(script, "_APP_DATABASE_URL", f"sqlite:///{path}")
    store()
    return SimpleNamespace(store=store, path=path, master=master)


def test_credentials_come_from_app_settings_and_env_is_restored(books, app_db, monkeypatch, capsys, caplog):
    seen = []
    original = script.run
    monkeypatch.setattr(script, "run", lambda args, session: seen.append((dict(os.environ), str(session.get_bind().url))) or original(args, session))
    before, content = dict(os.environ), app_db.path.read_bytes()
    assert script.main(arguments(FLAG)) == 0
    env, url = seen[0]
    assert json.loads(env[script.sheets.SERVICE_ACCOUNT_JSON_ENV]) == KEY and script.sheets.SERVICE_ACCOUNT_FILE_ENV not in env
    assert "temp.db" in url and str(app_db.path) not in url  # dữ liệu thử vẫn nằm ở SQLite tạm
    assert dict(os.environ) == before and app_db.path.read_bytes() == content and not books[COPY].batches
    printed = capsys.readouterr()
    assert "XEM TRƯỚC" in printed.out
    assert not any(word in printed.out + printed.err + caplog.text for word in ("SECRETBODY", "bot@example", "PRIVATE KEY", app_db.master, str(app_db.path)))


def test_deny_guard_runs_before_the_app_database_is_opened(books, app_db, monkeypatch):
    monkeypatch.setattr(script, "_read_only_engine", lambda _: pytest.fail("đã mở DB trước chốt an toàn"))
    assert script.main(arguments(FLAG, "--apply", deny=COPY)) == 3
    assert script.main([*arguments(FLAG), "--tab", f"KHAC={REAL}"]) == 3


@pytest.mark.parametrize(("case", "text"), [("missing", "chưa lưu"), ("wrong_key", "Không giải mã được"), ("not_json", "Service Account JSON"),
                                            ("no_table", "app_settings (OperationalError)"), ("no_url", "bên trong container"), ("no_master", "ADSOS_EXCHANGE_MASTER_KEY")])
def test_credential_errors_are_clear_and_leak_nothing(books, app_db, monkeypatch, capsys, case, text):
    if case == "missing":
        monkeypatch.setattr(script, "GOOGLE_SERVICE_ACCOUNT_KEY", "KHAC")
    elif case == "wrong_key":
        app_db.store(key=Fernet.generate_key().decode())
    elif case == "not_json":
        app_db.store(value="SECRETBODY không phải json")
    elif case == "no_table":
        monkeypatch.setattr(script, "_APP_DATABASE_URL", f"sqlite:///{app_db.path}.khongco")
    elif case == "no_url":
        monkeypatch.setattr(script, "_APP_DATABASE_URL", "")
    else:
        monkeypatch.setattr(settings, "exchange_master_key", "")
    assert script.main(arguments(FLAG)) == 3
    printed = capsys.readouterr()
    assert text in printed.err and "SECRETBODY" not in printed.out + printed.err and "Traceback" not in printed.err and str(app_db.path) not in printed.err


def test_app_database_connection_is_read_only(app_db, monkeypatch):
    engine = script._read_only_engine(script._APP_DATABASE_URL)
    with pytest.raises(OperationalError, match="readonly"), engine.begin() as connection:
        connection.execute(AppSetting.__table__.delete())
    engine.dispose()
    calls = []
    monkeypatch.setattr(script, "create_engine", lambda url, **kwargs: calls.append((url.drivername, kwargs)))
    script._read_only_engine("postgresql://u:p@postgres:5432/adsos")
    assert calls == [("postgresql+psycopg", {"connect_args": {"options": "-c default_transaction_read_only=on", "connect_timeout": 10}})]
    with pytest.raises(script.Refused):
        script._read_only_engine("sqlite+libsql://x.turso.io/?authToken=abc")


def test_command_line_reads_key_from_configured_database_only_with_the_flag(app_db):
    """Chạy như trong container: `python -m`, DB thật ở env. Google không gọi được nên dừng sau bước lấy khóa."""
    env = {**os.environ, "ADSOS_DATABASE_URL": f"sqlite:///{app_db.path}", "ADSOS_EXCHANGE_MASTER_KEY": app_db.master, "ADSOS_GOOGLE_SHEETS_SPREADSHEET_ID": ""}
    root = Path(__file__).resolve().parents[1]
    outputs = []
    for extra in ([FLAG], []):
        done = subprocess.run([sys.executable, "-m", "scripts.sheet_sync_copy_test", *arguments(*extra)], cwd=root, env=env, capture_output=True, text=True, timeout=60)
        assert done.returncode == 3 and "SECRETBODY" not in done.stdout + done.stderr and app_db.master not in done.stdout + done.stderr
        outputs.append("Đã lấy Service Account" in done.stdout)
    assert outputs == [True, False]
