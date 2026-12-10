"""台账：剪影/星结奖励/图鉴校验字段与待刷过滤。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kibo_lib.catalog import KiboCatalog
from kibo_lib.store import KiboFarmStore


class StoreExtTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "state.json"
        self.store = KiboFarmStore(self.path)
        self.catalog = KiboCatalog.load()

    def tearDown(self):
        self.tmp.cleanup()

    def test_repair_wrong_numbers_by_name(self):
        """编号 OCR 误读（NO.83 认成 NO.0）的历史条目按图鉴名称改回正确编号。"""
        from kibo_lib.store import KiboEntry

        self.store.entries["NO.0"] = KiboEntry(no="NO.0", name="霜刃狼", element="冰属性")
        fixed = self.store.repair_numbers(self.catalog)
        self.assertEqual(fixed, [("NO.0", "NO.83")])
        self.assertNotIn("NO.0", self.store.entries)
        self.assertEqual(self.store.entries["NO.83"].name, "霜刃狼")
        self.assertTrue(self.store.entries["NO.83"].catalog_known)

    def test_repair_merges_into_existing_entry(self):
        """目标编号已存在时按较新的进度合并，并删掉误记的重复条目。"""
        from kibo_lib.store import KiboEntry

        self.store.entries["NO.0"] = KiboEntry(
            no="NO.0", name="霜刃狼", element="冰属性",
            star_reward_remaining=5, updated_at="2026-12-11 01:34:34",
        )
        self.store.entries["NO.83"] = KiboEntry(
            no="NO.83", name="霜刃狼", element="冰属性",
            skill_current=2, updated_at="2026-12-10 10:00:00",
        )
        self.assertEqual(self.store.repair_numbers(self.catalog), [("NO.0", "NO.83")])
        self.assertNotIn("NO.0", self.store.entries)
        merged = self.store.entries["NO.83"]
        self.assertEqual(merged.star_reward_remaining, 5)
        self.assertEqual(merged.skill_current, 0)  # 采用更晚更新的进度
        self.assertEqual(merged.updated_at, "2026-12-11 01:34:34")

    def test_repair_keeps_valid_and_unknown(self):
        """合法编号与图鉴里查不到的名称都不动。"""
        from kibo_lib.store import KiboEntry

        self.store.entries["NO.1"] = KiboEntry(no="NO.1", name="随便", element="火属性")
        self.store.entries["NO.999"] = KiboEntry(no="NO.999", name="完全不存在的东西", element="火属性")
        self.assertEqual(self.store.repair_numbers(self.catalog), [])
        self.assertIn("NO.1", self.store.entries)
        self.assertIn("NO.999", self.store.entries)

    def test_silhouette_not_pending(self):
        self.store.upsert_locked("NO.159", element="暗属性", name="狱鬼面", elements="暗、火", catalog_known=True)
        entry = self.store.entries["NO.159"]
        self.assertFalse(entry.unlocked)
        self.assertEqual(entry.elements, "暗、火")
        self.assertTrue(entry.catalog_known)
        self.assertEqual([e.no for e in self.store.get_pending()], [])

    def test_upgrade_and_no_downgrade(self):
        self.store.upsert_locked("NO.159", element="暗属性", name="狱鬼面", elements="暗、火", catalog_known=True)
        self.store.upsert_scan(
            no="NO.159", name="狱鬼面", element="暗属性", skill_current=1, skill_target=3,
            skill_done=False, catalog_known=True, star_reward_remaining=1, star_reward_text="还可获取1次数奖励",
        )
        entry = self.store.entries["NO.159"]
        self.assertTrue(entry.unlocked)
        self.assertEqual((entry.skill_current, entry.skill_target, entry.star_reward_remaining), (1, 3, 1))
        self.assertEqual([e.no for e in self.store.get_pending()], ["NO.159"])
        # 再扫到同一编号的剪影不应把已解锁记录降级
        self.store.upsert_locked("NO.159", element="暗属性", name="狱鬼面", elements="暗、火", catalog_known=True)
        self.assertTrue(self.store.entries["NO.159"].unlocked)

    def test_unknown_reward_does_not_override(self):
        self.store.upsert_scan(no="NO.156", name="猎燃狂鲨", element="火属性", skill_current=0, skill_target=3,
                               skill_done=False, star_reward_remaining=2)
        self.store.upsert_scan(no="NO.156", name="猎燃狂鲨", element="火属性", skill_current=1, skill_target=3,
                               skill_done=False, star_reward_remaining=-1)
        self.assertEqual(self.store.entries["NO.156"].star_reward_remaining, 2)

    def test_legacy_json_defaults(self):
        legacy = Path(self.tmp.name) / "legacy.json"
        legacy.write_text(json.dumps({
            "entries": {
                "NO.156": {
                    "no": "NO.156", "name": "猎燃狂鲨", "element": "火属性",
                    "skill_current": 0, "skill_target": 3, "skill_done": False,
                    "farmed": False, "missing_in_box": False, "raw_task_text": "x", "updated_at": "",
                }
            }
        }, ensure_ascii=False), encoding="utf-8")
        old = KiboFarmStore(legacy)
        entry = old.entries["NO.156"]
        self.assertTrue(entry.unlocked)
        self.assertEqual(entry.star_reward_remaining, -1)
        self.assertFalse(entry.catalog_known)
        self.assertEqual(entry.elements, "")
        self.assertEqual([e.no for e in old.get_pending()], ["NO.156"])

    def test_summary_and_locked_report(self):
        self.store.upsert_locked("NO.159", element="暗属性", name="狱鬼面", elements="暗、火", catalog_known=True)
        self.store.upsert_scan(no="NO.156", name="猎燃狂鲨", element="火属性", skill_current=0, skill_target=3,
                               skill_done=False, catalog_known=True, star_reward_remaining=1)
        summary = self.store.summary(self.catalog)
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["unlocked"], 1)
        self.assertEqual(summary["locked"], 1)
        self.assertEqual(summary["star_reward_total"], 1)
        report = self.store.locked_report(self.catalog)
        self.assertTrue(report["available"])
        confirmed = [info.no for info in report["confirmed"]]
        self.assertIn("NO.159", confirmed)
        self.assertNotIn("NO.156", confirmed)
        self.assertEqual(report["total"], 215)
        self.assertEqual(report["unlocked"], 1)
        unknown = [info.no for info in report["unknown"]]
        self.assertIn("NO.7", unknown)
        # 元素过滤只统计含该元素的条目
        dark_only = self.store.locked_report(self.catalog, elements=["暗属性"])
        self.assertTrue(all("暗" in info.elements for info in dark_only["confirmed"] + dark_only["unknown"]))


if __name__ == "__main__":
    unittest.main()
