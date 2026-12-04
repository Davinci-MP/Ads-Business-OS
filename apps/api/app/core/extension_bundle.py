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
