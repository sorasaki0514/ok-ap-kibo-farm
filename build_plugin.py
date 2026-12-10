"""打包 ok-ap 标准 .okscript 插件归档，不包含 ok-ap 本体与个人进度数据。"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
INCLUDE_FILES = (
    "manifest.json",
    "kibo_codex_scan_task.py",
    "abyss_kibo_farm_task.py",
    "kibo_lib/__init__.py",
    "kibo_lib/human.py",
    "kibo_lib/store.py",
    "kibo_lib/catalog.py",
    "kibo_lib/strip.py",
    "kibo_lib/codex_page.py",
    "kibo_lib/report_view.py",
    "kibo_report_tab.py",
    "data/catalog_pet.json",
    "README.md",
    "LICENSE",
)


def build() -> Path:
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    file_name = manifest["file_name"]
    version = manifest["version"]
    DIST.mkdir(parents=True, exist_ok=True)

    versioned = DIST / f"{file_name}-v{version}.okscript"
    latest = DIST / f"{file_name}.okscript"

    for out_path in (versioned, latest):
        with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for rel in INCLUDE_FILES:
                src = ROOT / rel
                if not src.is_file():
                    raise FileNotFoundError(f"Missing required plugin file: {src}")
                zf.write(src, rel)

    print(f"Built plugin archive: {versioned} ({versioned.stat().st_size} bytes)")
    return versioned


if __name__ == "__main__":
    build()
