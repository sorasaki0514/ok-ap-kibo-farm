"""图鉴页判据：窗口几何 + 关键词命中的离线断言（不需要 OCR 引擎）。"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kibo_lib.codex_page import (
    CODEX_WINDOWS,
    matches_detail,
    matches_overview,
    normalize,
)


class CodexPageWindowsTest(unittest.TestCase):
    def test_windows_cover_measured_ui(self):
        left = CODEX_WINDOWS["左上"]
        self.assertGreaterEqual(left[2], 0.20, "左上窗口右边界必须覆盖「星临图志」标题（实测到 0.1951）")
        self.assertLessEqual(left[0], 0.03, "左上窗口左边界要包含标题起点（实测 0.0198）")
        bottom = CODEX_WINDOWS["左下"]
        self.assertLessEqual(bottom[1], 0.80, "左下窗口上边界要覆盖「显示奇波加成」（实测 y 0.7993）")
        self.assertGreaterEqual(bottom[3], 0.88, "左下窗口下边界要覆盖按钮底部（实测 y 0.8792）")
        right = CODEX_WINDOWS["右上"]
        self.assertLessEqual(right[0], 0.82, "右上窗口要覆盖「属性加成总览」（实测 x 0.8179）")
        self.assertGreaterEqual(right[2], 0.93, "右上窗口右边界要覆盖文字末尾（实测 0.9282）")

    def test_normalize_strips_ocr_spaces(self):
        self.assertEqual(normalize("星临 图志"), "星临图志")
        self.assertEqual(normalize("属性 加成 总览"), "属性加成总览")
        self.assertEqual(normalize(None), "")


class MatchesTest(unittest.TestCase):
    def test_overview_by_title(self):
        ok, marker = matches_overview({"左上": ["星临图志"], "顶部": [], "左下": [], "右侧": [], "右上": []})
        self.assertTrue(ok)
        self.assertTrue(marker.startswith("左上"))

    def test_overview_tolerates_split_title(self):
        """OCR 在“星临图志”中间插空格也必须命中。"""
        ok, _ = matches_overview({"左上": ["星临 图志"], "左下": [], "右上": []})
        self.assertTrue(ok)

    def test_overview_by_right_top_only(self):
        """标题被遮挡时，右上「属性加成总览」要能单独兜底。"""
        ok, marker = matches_overview({"左上": [], "左下": [], "右上": ["属性加成总览"]})
        self.assertTrue(ok)
        self.assertTrue(marker.startswith("右上"))

    def test_overview_by_bottom_button(self):
        ok, marker = matches_overview({"左上": [], "左下": ["显示奇波加成"], "右上": []})
        self.assertTrue(ok)
        self.assertTrue(marker.startswith("左下"))

    def test_overview_rejects_other_pages(self):
        ok, _ = matches_overview({"左上": ["委托"], "左下": ["每日任务"], "右上": ["时间"]})
        self.assertFalse(ok)

    def test_detail_page(self):
        ok, marker = matches_detail({"顶部": ["情报"], "右侧": []})
        self.assertTrue(ok)
        self.assertTrue(marker.startswith("顶部"))
        ok2, _ = matches_detail({"顶部": ["星临图志"], "右侧": ["生态"]})
        self.assertTrue(ok2)

    def test_detail_rejects_overview_texts(self):
        """总览页的文本不能被判成详情页（否则会走错分支）。"""
        ok, _ = matches_detail({"顶部": [], "右侧": ["属性加成总览"]})
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
