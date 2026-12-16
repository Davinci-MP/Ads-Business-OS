"""Tìm file Extension cho cả máy dev (có thư mục `extensions/`) lẫn container (chỉ có `apps/api`)."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Optional

BUNDLED_ZIP = Path(__file__).resolve().parents[1] / "static" / "extension" / "adsos-ads-extension.zip"


def find_in_repo(*parts: str) -> Optional[Path]:
    """Dò ngược lên từ file này; không đánh chỉ số parents[n] vì container nông hơn repo."""
    for base in Path(__file__).resolve().parents:
        candidate = base.joinpath(*parts)
        if candidate.exists():
            return candidate
    return None


def extension_zip_path() -> Optional[Path]:
    built = find_in_repo("extensions", "dist", "adsos-ads-extension.zip")
    if built is not None:
        return built
    return BUNDLED_ZIP if BUNDLED_ZIP.is_file() else None


def extension_version() -> Optional[str]:
    try:
        manifest = find_in_repo("extensions", "adsos-check-bridge", "manifest.json")
        if manifest is not None:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        else:
            with zipfile.ZipFile(BUNDLED_ZIP) as bundle:
                data = json.loads(bundle.read("manifest.json"))
        return str(data.get("version") or "").strip() or None
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        return None


# ---- SMIT → VEX CRM Bridge (D-110): zip tạo tại chỗ từ thư mục mã nguồn ----
SMIT_BUNDLE_DIR = Path(__file__).resolve().parents[1] / "static" / "smit-crm-bridge"
_SMIT_SKIP_DIRS = {"tests", "node_modules", "__pycache__", ".git"}
_SMIT_SKIP_FILES = {".DS_Store", "build-bundle.mjs"}


def smit_bridge_dir() -> Optional[Path]:
    """Ưu tiên thư mục nguồn `extensions/smit-crm-bridge` (máy dev); container chỉ có bản chép trong app/static."""
    source = find_in_repo("extensions", "smit-crm-bridge")
    if source is not None and (source / "manifest.json").is_file():
        return source
    return SMIT_BUNDLE_DIR if (SMIT_BUNDLE_DIR / "manifest.json").is_file() else None


def smit_bridge_files(root: Path) -> list[Path]:
    out = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if not path.is_file() or any(part in _SMIT_SKIP_DIRS for part in rel.parts):
            continue
        if path.name in _SMIT_SKIP_FILES or path.name.endswith(".test.mjs") or path.suffix == ".pyc":
            continue
        out.append(path)
    return out


def build_smit_bridge_zip() -> tuple[bytes, str]:
    """(nội dung zip, tên file smit-crm-bridge-v{version}.zip). Thư mục gốc trong zip là `smit-crm-bridge/`."""
    import io

    root = smit_bridge_dir()
    if root is None:
        raise FileNotFoundError("smit-crm-bridge")
    version = str(json.loads((root / "manifest.json").read_text(encoding="utf-8")).get("version") or "").strip() or "0"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        for path in smit_bridge_files(root):
            bundle.write(path, f"smit-crm-bridge/{path.relative_to(root).as_posix()}")
    return buffer.getvalue(), f"smit-crm-bridge-v{version}.zip"
