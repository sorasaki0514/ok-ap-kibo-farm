"""把原始图鉴数据（data/raw/pet.json）精简成随插件分发的 data/catalog_pet.json。

用法:
    python tools/build_catalog.py          # 重新生成精简表
    python tools/build_catalog.py --check  # 只校验已提交的精简表与原始数据是否一致
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW_PATH = ROOT / "data" / "raw" / "pet.json"
OUT_PATH = ROOT / "data" / "catalog_pet.json"
SCHEMA = "kibo-catalog/1"
SOURCE = "pet.json (azpr-content/2)"

_NO_RE = re.compile(r"(\d+)\s*([A-Za-z]?)")


def normalize_no(raw: object) -> str:
    """与 kibo_lib.store.normalize_kibo_no 保持一致：NO.156 / NO.11A。"""
    m = _NO_RE.search(str(raw or ""))
    if not m:
        return ""
    return f"NO.{int(m.group(1))}{m.group(2).upper()}"


def sort_key(no: str) -> tuple[int, str]:
    m = _NO_RE.search(no)
    if not m:
        return (999999, no)
    return (int(m.group(1)), m.group(2).upper())


def _first(values: object) -> str:
    if isinstance(values, list) and values:
        return str(values[0]).strip()
    if isinstance(values, str):
        return values.strip()
    return ""


def _flag(values: object, expected: str) -> bool:
    return isinstance(values, list) and expected in [str(v).strip() for v in values]


def build(raw_path: Path = RAW_PATH) -> dict:
    payload = json.loads(raw_path.read_text(encoding="utf-8"))
    raw_items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(raw_items, list) or not raw_items:
        raise SystemExit(f"原始图鉴缺少 items: {raw_path}")

    items: list[dict] = []
    seen: set[str] = set()
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        no = normalize_no(raw.get("iconographyNumber"))
        name = str(raw.get("title") or "").strip()
        if not no or not name:
            raise SystemExit(f"图鉴条目缺少编号或名称: {raw.get('id')!r}")
        if no in seen:
            raise SystemExit(f"图鉴编号重复（台账以编号为主键，必须唯一）: {no}")
        seen.add(no)
        facets = raw.get("facets") if isinstance(raw.get("facets"), dict) else {}
        items.append({
            "no": no,
            "name": name,
            "elements": [str(e).strip() for e in (facets.get("元素") or []) if str(e).strip()],
            "maps": [str(m).strip() for m in (facets.get("捕捉地图") or []) if str(m).strip()],
            "race": _first(facets.get("种族")),
            "role": _first(facets.get("战斗定位")),
            "stage": _first(facets.get("阶段")),
            "size": _first(facets.get("体型")),
            "shiny": _flag(facets.get("异色"), "有"),
            "special": _flag(facets.get("特殊"), "是"),
        })

    items.sort(key=lambda item: sort_key(item["no"]))
    return {"schema": SCHEMA, "source": SOURCE, "count": len(items), "items": items}


def dump(doc: dict) -> str:
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建/校验奇波图鉴精简表")
    parser.add_argument("--check", action="store_true", help="只校验已提交的精简表是否与原始数据一致")
    parser.add_argument("--raw", type=Path, default=RAW_PATH, help="原始图鉴 JSON 路径")
    parser.add_argument("--out", type=Path, default=OUT_PATH, help="精简表输出路径")
    args = parser.parse_args(argv)

    if not args.raw.is_file():
        raise SystemExit(f"找不到原始图鉴: {args.raw}")

    doc = build(args.raw)

    if args.check:
        if not args.out.is_file():
            print(f"[fail] 精简表不存在: {args.out}")
            return 1
        current = json.loads(args.out.read_text(encoding="utf-8"))
        if current.get("schema") != doc["schema"] or current.get("items") != doc["items"]:
            print(f"[fail] 精简表与原始数据不一致，请重跑本脚本（期望 {doc['count']} 条）")
            return 1
        print(f"[ok] 精简表与原始数据一致：{doc['count']} 条，编号唯一")
        return 0

    args.out.parent.mkdir(parents=True, exist_ok=True)
    text = dump(doc)
    args.out.write_text(text + "\n", encoding="utf-8")
    size = args.out.stat().st_size
    print(f"[ok] 已生成 {args.out}：{doc['count']} 条，{size} 字节")
    return 0


if __name__ == "__main__":
    sys.exit(main())
