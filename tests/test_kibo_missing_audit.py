from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kibo_lib.drawer import AbyssDrawerMixin
from kibo_lib.human import TaskWatchdog
from kibo_lib.store import (
    KiboEntry,
    KiboFarmStore,
    export_missing_report,
    format_missing_log_lines,
    format_missing_report,
    get_missing_report_path,
)


class _DummyBox:
    def __init__(self, name: str, x: int = 120, y: int = 300, width: int = 80, height: int = 24, confidence: float = 0.95):
        self.name = name
        self.x = x
        self.y = y
        self.width = width
        self.height = height
        self.confidence = confidence


class _FakeDrawerTask(AbyssDrawerMixin):
    """用于无游戏窗口单元测试的最小抽屉扫描替身。"""

    def __init__(self, *, pages: list[tuple[np.ndarray, list[_DummyBox], str]], drawer_open_seq: list[bool] | None = None):
        self.width = 1920
        self.height = 1080
        self.pages = pages
        self.page_idx = 0
        self.drawer_open_seq = drawer_open_seq
        self.drawer_check_idx = 0
        self.logs: list[str] = []
        self.infos: dict[str, object] = {}
        self._now = 0.0
        self.scroll_calls = 0

    def active_time(self) -> float:
        return self._now

    def sleep(self, sec: float) -> None:
        self._now += sec

    def log_info(self, msg: str) -> None:
        self.logs.append(str(msg))

    def info_set(self, key: str, value) -> None:
        self.infos[key] = value

    def click(self, *args, **kwargs) -> bool:
        return True

    def is_loading_screen(self, frame) -> bool:
        return False

    def next_frame(self):
        idx = min(self.page_idx, len(self.pages) - 1)
        return self.pages[idx][0]

    def scroll_relative(self, x: float, y: float, ticks: int) -> None:
        self.scroll_calls += 1
        if ticks < 0 and self.page_idx < len(self.pages) - 1:
            self.page_idx += 1

    def _ensure_kibo_drawer_and_names(self, slot_idx: int = 0, *, keep_if_open: bool = False) -> bool:
        return True

    def _filter_abyss_element(self, element: str, watchdog: TaskWatchdog) -> bool:
        return True

    def _is_abyss_filter_modal_open(self, frame) -> bool:
        return False

    def _is_kibo_drawer_open(self, frame) -> bool:
        if self.drawer_open_seq is None:
            return True
        idx = min(self.drawer_check_idx, len(self.drawer_open_seq) - 1)
        self.drawer_check_idx += 1
        return self.drawer_open_seq[idx]

    def _is_show_name_enabled(self, frame) -> bool:
        return True

    def _read_kibo_house_label(self, frame) -> str:
        idx = min(self.page_idx, len(self.pages) - 1)
        return self.pages[idx][2]

    def _ocr_drawer_name_pills(self, frame):
        idx = min(self.page_idx, len(self.pages) - 1)
        return list(self.pages[idx][1])

    def ocr(self, x1, y1, x2, y2, frame=None, threshold=0.25, target_height=None):
        return []


def _make_frame(fill: int = 235, colored_block: bool = False) -> np.ndarray:
    frame = np.full((1080, 1920, 3), fill, dtype=np.uint8)
    if colored_block:
        # 在左侧抽屉区域放入一块高饱和彩色区域模拟奇波立绘
        frame[320:620, 160:520] = (20, 180, 240)
    return frame


def _install_mock_okap_modules():
    """在没有安装 ok-ap 本体的纯 Python 环境中 mock src.* 导入依赖。"""
    src_mod = types.ModuleType("src")
    core_mod = types.ModuleType("src.core")
    base_mod = types.ModuleType("src.core.base_game_task")
    icons_mod = types.ModuleType("src.icons")
    combat_mod = types.ModuleType("src.combat")
    team_mod = types.ModuleType("src.combat.team_manager")
    data_mod = types.ModuleType("src.data")
    feat_mod = types.ModuleType("src.data.feature_list")
    image_mod = types.ModuleType("src.image")
    hud_mod = types.ModuleType("src.image.combat_hud")

    class BaseGameTask:
        def __init__(self, *args, **kwargs):
            self.default_config = {}
            self.config_description = {}
            self.config = {}
            self.executor = None
            self.width = 1920
            self.height = 1080
            self.logs = []
            self.infos = {}
            self._now = 0.0

        def log_info(self, msg: str):
            self.logs.append(str(msg))

        def info_set(self, k: str, v):
            self.infos[k] = v

        def active_time(self) -> float:
            return self._now

        def sleep(self, sec: float):
            self._now += sec

    class Icons:
        Task = "TaskIcon"

    class TeamManager:
        @staticmethod
        def team_state(frame):
            return False, -1, 0

    class FeatureList:
        confirm_button = "confirm_1"
        confirm_button_2 = "confirm_2"
        confirm_button_3 = "confirm_3"

    base_mod.BaseGameTask = BaseGameTask
    icons_mod.Icons = Icons
    team_mod.TeamManager = TeamManager
    feat_mod.FeatureList = FeatureList
    hud_mod._has_enemy_bar = lambda frame: False
    hud_mod.skill_ready = lambda frame, key: False

    return {
        "src": src_mod,
        "src.core": core_mod,
        "src.core.base_game_task": base_mod,
        "src.icons": icons_mod,
        "src.combat": combat_mod,
        "src.combat.team_manager": team_mod,
        "src.data": data_mod,
        "src.data.feature_list": feat_mod,
        "src.image": image_mod,
        "src.image.combat_hud": hud_mod,
    }


class TestStoreAndMissingReport(unittest.TestCase):
    def test_store_unmaxed_audit_and_report_tiers(self):
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "kibo_farm_state.json"
            store = KiboFarmStore(path=state_path)
            store.upsert_scan(no="NO.1", name="小火狐", element="火属性", skill_current=0, skill_target=3, skill_done=False)
            store.upsert_scan(no="NO.2", name="烈焰犬", element="火属性", skill_current=10, skill_target=25, skill_done=False)
            store.upsert_scan(no="NO.3", name="炎龙王", element="火属性", skill_current=25, skill_target=50, skill_done=False)
            store.upsert_scan(no="NO.4", name="已满火灵", element="火属性", skill_current=25, skill_target=25, skill_done=True)
            store.upsert_scan(no="NO.5", name="沧澜龙", element="水属性", skill_current=0, skill_target=50, skill_done=False)
            store.upsert_scan(no="NO.6", name="未知档幼体", element="风属性", skill_current=0, skill_target=0, skill_done=False)
            store.save()

            unmaxed = store.get_unmaxed()
            self.assertEqual([e.no for e in unmaxed], ["NO.1", "NO.2", "NO.3", "NO.6", "NO.5"])

            store.apply_box_audit(found_nos={"NO.2"}, missing_nos={"NO.1", "NO.3", "NO.5", "NO.6"})
            reloaded = KiboFarmStore(path=state_path)
            self.assertFalse(reloaded.entries["NO.2"].missing_in_box)
            self.assertTrue(reloaded.entries["NO.1"].missing_in_box)
            self.assertTrue(reloaded.entries["NO.3"].missing_in_box)
            self.assertTrue(reloaded.entries["NO.5"].missing_in_box)
            self.assertTrue(reloaded.entries["NO.6"].missing_in_box)

            # get_pending 默认排除 missing_in_box 且限制 <=25
            self.assertEqual([e.no for e in reloaded.get_pending(max_target=25)], ["NO.2"])
            self.assertEqual([e.no for e in reloaded.get_missing_in_box()], ["NO.1", "NO.3", "NO.6", "NO.5"])

            near_misses = {"NO.1": ("小火孤", 0.67)}
            report_path = export_missing_report(
                reloaded,
                audited_elements=["火属性", "风属性", "水属性"],
                near_misses=near_misses,
                priority_max_target=25,
            )
            self.assertEqual(report_path, get_missing_report_path(state_path))
            text = report_path.read_text(encoding="utf-8")

            self.assertIn("一、优先补抓（图鉴目标 ≤ 25 次，含未识别目标）—— 共 2 只", text)
            self.assertIn("二、可选补抓（50 档 / 图鉴目标 > 25 次）—— 共 2 只", text)
            self.assertIn("NO.1 小火狐  (进度: 0/3)  [疑似OCR近似: 小火孤 (0.67)]", text)
            self.assertIn("NO.6 未知档幼体  (进度: 未识别目标)", text)
            self.assertIn("NO.3 炎龙王  (进度: 25/50)", text)
            self.assertIn("NO.5 沧澜龙  (进度: 0/50)", text)
            self.assertIn("疑似 OCR 近似未命中", text)

            log_lines = format_missing_log_lines(reloaded, near_misses=near_misses)
            joined_logs = "\n".join(log_lines)
            self.assertIn("优先 ≤25 档", joined_logs)
            self.assertIn("可选 >25 档", joined_logs)
            self.assertIn("NO.1 小火狐≈小火孤(0.67)", joined_logs)

    def test_report_when_zero_missing(self):
        with tempfile.TemporaryDirectory() as td:
            store = KiboFarmStore(path=Path(td) / "kibo_farm_state.json")
            store.upsert_scan(no="NO.1", name="小火狐", element="火属性", skill_current=0, skill_target=3, skill_done=False)
            text = format_missing_report(store)
            self.assertIn("仓库缺失总数：0 只", text)
            self.assertIn("（无）", text)


class TestDrawerPresenceAudit(unittest.TestCase):
    def _entries(self) -> dict[str, KiboEntry]:
        items = [
            KiboEntry(no="NO.1", name="赤焰狐", element="火属性", skill_current=0, skill_target=3),
            KiboEntry(no="NO.2", name="烈焰犬", element="火属性", skill_current=0, skill_target=25),
            KiboEntry(no="NO.3", name="星火幼龙", element="火属性", skill_current=0, skill_target=50),
        ]
        return {e.no: e for e in items}

    def test_early_exit_when_all_targets_found(self):
        entries = self._entries()
        f1 = _make_frame(230, colored_block=True)
        f2 = _make_frame(180, colored_block=True)
        task = _FakeDrawerTask(
            pages=[
                (f1, [_DummyBox("赤焰狐"), _DummyBox("烈焰犬"), _DummyBox("星火幼龙")], ""),
                (f2, [_DummyBox("其他奇波")], ""),
            ]
        )
        wd = TaskWatchdog(task, stall_timeout=30.0)
        res = task._scan_element_drawer_presence(
            element="火属性",
            targets=list(entries.values()),
            all_entries=entries,
            watchdog=wd,
        )
        self.assertTrue(res.completed)
        self.assertEqual(res.found_nos, {"NO.1", "NO.2", "NO.3"})
        self.assertEqual(res.missing_nos, set())
        self.assertEqual(task.scroll_calls, 0)  # 首屏全部找到直接提前退出

    def test_small_box_single_kibo_still_marks_missing_and_captures_near_miss(self):
        entries = self._entries()
        # 仓库中只有 1 只（少于旧版 >=3 的硬阈值），且另有一只 OCR 近似字
        f1 = _make_frame(232, colored_block=True)
        task = _FakeDrawerTask(
            pages=[
                (f1, [_DummyBox("赤焰狐"), _DummyBox("星火幼笼")], ""),
            ]
        )
        wd = TaskWatchdog(task, stall_timeout=30.0)
        res = task._scan_element_drawer_presence(
            element="火属性",
            targets=list(entries.values()),
            all_entries=entries,
            watchdog=wd,
        )
        self.assertTrue(res.completed)
        self.assertEqual(res.found_nos, {"NO.1"})
        self.assertEqual(res.missing_nos, {"NO.2", "NO.3"})
        self.assertIn("NO.3", res.near_misses)
        self.assertEqual(res.near_misses["NO.3"][0], "星火幼笼")

    def test_empty_element_box_marks_all_targets_missing(self):
        entries = self._entries()
        # 纯浅灰空抽屉（0 张卡，无任何高饱和立绘）
        empty_frame = _make_frame(238, colored_block=False)
        task = _FakeDrawerTask(pages=[(empty_frame, [], "")])
        wd = TaskWatchdog(task, stall_timeout=30.0)
        res = task._scan_element_drawer_presence(
            element="火属性",
            targets=list(entries.values()),
            all_entries=entries,
            watchdog=wd,
        )
        self.assertTrue(res.completed)
        self.assertEqual(res.found_nos, set())
        self.assertEqual(res.missing_nos, {"NO.1", "NO.2", "NO.3"})

    def test_cards_visible_but_zero_ocr_refuses_false_missing(self):
        entries = self._entries()
        # 画面明显有彩色卡片，但 OCR 识别到 0 个名字 -> 应判 completed=False 防止误标
        cards_frame = _make_frame(230, colored_block=True)
        task = _FakeDrawerTask(pages=[(cards_frame, [], "")])
        wd = TaskWatchdog(task, stall_timeout=30.0)
        res = task._scan_element_drawer_presence(
            element="火属性",
            targets=list(entries.values()),
            all_entries=entries,
            watchdog=wd,
        )
        self.assertFalse(res.completed)
        self.assertEqual(res.missing_nos, set())

    def test_drawer_occluded_aborts_safely(self):
        entries = self._entries()
        f1 = _make_frame(230, colored_block=True)
        task = _FakeDrawerTask(
            pages=[(f1, [_DummyBox("赤焰狐")], "")],
            drawer_open_seq=[True, False],
        )
        wd = TaskWatchdog(task, stall_timeout=30.0)
        res = task._scan_element_drawer_presence(
            element="火属性",
            targets=list(entries.values()),
            all_entries=entries,
            watchdog=wd,
        )
        self.assertFalse(res.completed)
        self.assertEqual(res.missing_nos, set())

    def test_near_miss_not_polluted_by_other_owned_kibo_misread(self):
        entries = {
            "NO.5": KiboEntry(no="NO.5", name="フレイモ", element="火属性", skill_current=0, skill_target=3),
            "NO.80": KiboEntry(no="NO.80", name="ブレイオス", element="火属性", skill_current=25, skill_target=50),
            "NO.193": KiboEntry(no="NO.193", name="ドラフィ", element="火属性", skill_current=25, skill_target=50),
            "NO.194": KiboEntry(no="NO.194", name="ドラフォルグ", element="火属性", skill_current=0, skill_target=3),
        }
        f1 = _make_frame(230, colored_block=True)
        # 仓库中出现 ブレイオス/ドラフィ 的轻微错读，不应误挂到缺失的 フレイモ / ドラフォルグ 身上
        task = _FakeDrawerTask(
            pages=[(f1, [_DummyBox("ブレイオ"), _DummyBox("トラフ")], "")]
        )
        wd = TaskWatchdog(task, stall_timeout=30.0)
        res = task._scan_element_drawer_presence(
            element="火属性",
            targets=[entries["NO.5"], entries["NO.194"]],
            all_entries=entries,
            watchdog=wd,
        )
        self.assertTrue(res.completed)
        self.assertEqual(res.missing_nos, {"NO.5", "NO.194"})
        self.assertEqual(res.near_misses, {})

    def test_anti_confusion_between_evolution_names(self):
        entries = {
            "NO.10": KiboEntry(no="NO.10", name="クックル", element="风属性", skill_current=0, skill_target=3),
            "NO.11": KiboEntry(no="NO.11", name="クックルク", element="风属性", skill_current=0, skill_target=25),
        }
        f1 = _make_frame(230, colored_block=True)
        # 仓库中只有进化体 クックルク，不应误判幼体 クックル 已持有
        task = _FakeDrawerTask(pages=[(f1, [_DummyBox("クックルク")], "")])
        wd = TaskWatchdog(task, stall_timeout=30.0)
        res = task._scan_element_drawer_presence(
            element="风属性",
            targets=[entries["NO.10"]],
            all_entries=entries,
            watchdog=wd,
        )
        self.assertTrue(res.completed)
        self.assertEqual(res.found_nos, set())
        self.assertEqual(res.missing_nos, {"NO.10"})


class TestTaskModulesAndPackaging(unittest.TestCase):
    def test_task_classes_and_audit_run_flow(self):
        mock_mods = _install_mock_okap_modules()
        with mock.patch.dict(sys.modules, mock_mods):
            for mod_name in ("kibo_box_audit_task", "abyss_kibo_farm_task"):
                sys.modules.pop(mod_name, None)

            import abyss_kibo_farm_task
            import kibo_box_audit_task

            audit_task = kibo_box_audit_task.KiboBoxAuditTask()
            farm_task = abyss_kibo_farm_task.AbyssKiboFarmTask()

            self.assertFalse(audit_task.ensure_main_on_start)
            self.assertFalse(farm_task.ensure_main_on_start)
            self.assertEqual(audit_task.name, "盘点仓库缺失奇波")
            self.assertIn("包含50档等高目标奇波", audit_task.default_config)
            self.assertIn("结束后自动打开缺失报告", farm_task.default_config)

            # 模拟完整 KiboBoxAuditTask.run()：验证自动按属性盘点、更新 state 并写出 txt 报告
            with tempfile.TemporaryDirectory() as td:
                state_path = Path(td) / "user_data" / "kibo_farm_state.json"
                store = KiboFarmStore(path=state_path)
                store.upsert_scan(no="NO.1", name="赤焰狐", element="火属性", skill_current=0, skill_target=3, skill_done=False)
                store.upsert_scan(no="NO.2", name="炎龙王", element="火属性", skill_current=0, skill_target=50, skill_done=False)
                store.save()

                audit_task.config = dict(audit_task.default_config)
                audit_task.config["完成后自动打开缺失报告"] = False
                audit_task.config["完成后提示音"] = False

                empty_frame = _make_frame(238, colored_block=False)
                audit_task.next_frame = lambda: empty_frame
                audit_task._is_formation_page = lambda f: True
                audit_task._is_kibo_drawer_open = lambda f: True
                audit_task._detect_formation_layout = lambda f: None
                audit_task._ensure_kibo_drawer_and_names = lambda slot_idx=0, keep_if_open=False: True
                audit_task._filter_abyss_element = lambda el, wd: True
                audit_task._is_abyss_filter_modal_open = lambda f: False
                audit_task._is_show_name_enabled = lambda f: True
                audit_task._read_kibo_house_label = lambda f: ""
                audit_task._ocr_drawer_name_pills = lambda f: []
                audit_task.ocr = lambda *a, **kw: []
                audit_task.scroll_relative = lambda *a, **kw: None

                with mock.patch.object(kibo_box_audit_task, "KiboFarmStore", lambda: KiboFarmStore(path=state_path)):
                    audit_task.run()

                report_path = get_missing_report_path(state_path)
                self.assertTrue(report_path.is_file())
                content = report_path.read_text(encoding="utf-8")
                self.assertIn("NO.1 赤焰狐", content)
                self.assertIn("NO.2 炎龙王", content)
                self.assertEqual(audit_task.infos.get("优先缺失(<=25)"), 1)
                self.assertEqual(audit_task.infos.get("高档缺失(>25)"), 1)

    def test_manifest_and_build_plugin_archive(self):
        manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], "1.1.1")
        self.assertIn(["kibo_box_audit_task", "KiboBoxAuditTask"], manifest["tasks"])

        import build_plugin

        archive = build_plugin.build()
        self.assertTrue(archive.is_file())
        with zipfile.ZipFile(archive, "r") as zf:
            names = set(zf.namelist())
        for expected in (
            "manifest.json",
            "kibo_codex_scan_task.py",
            "kibo_box_audit_task.py",
            "abyss_kibo_farm_task.py",
            "kibo_lib/__init__.py",
            "kibo_lib/drawer.py",
            "kibo_lib/human.py",
            "kibo_lib/store.py",
            "README.md",
            "LICENSE",
        ):
            self.assertIn(expected, names)


if __name__ == "__main__":
    unittest.main()
