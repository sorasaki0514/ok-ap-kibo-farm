from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from pathlib import Path

# 规范化主属性键（统一采用简体中文作为内部键，OCR 匹配时自动同时兼容国服简中与日服汉字）
ALL_ELEMENTS: tuple[str, ...] = (
    "火属性",
    "风属性",
    "地属性",
    "木属性",
    "冰属性",
    "水属性",
    "雷属性",
    "光属性",
    "暗属性",
)

ELEMENT_OCR_VARIANTS: dict[str, tuple[str, ...]] = {
    "火属性": ("火属性",),
    "风属性": ("风属性", "風属性"),
    "地属性": ("地属性",),
    "木属性": ("木属性",),
    "冰属性": ("冰属性", "氷属性"),
    "水属性": ("水属性",),
    "雷属性": ("雷属性",),
    "光属性": ("光属性",),
    "暗属性": ("暗属性", "闇属性"),
    "无属性": ("无属性", "無属性"),
}

_ELEMENT_ALIASES = {
    "火": "火属性",
    "风": "风属性",
    "風": "风属性",
    "地": "地属性",
    "木": "木属性",
    "冰": "冰属性",
    "氷": "冰属性",
    "水": "水属性",
    "雷": "雷属性",
    "光": "光属性",
    "暗": "暗属性",
    "闇": "暗属性",
    "无": "无属性",
    "無": "无属性",
}

_PREFIX_RE = re.compile(r"^(?:異彩の|翼彩の|异彩の|星彩の|異彩|翼彩|异彩|星彩|闪光|色違いの)")
_DASH_RE = re.compile(r"[ー―−‐\-~〜]")
_SPACE_RE = re.compile(r"[\s·・•‧。,.、!！?？「」『』()（）\[\]【】_'\":：;；“”]+")
_NO_RE = re.compile(r"N[O0Q]\.?\s*0*(\d+)\s*([A-Za-z]?)", re.IGNORECASE)
_SMALL_KANA_TRANS = str.maketrans({
    "ァ": "ア", "ィ": "イ", "ゥ": "ウ", "ェ": "エ", "ォ": "オ",
    "ャ": "ヤ", "ュ": "ユ", "ョ": "ヨ", "ッ": "ツ", "ヮ": "ワ",
    "ぁ": "あ", "ぃ": "い", "ぅ": "う", "ぇ": "え", "ぉ": "お",
    "ゃ": "や", "ゅ": "ゆ", "ょ": "よ", "っ": "つ",
    "口": "ロ", "力": "カ", "工": "エ", "夕": "タ", "二": "ニ", "一": "ー",
})
# 常见日文新字体 / 繁体 → 简体统一表，抵消 PaddleOCR 简繁日混认（如 蒜絨/蒜绒、青華の幼狐/青华の幼狐）
_KANJI_VARIANT_TRANS = str.maketrans({
    "黒": "黑", "絨": "绒", "鳥": "鸟", "憤": "愤", "華": "华",
    "霊": "灵", "靈": "灵", "無": "无", "獄": "狱", "夢": "梦",
    "龍": "龙", "竜": "龙", "風": "风", "氷": "冰", "闇": "暗",
    "獸": "兽", "獣": "兽", "櫻": "樱", "桜": "樱", "劍": "剑",
    "剣": "剑", "鐵": "铁", "鉄": "铁", "圓": "圆", "円": "圆",
    "雙": "双", "鳳": "凤", "鳴": "鸣", "鶴": "鹤", "龜": "龟",
    "亀": "龟", "貓": "猫", "螢": "萤", "蛍": "萤", "電": "电",
    "雲": "云", "霧": "雾", "嵐": "岚", "焔": "焰", "凍": "冻",
    "蒼": "苍", "紅": "红", "銀": "银", "聖": "圣", "姫": "姬",
    "綺": "绮", "異": "异", "陽": "阳", "陰": "阴", "葉": "叶",
    "藍": "蓝", "緑": "绿", "綠": "绿", "黃": "黄", "萬": "万",
    "寶": "宝", "國": "国", "頭": "头", "飛": "飞", "馬": "马",
    "魚": "鱼", "貝": "贝", "蟲": "虫", "齒": "齿",
})


def get_state_file_path() -> Path:
    """持久化进度存放在 ok-ap 工作目录的 user_data/ 下，插件升级覆盖时不会丢失进度。"""
    cwd = Path.cwd()
    user_data_path = cwd / "user_data" / "kibo_farm_state.json"
    legacy_path = cwd / "ok_tasks" / "kibo_farm_state.json"
    if not user_data_path.is_file() and legacy_path.is_file():
        try:
            user_data_path.parent.mkdir(parents=True, exist_ok=True)
            user_data_path.write_text(legacy_path.read_text(encoding="utf-8"), encoding="utf-8")
        except Exception:
            return legacy_path
    return user_data_path


def normalize_element(raw: str) -> str:
    text = str(raw or "").strip()
    if text in ELEMENT_OCR_VARIANTS:
        return text
    for canonical, variants in ELEMENT_OCR_VARIANTS.items():
        if text in variants:
            return canonical
    key = text.replace("属性", "").strip()
    return _ELEMENT_ALIASES.get(key, text)


def element_matches_text(element: str, ocr_text: str) -> bool:
    """判断筛选弹窗中的 OCR 文本是否匹配目标属性（自动同时兼容国服简中与日服）。"""
    canonical = normalize_element(element)
    text = str(ocr_text or "").strip()
    if not text:
        return False
    variants = ELEMENT_OCR_VARIANTS.get(canonical, (canonical,))
    if any(v in text for v in variants):
        return True
    shorts = {v.replace("属性", "") for v in variants}
    return "属" in text and any(s and s in text for s in shorts)


def parse_element_list(raw: str, default: tuple[str, ...] = ALL_ELEMENTS) -> list[str]:
    text = str(raw or "").strip()
    if not text:
        return list(default)
    result: list[str] = []
    for token in re.split(r"[,，、;\s]+", text):
        token = normalize_element(token)
        if token and token not in result:
            result.append(token)
    return result or list(default)


_ELEMENT_CHAR_MAP = str.maketrans({"風": "风", "氷": "冰", "闇": "暗", "無": "无"})


def element_key(raw: object) -> str:
    """把 "火属性"/"火"/"風属性" 统一成内部键 "火"、"风"。"""
    text = str(raw or "").strip()
    if text.endswith("属性"):
        text = text[: -len("属性")]
    return text.translate(_ELEMENT_CHAR_MAP)


def normalize_kibo_no(raw: str) -> str:
    m = _NO_RE.search(str(raw or ""))
    if not m:
        return ""
    return f"NO.{int(m.group(1))}{m.group(2).upper()}"


def kibo_no_sort_key(no: str) -> tuple[int, str]:
    m = _NO_RE.search(str(no or ""))
    if not m:
        return (999999, str(no))
    return (int(m.group(1)), m.group(2).upper())


def normalize_kibo_name(raw: str) -> str:
    """规范化奇波中/日文名：去空白与异色前缀、统一简繁日汉字与长音、剥离日文浊点/半浊点与大小假名差异。"""
    text = unicodedata.normalize("NFKC", str(raw or "")).strip()
    text = _SPACE_RE.sub("", text)
    text = _PREFIX_RE.sub("", text)
    text = _DASH_RE.sub("ー", text)
    decomposed = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in decomposed if ch not in ("\u3099", "\u309a"))
    text = text.translate(_KANJI_VARIANT_TRANS)
    # 仅对含日文假名的字符串做片假名相似字归一，避免影响纯中文奇波名（如「一口」「大力」等）
    has_kana = any("\u3040" <= ch <= "\u30ff" for ch in text)
    return text.translate(_SMALL_KANA_TRANS) if has_kana else text


def match_name_in_box(candidate: str, target: str, allow_merged: bool = False) -> tuple[float, float]:
    """比较编队 OCR 名牌与目标奇波名，返回 (匹配分 [0..1], 目标在框内的水平相对中心 [0..1])。

    仅当 allow_merged=True（宽文本框粘连了两个相邻名牌）或候选极长时启用子串定位，
    防止短名幼体（如 クック / 菜鸡）误匹配到进化体长名。
    """
    a = normalize_kibo_name(candidate)
    b = normalize_kibo_name(target)
    if not a or not b:
        return 0.0, 0.5
    if a == b:
        return 1.0, 0.5

    has_kana = any("\u3040" <= ch <= "\u30ff" for ch in b)
    min_merged_len = 9 if has_kana else 6
    min_sub_len = 3 if has_kana else 2

    if (allow_merged or len(a) >= min_merged_len) and len(b) >= min_sub_len and b in a:
        idx = a.find(b)
        center_ratio = (idx + len(b) * 0.5) / len(a)
        score = 0.96 if len(b) / len(a) >= 0.35 else 0.90
        return score, max(0.12, min(0.88, center_ratio))

    if len(a) >= 3 and a in b and len(a) / len(b) >= 0.78:
        return 0.88, 0.5

    ratio = SequenceMatcher(None, a, b).ratio()
    if len(b) <= 2:
        return (1.0, 0.5) if a == b else (0.0, 0.5)
    if len(b) == 3:
        return (ratio, 0.5) if ratio >= 0.82 else (0.0, 0.5)
    return (ratio, 0.5) if ratio >= 0.78 else (0.0, 0.5)


def names_match(candidate: str, target: str) -> float:
    return match_name_in_box(candidate, target)[0]


def is_claimed_by_other_entry(
    candidate: str,
    target_entry: KiboEntry,
    target_score: float,
    all_entries: dict[str, KiboEntry],
    *,
    allow_merged: bool = False,
) -> tuple[bool, str, float]:
    """全图鉴最优归属校验：防止进化链短名串台（例如把 クックルク 误认成 クックル）。"""
    if allow_merged or target_score >= 0.99 or not all_entries:
        return False, "", 0.0
    target_norm = normalize_kibo_name(target_entry.name)
    best_other_label = ""
    best_other_score = 0.0
    for other in all_entries.values():
        if other.no == target_entry.no:
            continue
        if normalize_kibo_name(other.name) == target_norm:
            continue
        s, _ = match_name_in_box(candidate, other.name, allow_merged=False)
        if s > best_other_score:
            best_other_score = s
            best_other_label = f"{other.no} {other.name}"
    if best_other_score >= max(0.90, target_score + 0.05):
        return True, best_other_label, best_other_score
    return False, "", best_other_score


@dataclass
class KiboEntry:
    no: str
    name: str
    element: str
    skill_current: int = 0
    skill_target: int = 0
    skill_done: bool = False
    farmed: bool = False
    missing_in_box: bool = False
    raw_task_text: str = ""
    updated_at: str = ""
    unlocked: bool = True              # False = 图鉴里仍是黑色剪影（未捕捉）
    elements: str = ""                 # 内置图鉴里的完整元素串，如 "暗、火"
    catalog_known: bool = False        # 编号是否存在于内置图鉴
    star_reward_remaining: int = -1    # 星结奖励还可领取次数；-1 = 未知
    star_reward_text: str = ""         # 星结奖励条 OCR 原文，排障用

    @classmethod
    def from_dict(cls, data: dict) -> KiboEntry:
        return cls(
            no=str(data.get("no", "")),
            name=str(data.get("name", "")),
            element=normalize_element(str(data.get("element", ""))),
            skill_current=int(data.get("skill_current", 0) or 0),
            skill_target=int(data.get("skill_target", 0) or 0),
            skill_done=bool(data.get("skill_done", False)),
            farmed=bool(data.get("farmed", False)),
            missing_in_box=bool(data.get("missing_in_box", False)),
            raw_task_text=str(data.get("raw_task_text", "")),
            updated_at=str(data.get("updated_at", "")),
            unlocked=bool(data.get("unlocked", True)),
            elements=str(data.get("elements", "") or ""),
            catalog_known=bool(data.get("catalog_known", False)),
            star_reward_remaining=int(data.get("star_reward_remaining", -1) if data.get("star_reward_remaining") is not None else -1),
            star_reward_text=str(data.get("star_reward_text", "") or ""),
        )


class KiboFarmStore:
    """持久化图鉴扫描结果与深渊已刷进度，支持中/日服通用与断点续刷。"""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path is not None else get_state_file_path()
        self.entries: dict[str, KiboEntry] = {}
        self.load()

    def load(self) -> None:
        self.entries = {}
        if not self.path.is_file():
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        raw_entries = payload.get("entries", {}) if isinstance(payload, dict) else {}
        if isinstance(raw_entries, dict):
            for key, item in raw_entries.items():
                if isinstance(item, dict):
                    entry = KiboEntry.from_dict(item)
                    if not entry.no:
                        entry.no = str(key)
                    self.entries[entry.no] = entry

    def repair_numbers(self, catalog) -> list[tuple[str, str]]:
        """把编号 OCR 误读写进台账的条目按图鉴名称反查改回正确编号，返回 [(旧编号, 新编号)]。"""
        fixed: list[tuple[str, str]] = []
        if catalog is None or not getattr(catalog, "available", False):
            return fixed
        for old_no in list(self.entries):
            entry = self.entries[old_no]
            if catalog.get(old_no) is not None:
                continue
            hits = catalog.find_by_ocr(entry.name)
            if not hits or hits[0][1] < 0.9:
                continue
            info = hits[0][0]
            if info.no == old_no:
                continue
            existing = self.entries.get(info.no)
            if existing is not None:
                # 同一只奇波被误记成两个编号：保留编号正确的条目，把更晚的进度与缺的字段并过去
                if (entry.updated_at or "") > (existing.updated_at or ""):
                    existing.skill_current = entry.skill_current
                    existing.skill_target = entry.skill_target
                    existing.skill_done = entry.skill_done
                    existing.updated_at = entry.updated_at
                if existing.star_reward_remaining < 0 <= entry.star_reward_remaining:
                    existing.star_reward_remaining = entry.star_reward_remaining
                    existing.star_reward_text = entry.star_reward_text
                if not existing.elements and entry.elements:
                    existing.elements = entry.elements
                if not entry.unlocked:
                    existing.unlocked = False
                del self.entries[old_no]
                fixed.append((old_no, info.no))
                continue
            entry.no = info.no
            entry.catalog_known = True
            self.entries[info.no] = entry
            del self.entries[old_no]
            fixed.append((old_no, info.no))
        return fixed

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        ordered = {
            no: asdict(self.entries[no])
            for no in sorted(self.entries.keys(), key=kibo_no_sort_key)
        }
        payload = {
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "total_entries": len(ordered),
            "entries": ordered,
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def upsert_scan(
        self,
        *,
        no: str,
        name: str,
        element: str,
        skill_current: int,
        skill_target: int,
        skill_done: bool,
        raw_task_text: str = "",
        preserve_farmed: bool = True,
        unlocked: bool = True,
        elements: str = "",
        catalog_known: bool = False,
        star_reward_remaining: int = -1,
        star_reward_text: str = "",
    ) -> KiboEntry:
        norm_no = normalize_kibo_no(no) or no.strip()
        existing = self.entries.get(norm_no)

        # 剪影（未解锁）不能抹掉已经确认的已解锁记录：同一编号先扫到剪影、之后又解锁属正常流程
        if not unlocked and existing is not None and existing.unlocked:
            if elements and not existing.elements:
                existing.elements = elements
            if catalog_known:
                existing.catalog_known = True
            return existing

        if not unlocked:
            entry = KiboEntry(
                no=norm_no,
                name=(name or (existing.name if existing else "")).strip(),
                element=(normalize_element(element) if element else (existing.element if existing else "")),
                elements=elements or (existing.elements if existing else ""),
                catalog_known=catalog_known or bool(existing and existing.catalog_known),
                unlocked=False,
                updated_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            )
            self.entries[norm_no] = entry
            return entry
        # 图鉴实时进度为真值来源：明确读到未完成 (N/M, N < M) 时自动清除旧的 farmed 假阳性标记
        if skill_done:
            farmed = True
        elif not preserve_farmed:
            farmed = False
        else:
            farmed = bool(existing.farmed) if (existing and skill_target <= 0) else False
        entry = KiboEntry(
            no=norm_no,
            name=name.strip(),
            element=normalize_element(element),
            skill_current=skill_current,
            skill_target=skill_target,
            skill_done=skill_done,
            farmed=farmed,
            missing_in_box=False,
            raw_task_text=raw_task_text.strip(),
            updated_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            unlocked=True,
            elements=elements or (existing.elements if existing else ""),
            catalog_known=catalog_known or bool(existing and existing.catalog_known),
            star_reward_remaining=(
                star_reward_remaining if star_reward_remaining >= 0
                else (existing.star_reward_remaining if existing else -1)
            ),
            star_reward_text=(
                star_reward_text if star_reward_remaining >= 0
                else (existing.star_reward_text if existing else "")
            ),
        )
        self.entries[norm_no] = entry
        return entry

    def upsert_locked(
        self,
        no: str,
        element: str = "",
        name: str = "",
        elements: str = "",
        catalog_known: bool = False,
    ) -> KiboEntry:
        """记录图鉴里的未解锁剪影：不进待刷清单，也不会覆盖已解锁记录。"""
        return self.upsert_scan(
            no=no,
            name=name,
            element=element,
            skill_current=0,
            skill_target=0,
            skill_done=False,
            unlocked=False,
            elements=elements,
            catalog_known=catalog_known,
        )

    def summary(self, catalog=None, *, max_target: int = 25, elements: list[str] | None = None) -> dict:
        """台账概览：已解锁/剪影数量、待刷数量、星结奖励剩余次数、图鉴未命中的编号。"""
        unlocked = locked = star_total = star_known = 0
        unknown: list[str] = []
        catalog_ok = bool(catalog is not None and getattr(catalog, "available", False))
        for entry in self.entries.values():
            if entry.unlocked:
                unlocked += 1
                if entry.star_reward_remaining >= 0:
                    star_known += 1
                    star_total += max(0, entry.star_reward_remaining)
            else:
                locked += 1
            if catalog_ok and not entry.catalog_known:
                unknown.append(entry.no)
        pending = self.get_pending(max_target=max_target, elements=elements)
        return {
            "total": len(self.entries),
            "unlocked": unlocked,
            "locked": locked,
            "pending": len(pending),
            "star_reward_total": star_total,
            "star_reward_known": star_known,
            "catalog_unknown": sorted(unknown, key=kibo_no_sort_key),
        }

    def locked_report(self, catalog, elements: list[str] | None = None) -> dict:
        """对照内置图鉴列出"还没解锁"的奇波。

        返回 dict：
            available: 内置图鉴是否可用
            confirmed: 图鉴里存在、台账已扫到剪影（确定未捕捉）
            unknown:   图鉴里存在、台账完全没有记录（本次没扫到，可能只是没扫该属性/漏卡）
            pending:   图鉴里存在、已解锁但生态任务仍未完成
            total:     图鉴条目数（按元素过滤后）
            unlocked:  其中已解锁的数量
        """
        empty = {"available": False, "confirmed": [], "unknown": [], "pending": [], "total": 0, "unlocked": 0}
        if catalog is None or not getattr(catalog, "available", False):
            return empty

        allowed = {element_key(e) for e in elements} if elements else None

        def in_scope(info) -> bool:
            if allowed is None:
                return True
            return any(element_key(item) in allowed for item in info.elements)

        confirmed, unknown, pending = [], [], []
        unlocked_count = 0
        total = 0
        for info in catalog.items:
            if not in_scope(info):
                continue
            total += 1
            entry = self.entries.get(info.no)
            if entry is None:
                unknown.append(info)
                continue
            if not entry.unlocked:
                confirmed.append(info)
                continue
            unlocked_count += 1
            if not entry.skill_done and not entry.farmed:
                pending.append(info)
        return {
            "available": True,
            "confirmed": confirmed,
            "unknown": unknown,
            "pending": pending,
            "total": total,
            "unlocked": unlocked_count,
        }

    def mark_farmed(self, nos: list[str]) -> None:
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        for no in nos:
            if no in self.entries:
                self.entries[no].farmed = True
                self.entries[no].updated_at = now
        self.save()

    def mark_missing(self, no: str) -> None:
        if no in self.entries:
            self.entries[no].missing_in_box = True
            self.entries[no].updated_at = time.strftime("%Y-%m-%d %H:%M:%S")
            self.save()

    def reset_missing_flags(self) -> None:
        for entry in self.entries.values():
            entry.missing_in_box = False
        self.save()

    def get_pending(
        self,
        *,
        max_target: int = 25,
        elements: list[str] | None = None,
        include_missing: bool = False,
    ) -> list[KiboEntry]:
        norm_elems = [normalize_element(e) for e in elements] if elements else None
        elem_order = {e: i for i, e in enumerate(norm_elems or ALL_ELEMENTS)}
        allowed = set(norm_elems) if norm_elems else None
        pending: list[KiboEntry] = []
        for entry in self.entries.values():
            if not entry.name:
                continue
            if not entry.unlocked:
                continue
            if entry.skill_done or entry.farmed:
                continue
            if not include_missing and entry.missing_in_box:
                continue
            if entry.skill_target > 0 and entry.skill_target > max_target:
                continue
            if allowed is not None and normalize_element(entry.element) not in allowed:
                continue
            pending.append(entry)

        pending.sort(key=lambda e: (elem_order.get(normalize_element(e.element), 999), kibo_no_sort_key(e.no)))
        return pending
