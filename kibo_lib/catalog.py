"""内置奇波图鉴查询：编号 → 名字/属性/种族/阶段/定位，以及 OCR 文本的候选匹配。

精简表由 tools/build_catalog.py 从 data/raw/pet.json 生成，随插件分发到 data/catalog_pet.json。
表缺失或损坏时降级为"不可用"，调用方应回退到原有 OCR 流程。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

from .store import element_key, normalize_kibo_name, normalize_kibo_no

CATALOG_FILE = "data/catalog_pet.json"
CATALOG_SCHEMA = "kibo-catalog/1"


@dataclass(frozen=True)
class PetInfo:
    no: str
    name: str
    elements: tuple[str, ...] = ()
    maps: tuple[str, ...] = ()
    race: str = ""
    role: str = ""
    stage: str = ""
    size: str = ""
    shiny: bool = False
    special: bool = False

    @property
    def elements_text(self) -> str:
        return "、".join(self.elements)

    @property
    def maps_text(self) -> str:
        return "、".join(self.maps)


def _score(text: str, name: str) -> float:
    """OCR 文本与图鉴名字的相似度：完全相等 1.0，包含关系按长度比例打折，其余走 SequenceMatcher。"""
    if not text or not name:
        return 0.0
    if text == name:
        return 1.0
    if name in text or text in name:
        shorter, longer = sorted((len(text), len(name)))
        return 0.72 + 0.28 * (shorter / max(1, longer))
    return SequenceMatcher(None, text, name).ratio()


class KiboCatalog:
    """精简图鉴索引；available=False 表示数据缺失，调用方应回退原逻辑。"""

    def __init__(self, items: list[PetInfo] | None = None, source: str = "", error: str = ""):
        self.items: list[PetInfo] = items or []
        self.source = source
        self.error = error
        self._by_no: dict[str, PetInfo] = {}
        self._by_name: dict[str, list[PetInfo]] = {}
        self._by_element: dict[str, list[PetInfo]] = {}
        for info in self.items:
            self._by_no[info.no] = info
            norm_name = normalize_kibo_name(info.name)
            if norm_name:
                self._by_name.setdefault(norm_name, []).append(info)
            for raw_element in info.elements:
                self._by_element.setdefault(element_key(raw_element), []).append(info)

    # ── 基本属性 ───────────────────────────────────────
    @property
    def available(self) -> bool:
        return bool(self.items)

    @property
    def count(self) -> int:
        return len(self.items)

    # ── 查询 ───────────────────────────────────────────
    def get(self, no: object) -> PetInfo | None:
        key = normalize_kibo_no(no)
        if not key and no is not None:
            # 允许直接传 "165A"、"156" 这类不带 NO 前缀的编号
            key = normalize_kibo_no(f"NO.{no}")
        if not key:
            key = str(no or "").strip()
        return self._by_no.get(key) if key else None

    def candidates(self, element: object | None = None) -> list[PetInfo]:
        """同属性候选（element 传空则返回全表）。"""
        if not element:
            return list(self.items)
        return list(self._by_element.get(element_key(element), []))

    def find_by_ocr(self, text: object, element: object | None = None, limit: int = 5) -> list[tuple[PetInfo, float]]:
        """把 OCR 文本匹配到图鉴条目，返回按相似度降序的 (PetInfo, score)。"""
        norm_text = normalize_kibo_name(text)
        if not norm_text:
            return []
        pool = self.candidates(element)
        scored: list[tuple[PetInfo, float]] = []
        for info in pool:
            score = _score(norm_text, normalize_kibo_name(info.name))
            if score >= 0.5:
                scored.append((info, score))
        scored.sort(key=lambda item: (-item[1], item[0].no))
        return scored[: max(1, limit)]

    # ── 加载 ───────────────────────────────────────────
    @classmethod
    def load(cls, path: Path | str | None = None) -> "KiboCatalog":
        target = Path(path) if path is not None else Path(__file__).resolve().parent.parent / CATALOG_FILE
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls(error=f"内置图鉴缺失: {target}")
        except Exception as exc:  # 损坏的 JSON 不应拖垮插件
            return cls(error=f"内置图鉴读取失败: {exc}")
        if not isinstance(payload, dict) or payload.get("schema") != CATALOG_SCHEMA:
            return cls(error=f"内置图鉴格式不匹配: {target}")

        items: list[PetInfo] = []
        for raw in payload.get("items") or []:
            if not isinstance(raw, dict):
                continue
            no = normalize_kibo_no(raw.get("no"))
            name = str(raw.get("name") or "").strip()
            if not no or not name:
                continue
            elements = tuple(str(e).strip() for e in (raw.get("elements") or []) if str(e).strip())
            maps = tuple(str(m).strip() for m in (raw.get("maps") or []) if str(m).strip())
            items.append(PetInfo(
                no=no,
                name=name,
                elements=elements,
                maps=maps,
                race=str(raw.get("race") or ""),
                role=str(raw.get("role") or ""),
                stage=str(raw.get("stage") or ""),
                size=str(raw.get("size") or ""),
                shiny=bool(raw.get("shiny")),
                special=bool(raw.get("special")),
            ))
        return cls(items=items, source=str(payload.get("source") or ""))
