"""内置图鉴：精简表加载与查询。"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kibo_lib.catalog import KiboCatalog, element_key


class CatalogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = KiboCatalog.load()

    def test_catalog_loaded(self):
        self.assertTrue(self.catalog.available, self.catalog.error)
        self.assertEqual(self.catalog.count, 215)

    def test_lookup_by_number(self):
        self.assertEqual(self.catalog.get("NO.156").name, "猎燃狂鲨")
        self.assertEqual(list(self.catalog.get("NO.156").elements), ["水", "火"])
        self.assertEqual(self.catalog.get("NO.159").name, "狱鬼面")
        self.assertEqual(self.catalog.get("NO.159").elements_text, "暗、火")
        self.assertEqual(self.catalog.get("NO.11A").name, "糖啾啾")
        # 不带 NO 前缀也要能查到
        self.assertEqual(self.catalog.get("165A").name, "洛伊莱")

    def test_maps_extracted(self):
        self.assertEqual(self.catalog.get("NO.156").maps, ("弗利斯",))
        self.assertEqual(self.catalog.get("NO.156").maps_text, "弗利斯")
        with_maps = [info for info in self.catalog.items if info.maps]
        self.assertEqual(len(with_maps), 145)  # 145 只可捉（其中 25 只两处都有）
        self.assertEqual(sum(len(info.maps) for info in with_maps), 170)  # 新芽山谷 85 + 弗利斯 85
        allowed = {"新芽山谷", "弗利斯"}
        self.assertEqual({m for info in with_maps for m in info.maps} - allowed, set())

    def test_unknown_number(self):
        self.assertIsNone(self.catalog.get("NO.11"))
        self.assertIsNone(self.catalog.get("NO.999"))

    def test_element_key_variants(self):
        self.assertEqual(element_key("火属性"), "火")
        self.assertEqual(element_key("風属性"), "风")
        self.assertEqual(element_key("氷"), "冰")
        self.assertEqual(element_key("闇属性"), "暗")

    def test_candidates_by_element(self):
        candidates = self.catalog.candidates("暗属性")
        self.assertTrue(candidates)
        self.assertTrue(all("暗" in info.elements for info in candidates))
        self.assertGreater(len(self.catalog.candidates()), len(candidates))

    def test_find_by_ocr(self):
        top = self.catalog.find_by_ocr("猎燃狂", "火属性", 3)
        self.assertTrue(top)
        self.assertEqual(top[0][0].no, "NO.156")
        self.assertGreaterEqual(top[0][1], 0.8)
        exact = self.catalog.find_by_ocr("狱鬼面", None, 1)
        self.assertEqual(exact[0][0].no, "NO.159")
        self.assertEqual(self.catalog.find_by_ocr("", None, 1), [])


if __name__ == "__main__":
    unittest.main()
