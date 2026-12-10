"""图鉴页判据：把「现在停在哪个页面」的判断从任务类里抽成纯函数，便于离线单测。

窗口坐标来自 1922×1126 实机截图的灰度投影测量：
- 左上「星临图志」标题：x 0.0198–0.1951, y 0.0400–0.0995（浅灰蓝低对比度字，灰度约 150–200）
- 左下「显示奇波加成」胶囊：x 0.0499–0.2929, y 0.7993–0.8792
- 右上「属性加成总览」：x 0.8179–0.9282, y 0.0515–0.0950
- 详情页「情报/信息」顶部标签、右侧「生态」面板标题为原判据实测位置

任一窗口命中即算“在图鉴页”，命中三条中的哪一条会作为 marker 返回，便于诊断日志。
"""

from __future__ import annotations

import re

CODEX_WINDOWS = {
    "左上": (0.02, 0.03, 0.24, 0.11),
    "顶部": (0.35, 0.04, 0.65, 0.12),
    "左下": (0.05, 0.78, 0.30, 0.89),
    "右侧": (0.68, 0.35, 0.80, 0.42),
    "右上": (0.78, 0.04, 0.95, 0.11),
}

_SPACE_RE = re.compile(r"[\s\u3000·・:：\-—_/|]+")

_DETAIL_TOP = ("情報", "情报", "生息地", "信息", "栖息地", "详情")
_DETAIL_RIGHT = ("生态", "生態")
_OVERVIEW_TITLE = ("星临", "星臨", "图志", "圖鑑", "キボ")
_OVERVIEW_BOTTOM = ("加成", "奖励", "ボーナス")
_OVERVIEW_RIGHT = ("加成总览", "属性加成", "加成總覽")


def normalize(text: object) -> str:
    """去掉 OCR 常插的空格与分隔符，做包含匹配时不因“星临 图志”这类断词失败。"""
    return _SPACE_RE.sub("", str(text or ""))


def _hit(texts, keywords) -> str:
    for text in texts:
        norm = normalize(text)
        if not norm:
            continue
        for keyword in keywords:
            if normalize(keyword) in norm:
                return keyword
    return ""


def matches_detail(texts) -> tuple[bool, str]:
    """详情页：顶部有「情报/信息」标签，或右侧面板标题是「生态」。"""
    for key, keywords in (("顶部", _DETAIL_TOP), ("右侧", _DETAIL_RIGHT)):
        marker = _hit(texts.get(key, ()), keywords)
        if marker:
            return True, key + ":" + marker
    return False, ""


def matches_overview(texts) -> tuple[bool, str]:
    """总览页：左上图层标题、左下「加成」胶囊、右上「属性加成总览」三条任一命中。"""
    for key, keywords in (
        ("左上", _OVERVIEW_TITLE),
        ("左下", _OVERVIEW_BOTTOM),
        ("右上", _OVERVIEW_RIGHT),
    ):
        marker = _hit(texts.get(key, ()), keywords)
        if marker:
            return True, key + ":" + marker
    return False, ""
