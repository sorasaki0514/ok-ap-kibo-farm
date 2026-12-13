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


def get_missing_report_path(state_path: Path | str | None = None) -> Path:
    """未刷满且仓库缺失奇波清单的可读纯文本报告路径（默认 user_data/kibo_missing_report.txt）。"""
    base = Path(state_path) if state_path is not None else get_state_file_path()
    return base.parent / "kibo_missing_report.txt"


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


def name_similarity_ratio(candidate: str, target: str) -> float:
    """计算规范化后的原始字符相似度 [0..1]，用于捕捉未达精确匹配阈值的疑似 OCR 近似名。"""
    a = normalize_kibo_name(candidate)
    b = normalize_kibo_name(target)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if len(a) < 2 or len(b) < 2:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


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


def is_better_matched_by_other_entry(
    candidate: str,
    target_entry: KiboEntry,
    target_sim: float,
    all_entries: dict[str, KiboEntry],
) -> tuple[bool, str, float]:
    """判断近似 OCR 文本是否明显更像图鉴里的另一只奇波（防止已有奇波的片假名抖动误挂到缺失奇波上）。"""
    if not all_entries:
        return False, "", 0.0
    target_norm = normalize_kibo_name(target_entry.name)
    target_elem = normalize_element(target_entry.element)
    best_other_label = ""
    best_other_sim = 0.0
    best_same_elem = False
    for other in all_entries.values():
        if other.no == target_entry.no:
            continue
        if normalize_kibo_name(other.name) == target_norm:
            continue
        sim = name_similarity_ratio(candidate, other.name)
        same_elem = normalize_element(other.element) == target_elem
        if sim > best_other_sim or (sim == best_other_sim and same_elem and not best_same_elem):
            best_other_sim = sim
            best_other_label = f"{other.no} {other.name}"
            best_same_elem = same_elem
    if best_other_sim >= 0.92:
        return True, best_other_label, best_other_sim
    margin = 0.015 if best_same_elem else 0.04
    if best_other_sim >= target_sim + margin:
        return True, best_other_label, best_other_sim
    return False, "", best_other_sim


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
    ) -> KiboEntry:
        norm_no = normalize_kibo_no(no) or no.strip()
        existing = self.entries.get(norm_no)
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
        )
        self.entries[norm_no] = entry
        return entry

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

    def apply_box_audit(
        self,
        *,
        found_nos: set[str] | list[str],
        missing_nos: set[str] | list[str],
    ) -> None:
        """批量写入仓库盘点结果：命中的清除 missing_in_box，未命中的标记 missing_in_box。"""
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        changed = False
        for no in found_nos:
            entry = self.entries.get(no)
            if entry is not None:
                entry.missing_in_box = False
                entry.updated_at = now
                changed = True
        for no in missing_nos:
            entry = self.entries.get(no)
            if entry is not None:
                entry.missing_in_box = True
                entry.updated_at = now
                changed = True
        if changed:
            self.save()

    def get_unmaxed(
        self,
        *,
        elements: list[str] | None = None,
        include_missing: bool = True,
        max_target: int | None = None,
        ignore_farmed: bool = False,
    ) -> list[KiboEntry]:
        """获取所有未刷满的奇波（默认含 <=25 档与 50 档等高目标，支持按属性/上限过滤）。"""
        norm_elems = [normalize_element(e) for e in elements] if elements else None
        elem_order = {e: i for i, e in enumerate(norm_elems or ALL_ELEMENTS)}
        allowed = set(norm_elems) if norm_elems else None
        result: list[KiboEntry] = []
        for entry in self.entries.values():
            if not entry.name:
                continue
            if entry.skill_done:
                continue
            if not ignore_farmed and entry.farmed:
                continue
            if not include_missing and entry.missing_in_box:
                continue
            if max_target is not None and entry.skill_target > 0 and entry.skill_target > max_target:
                continue
            if allowed is not None and normalize_element(entry.element) not in allowed:
                continue
            result.append(entry)

        result.sort(key=lambda e: (elem_order.get(normalize_element(e.element), 999), kibo_no_sort_key(e.no)))
        return result

    def get_pending(
        self,
        *,
        max_target: int = 25,
        elements: list[str] | None = None,
        include_missing: bool = False,
    ) -> list[KiboEntry]:
        return self.get_unmaxed(
            elements=elements,
            include_missing=include_missing,
            max_target=max_target,
            ignore_farmed=False,
        )

    def get_missing_in_box(
        self,
        *,
        elements: list[str] | None = None,
        max_target: int | None = None,
        ignore_farmed: bool = False,
    ) -> list[KiboEntry]:
        """获取所有未刷满且标记为仓库缺失（missing_in_box=True）的奇波。"""
        unmaxed = self.get_unmaxed(
            elements=elements,
            include_missing=True,
            max_target=max_target,
            ignore_farmed=ignore_farmed,
        )
        return [e for e in unmaxed if e.missing_in_box]


def _group_entries_by_element(
    entries: list[KiboEntry],
    element_order: list[str] | None = None,
) -> list[tuple[str, list[KiboEntry]]]:
    order_list = [normalize_element(e) for e in element_order] if element_order else list(ALL_ELEMENTS)
    order_map = {e: i for i, e in enumerate(order_list)}
    buckets: dict[str, list[KiboEntry]] = {}
    for entry in entries:
        el = normalize_element(entry.element) or "未知属性"
        buckets.setdefault(el, []).append(entry)
    ordered_elems = sorted(buckets.keys(), key=lambda el: (order_map.get(el, 999), el))
    return [(el, buckets[el]) for el in ordered_elems]


def _format_progress_tag(entry: KiboEntry) -> str:
    if entry.skill_target > 0:
        return f"{entry.skill_current}/{entry.skill_target}"
    return "未识别目标"


def format_missing_report(
    store: KiboFarmStore,
    *,
    elements: list[str] | None = None,
    audited_elements: list[str] | None = None,
    near_misses: dict[str, tuple[str, float]] | None = None,
    source: str = "盘点仓库缺失奇波",
    priority_max_target: int = 25,
    ignore_farmed: bool = False,
) -> str:
    """生成易读的「未刷满且仓库缺失奇波」纯文本报告，自动区分 <=25 档（优先）与 50 档等高目标（可选）。"""
    near_map = near_misses or {}
    unmaxed_all = store.get_unmaxed(
        elements=elements,
        include_missing=True,
        max_target=None,
        ignore_farmed=ignore_farmed,
    )
    unmaxed_priority = [e for e in unmaxed_all if e.skill_target <= priority_max_target]
    unmaxed_high = [e for e in unmaxed_all if e.skill_target > priority_max_target]

    missing_all = [e for e in unmaxed_all if e.missing_in_box]
    missing_priority = [e for e in missing_all if e.skill_target <= priority_max_target]
    missing_high = [e for e in missing_all if e.skill_target > priority_max_target]

    lines: list[str] = [
        "=" * 60,
        "深渊奇波图鉴 · 未刷满且仓库缺失清单",
        "=" * 60,
        f"生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"数据来源：{source}",
        f"状态文件：{store.path}",
        "说明：仅统计图鉴已解锁、技能次数未满且仓库未找到的奇波（未解锁黑剪影可在图鉴内直接查看）。",
        "",
        "【汇总统计】",
        f"- 图鉴已记录总数：{len(store.entries)} 只",
        f"- 未刷满总数：{len(unmaxed_all)} 只（≤{priority_max_target} 档：{len(unmaxed_priority)} 只 / 50 档等高目标：{len(unmaxed_high)} 只）",
        f"- 仓库缺失总数：{len(missing_all)} 只（优先 ≤{priority_max_target} 档：{len(missing_priority)} 只 / 可选高档：{len(missing_high)} 只）",
    ]
    if audited_elements:
        lines.append(f"- 本次盘点属性：{', '.join(audited_elements)}")
    elif elements:
        lines.append(f"- 统计范围属性：{', '.join(normalize_element(e) for e in elements)}")

    def append_section(title: str, items: list[KiboEntry]) -> None:
        lines.extend(["", "-" * 60, title, "-" * 60])
        if not items:
            lines.append("（无）")
            return
        for el, group in _group_entries_by_element(items, element_order=elements):
            lines.append(f"[{el}]（{len(group)} 只）")
            for entry in group:
                prog = _format_progress_tag(entry)
                nm = near_map.get(entry.no)
                nm_note = f"  [疑似OCR近似: {nm[0]} ({nm[1]:.2f})]" if nm else ""
                lines.append(f"  - {entry.no} {entry.name}  (进度: {prog}){nm_note}")

    append_section(
        f"一、优先补抓（图鉴目标 ≤ {priority_max_target} 次，含未识别目标）—— 共 {len(missing_priority)} 只",
        missing_priority,
    )
    append_section(
        f"二、可选补抓（50 档 / 图鉴目标 > {priority_max_target} 次）—— 共 {len(missing_high)} 只",
        missing_high,
    )

    missing_near = [
        (entry, near_map[entry.no])
        for entry in missing_all
        if entry.no in near_map
    ]
    lines.extend([
        "",
        "-" * 60,
        f"三、疑似 OCR 近似未命中（建议仓库内人工复核）—— 共 {len(missing_near)} 只",
        "-" * 60,
    ])
    if not missing_near:
        lines.append("（无）")
    else:
        for entry, (ocr_text, score) in missing_near:
            el = normalize_element(entry.element) or "未知属性"
            lines.append(f"  - [{el}] {entry.no} {entry.name} ≈ 仓库识别「{ocr_text}」(相似度 {score:.2f})")

    lines.append("")
    return "\n".join(lines)


def export_missing_report(
    store: KiboFarmStore,
    *,
    path: Path | str | None = None,
    elements: list[str] | None = None,
    audited_elements: list[str] | None = None,
    near_misses: dict[str, tuple[str, float]] | None = None,
    source: str = "盘点仓库缺失奇波",
    priority_max_target: int = 25,
    ignore_farmed: bool = False,
) -> Path:
    """将缺失奇波报告原子写入 UTF-8 文本文件并返回路径。"""
    out_path = Path(path) if path is not None else get_missing_report_path(store.path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    content = format_missing_report(
        store,
        elements=elements,
        audited_elements=audited_elements,
        near_misses=near_misses,
        source=source,
        priority_max_target=priority_max_target,
        ignore_farmed=ignore_farmed,
    )
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(out_path)
    return out_path


def format_missing_log_lines(
    store: KiboFarmStore,
    *,
    elements: list[str] | None = None,
    near_misses: dict[str, tuple[str, float]] | None = None,
    priority_max_target: int = 25,
    ignore_farmed: bool = False,
) -> list[str]:
    """生成适合 ok-ap 日志窗口直接查看的紧凑缺失汇总行列表。"""
    near_map = near_misses or {}
    missing_all = store.get_missing_in_box(
        elements=elements,
        max_target=None,
        ignore_farmed=ignore_farmed,
    )
    missing_priority = [e for e in missing_all if e.skill_target <= priority_max_target]
    missing_high = [e for e in missing_all if e.skill_target > priority_max_target]

    lines: list[str] = [
        f"=== 未刷满且仓库缺失汇总：共 {len(missing_all)} 只（优先 ≤{priority_max_target} 档：{len(missing_priority)} 只 / 可选高档：{len(missing_high)} 只） ==="
    ]
    if not missing_all:
        lines.append("当前未发现仓库缺失的未刷满奇波。")
        return lines

    def append_compact(label: str, items: list[KiboEntry]) -> None:
        if not items:
            return
        lines.append(f"[{label}]（{len(items)} 只）：")
        for el, group in _group_entries_by_element(items, element_order=elements):
            joined = ", ".join(f"{e.no} {e.name}({_format_progress_tag(e)})" for e in group)
            lines.append(f"  {el}({len(group)}): {joined}")

    append_compact(f"优先 ≤{priority_max_target} 档", missing_priority)
    append_compact(f"可选 >{priority_max_target} 档", missing_high)

    missing_near = [
        f"{e.no} {e.name}≈{near_map[e.no][0]}({near_map[e.no][1]:.2f})"
        for e in missing_all
        if e.no in near_map
    ]
    if missing_near:
        lines.append(f"[疑似OCR近似需复核]: {', '.join(missing_near[:12])}")
    return lines
