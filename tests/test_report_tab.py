"""扫描结果阅览页：纯逻辑单测 + 标签页静态断言（不导入 Qt）。"""

import ast
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kibo_lib.report_view import compare_no, count_stats, file_stamp, filter_entries, sort_key, status_of
from kibo_lib.store import KiboFarmStore


class ReportViewTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        store = KiboFarmStore(Path(self.tmp.name) / "state.json")
        store.upsert_scan(
            no="NO.156", name="猎燃狂鲨", element="火属性",
            skill_current=1, skill_target=3, skill_done=False, star_reward_remaining=2,
        )
        store.upsert_scan(
            no="NO.7", name="雪灵仔", element="风属性",
            skill_current=3, skill_target=3, skill_done=True, star_reward_remaining=0,
        )
        store.upsert_locked("NO.11A", element="火属性", name="糖啾啾", elements="火", catalog_known=True)
        self.entries = sorted(store.entries.values(), key=sort_key)

    def tearDown(self):
        self.tmp.cleanup()

    def test_status_of(self):
        by_no = {entry.no: entry for entry in self.entries}
        self.assertEqual(status_of(by_no["NO.156"]), ("待刷", "pending"))
        self.assertEqual(status_of(by_no["NO.7"]), ("生态任务已完成", "done"))
        self.assertEqual(status_of(by_no["NO.11A"]), ("未解锁（剪影）", "locked"))

    def test_count_stats(self):
        stats = count_stats(self.entries)
        self.assertEqual(stats["unlocked"], 2)
        self.assertEqual(stats["locked"], 1)
        self.assertEqual(stats["pending"], 1)
        self.assertEqual(stats["done"], 1)
        # 0 表示“星结奖励已全部领取完成”，不计入剩余可领
        self.assertEqual(stats["star"], 2)

    def test_sort_key_by_number(self):
        nos = [entry.no for entry in self.entries]
        self.assertEqual(nos, ["NO.7", "NO.11A", "NO.156"])  # 纯编号顺序，与属性无关

    def test_scroll_click_allows_filled_slots(self):
        """可点击集合允许补位槽位（如贴右端徽章被切除的 NO.98），但"还有没有新卡"仍只看徽章卡，避免点空卡住翻页。"""
        src = (ROOT / "kibo_codex_scan_task.py").read_text(encoding="utf-8")
        self.assertIn("if card.unlocked and not is_card_visited(card.no, card.hash)", src)
        self.assertIn("card.from_badge and not is_card_visited(card.no, card.hash) for card in after_slots", src)
        self.assertIn("from_badge=any(abs(cx - center) <= 0.004", src)

    def test_drag_uses_child_session_channel(self):
        """子会话/云游戏下 get_game_hwnd() 返回 0，拖动必须走 executor.interaction，否则翻页完全失效。"""
        src = (ROOT / "kibo_codex_scan_task.py").read_text(encoding="utf-8")
        self.assertIn("interaction.mouse_down(", src)
        self.assertIn("interaction.smooth_drag(", src)
        self.assertIn("interaction.mouse_up(", src)
        self.assertIn("interaction is not None and hasattr(interaction", src)

    def test_number_calibrated_by_catalog(self):
        """左上角编号 OCR 误读时按图鉴名称反查纠正，并修掉台账里的旧错号。"""
        src = (ROOT / "kibo_codex_scan_task.py").read_text(encoding="utf-8")
        self.assertIn("def _calibrate_no", src)
        self.assertIn("actual_no, calibrated = self._calibrate_no(", src)
        store_src = (ROOT / "kibo_lib" / "store.py").read_text(encoding="utf-8")
        self.assertIn("def repair_numbers", store_src)

    def test_element_options_not_hardcoded(self):
        """属性下拉曾写死 8 个（含「土」、漏「木」和「地」），必须从 store.ALL_ELEMENTS 派生。"""
        src = (ROOT / "kibo_report_tab.py").read_text(encoding="utf-8")
        self.assertIn("for element in ALL_ELEMENTS", src)
        self.assertNotIn('"土"', src)

    def test_catalog_elements_covered(self):
        """内置图鉴里出现的属性必须都能在 ALL_ELEMENTS 里找到，否则筛选/换队收窄会静默失效。"""
        from kibo_lib.catalog import KiboCatalog
        from kibo_lib.store import ALL_ELEMENTS, element_key

        catalog = KiboCatalog.load()
        known = {element_key(e) for e in ALL_ELEMENTS}
        used = {element_key(e) for info in catalog.items for e in info.elements}
        self.assertEqual(used - known, set(), f"图鉴里有未覆盖的属性: {sorted(used - known)}")

    def test_map_column_present(self):
        """表格要有「捕捉地图」列，且数据取自内置图鉴的 maps_text。"""
        src = (ROOT / "kibo_report_tab.py").read_text(encoding="utf-8")
        self.assertIn('"捕捉地图"', src)
        self.assertIn("maps_text", src)

    def test_report_line_includes_map(self):
        """未解锁清单的每一行要带捕捉地图，直接回答「去哪捉」。"""
        src = (ROOT / "kibo_codex_scan_task.py").read_text(encoding="utf-8")
        self.assertIn("｜捕捉地图：", src)
        self.assertIn("self._report_line(info)", src)

    def test_buttons_use_theme_aware_class(self):
        """原生 QPushButton 在 ok-ap 深色主题下是白底浅字，必须走 qfluentwidgets 的 PushButton。"""
        src = (ROOT / "kibo_report_tab.py").read_text(encoding="utf-8")
        self.assertIn("from ok.ui.qt.kit.buttons import Button as _PushButton", src)
        self.assertNotIn('QPushButton("刷新")', src)

    def test_compare_no(self):
        self.assertTrue(compare_no("NO.9", "NO.10"))
        self.assertFalse(compare_no("NO.10", "NO.9"))
        self.assertTrue(compare_no("NO.11", "NO.11A"))
        self.assertFalse(compare_no("NO.11A", "NO.11"))

    def test_filter_entries(self):
        self.assertEqual([e.no for e, _ in filter_entries(self.entries, element="风")], ["NO.7"])
        self.assertEqual([e.no for e, _ in filter_entries(self.entries, status="locked")], ["NO.11A"])
        self.assertEqual([e.no for e, _ in filter_entries(self.entries, keyword="糖")], ["NO.11A"])
        self.assertEqual([e.no for e, _ in filter_entries(self.entries, keyword="no.15")], ["NO.156"])
        self.assertEqual(len(filter_entries(self.entries)), 3)


class ReportTabManifestTest(unittest.TestCase):
    def test_manifest_declares_custom_tab(self):
        payload = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["custom_tabs"], [["kibo_report_tab", "KiboReportTab"]])

    def test_tab_class_exposes_name(self):
        tree = ast.parse((ROOT / "kibo_report_tab.py").read_text(encoding="utf-8"))
        tab = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "KiboReportTab")
        bases = [getattr(base, "attr", getattr(base, "id", "")) for base in tab.bases]
        self.assertIn("CustomTab", bases)
        name_prop = next(
            node for node in tab.body
            if isinstance(node, ast.FunctionDef) and node.name == "name"
        )
        returns = [
            item.value.value for item in ast.walk(name_prop)
            if isinstance(item, ast.Return) and isinstance(item.value, ast.Constant)
        ]
        self.assertEqual(returns, ["奇波图鉴"])

    def test_report_assets_present(self):
        for rel in ("kibo_report_tab.py", "kibo_lib/report_view.py"):
            self.assertTrue((ROOT / rel).is_file(), rel)


class TabAutoReloadTest(unittest.TestCase):
    def test_tab_defines_auto_reload(self):
        """台账被扫描任务改写后要能自动刷新：切回本页比对 mtime，停留本页轮询。"""
        source = (ROOT / "kibo_report_tab.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        methods: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == "KiboReportTab":
                methods = {item.name for item in node.body if isinstance(item, ast.FunctionDef)}
        for required in ("showEvent", "hideEvent", "_reload_if_changed", "reload"):
            self.assertIn(required, methods)
        self.assertIn("QTimer", source)
        self.assertIn("file_stamp", source)

    def test_file_stamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "state.json"
            self.assertEqual(file_stamp(target), 0.0)
            target.write_text("{}", encoding="utf-8")
            self.assertGreater(file_stamp(target), 0.0)


if __name__ == "__main__":
    unittest.main()
