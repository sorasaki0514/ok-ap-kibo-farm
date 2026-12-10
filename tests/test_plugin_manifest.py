"""插件清单与关键类属性的静态断言（不导入插件，不需要 cv2 或游戏环境）。"""

import ast
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _class_attrs(path: Path, class_name: str) -> dict:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            attrs = {}
            for item in node.body:
                if isinstance(item, ast.Assign):
                    for target in item.targets:
                        if isinstance(target, ast.Name):
                            attrs[target.id] = item.value
            return attrs
    raise AssertionError(f"{path.name} 里找不到类 {class_name}")


class PluginManifestTest(unittest.TestCase):
    def test_manifest_matches_tasks(self):
        payload = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["file_name"], "ok-ap-kibo-farm")
        self.assertRegex(str(payload["version"]), r"^\d+\.\d+\.\d+$")
        tasks = [tuple(item) for item in payload["tasks"]]
        self.assertIn(("kibo_codex_scan_task", "KiboCodexScanTask"), tasks)
        self.assertIn(("abyss_kibo_farm_task", "AbyssKiboFarmTask"), tasks)

    def test_scan_task_skips_ensure_main(self):
        """图鉴页不在 ok-ap 的 Page 拓扑里：启动时若走 ensure_main(esc=True) 会按 ESC 把图鉴退回主界面。"""
        attrs = _class_attrs(ROOT / "kibo_codex_scan_task.py", "KiboCodexScanTask")
        self.assertIn("ensure_main_on_start", attrs)
        self.assertIsInstance(attrs["ensure_main_on_start"], ast.Constant)
        self.assertIs(attrs["ensure_main_on_start"].value, False)

    def test_farm_task_skips_ensure_main(self):
        """深渊页同样不在 Page 拓扑里：启动时的 ensure_main(esc=True) 会把画面从深渊推到 page_main（大世界）。"""
        attrs = _class_attrs(ROOT / "abyss_kibo_farm_task.py", "AbyssKiboFarmTask")
        self.assertIn("ensure_main_on_start", attrs)
        self.assertIsInstance(attrs["ensure_main_on_start"], ast.Constant)
        self.assertIs(attrs["ensure_main_on_start"].value, False)

    def test_runtime_assets_present(self):
        for rel in ("kibo_lib/strip.py", "kibo_lib/catalog.py", "kibo_lib/codex_page.py", "data/catalog_pet.json"):
            self.assertTrue((ROOT / rel).is_file(), rel)


if __name__ == "__main__":
    unittest.main()
