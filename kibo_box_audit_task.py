from __future__ import annotations

import os

try:
    from .kibo_lib.drawer import AbyssDrawerMixin
    from .kibo_lib.human import TaskWatchdog, WatchdogTimeoutError, beep_notify
    from .kibo_lib.store import (
        ALL_ELEMENTS,
        KiboEntry,
        KiboFarmStore,
        export_missing_report,
        format_missing_log_lines,
        normalize_element,
        parse_element_list,
    )
except ImportError:
    from kibo_lib.drawer import AbyssDrawerMixin
    from kibo_lib.human import TaskWatchdog, WatchdogTimeoutError, beep_notify
    from kibo_lib.store import (
        ALL_ELEMENTS,
        KiboEntry,
        KiboFarmStore,
        export_missing_report,
        format_missing_log_lines,
        normalize_element,
        parse_element_list,
    )

from src.core.base_game_task import BaseGameTask
from src.icons import Icons


class KiboBoxAuditTask(AbyssDrawerMixin, BaseGameTask):
    """在深渊编队页只读盘点奇波仓库，列出所有「图鉴已解锁、技能未刷满但仓库未持有」的奇波并导出 txt 清单。"""

    # 需在深渊编队页（或已展开奇波抽屉）直接启动，关闭新版 ok-ap 启动前自动按 ESC 返回大世界的行为
    ensure_main_on_start = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "盘点仓库缺失奇波"
        self.icon = Icons.Task
        self.description = (
            "先运行「图鉴扫描待刷奇波」生成清单，再在深渊编队页启动本任务："
            "只扫仓库不进战斗，自动按属性核对图鉴中未刷满（≤25 优先档 + 50 档等高目标）的奇波是否在仓库中，"
            "同步更新断点缺失标记并导出可读清单 user_data/kibo_missing_report.txt。"
        )
        self.default_config.update({
            "盘点属性列表(留空按图鉴待刷自动)": "",
            "优先档位上限(次)": 25,
            "包含50档等高目标奇波": True,
            "忽略本地已刷标记(按图鉴原进度)": False,
            "无进展超时熔断(秒)": 45,
            "完成后自动打开缺失报告": True,
            "完成后提示音": True,
        })
        self.config_description.update({
            "盘点属性列表(留空按图鉴待刷自动)": "留空则自动只盘点存在未刷满奇波的属性；也可手动填如 火属性,风属性。",
            "优先档位上限(次)": "报告中归入「优先补抓」的图鉴任务目标上限（默认 25，涵盖 0/3 与 0/25 档）。",
            "包含50档等高目标奇波": "开启后一并盘点 50 档等目标 >25 的未刷满奇波，并在报告中单独分栏列出（不增加额外滚屏次数）。",
            "忽略本地已刷标记(按图鉴原进度)": "关闭时跳过本地已标 farmed 的奇波；开启时完全以图鉴未完成状态为准进行核对。",
            "无进展超时熔断(秒)": "超过此时长无任何新进展或连续失败 3 次时自动停机释放鼠标。",
            "完成后自动打开缺失报告": "盘点结束后自动用系统默认文本编辑器（记事本）打开 user_data/kibo_missing_report.txt。",
            "完成后提示音": "盘点完成或异常熔断时播放提示音。",
        })
        self._active_slot_y = self._DUAL_TEAM_SLOT_Y
        self._active_lv_band = self._DUAL_TEAM_LV_BAND

    def _open_report_file(self, report_path) -> None:
        try:
            if hasattr(os, "startfile"):
                os.startfile(str(report_path))
        except Exception as exc:
            self.log_info(f"[提示] 无法自动打开缺失报告（请手动查看 {report_path}）: {exc}")

    def _emit_report_and_logs(
        self,
        store: KiboFarmStore,
        *,
        elements: list[str] | None,
        audited_elements: list[str],
        near_misses: dict[str, tuple[str, float]],
        priority_max_target: int,
        ignore_farmed: bool,
        auto_open: bool,
    ):
        report_path = export_missing_report(
            store,
            elements=elements,
            audited_elements=audited_elements,
            near_misses=near_misses,
            source="盘点仓库缺失奇波",
            priority_max_target=priority_max_target,
            ignore_farmed=ignore_farmed,
        )
        missing_all = store.get_missing_in_box(
            elements=elements,
            max_target=None,
            ignore_farmed=ignore_farmed,
        )
        missing_priority = [e for e in missing_all if e.skill_target <= priority_max_target]
        missing_high = [e for e in missing_all if e.skill_target > priority_max_target]

        self.info_set("优先缺失(<=25)", len(missing_priority))
        self.info_set("高档缺失(>25)", len(missing_high))
        self.info_set("报告路径", str(report_path))

        for line in format_missing_log_lines(
            store,
            elements=elements,
            near_misses=near_misses,
            priority_max_target=priority_max_target,
            ignore_farmed=ignore_farmed,
        ):
            self.log_info(line)
        self.log_info(f"缺失清单已导出至: {report_path}")

        if auto_open:
            self._open_report_file(report_path)
        return report_path, len(missing_priority), len(missing_high)

    def run(self):
        raw_elems = str(self.config.get("盘点属性列表(留空按图鉴待刷自动)", "")).strip()
        filter_elements = parse_element_list(raw_elems) if raw_elems else None
        priority_max_target = max(1, int(self.config.get("优先档位上限(次)", 25)))
        include_high_target = bool(self.config.get("包含50档等高目标奇波", True))
        ignore_farmed = bool(self.config.get("忽略本地已刷标记(按图鉴原进度)", False))
        stall_timeout = max(15.0, float(self.config.get("无进展超时熔断(秒)", 45)))
        auto_open = bool(self.config.get("完成后自动打开缺失报告", True))
        beep_enabled = bool(self.config.get("完成后提示音", True))

        store = KiboFarmStore()
        if not store.entries:
            self.log_info(
                f"[终止] 尚未找到图鉴扫描档案，请先打开图鉴运行「图鉴扫描待刷奇波」！（档案路径: {store.path}）"
            )
            self.info_set("当前状态", "未找到图鉴档案")
            beep_notify(beep_enabled, alert=True)
            return

        scan_max_target = None if include_high_target else priority_max_target
        targets = store.get_unmaxed(
            elements=filter_elements,
            include_missing=True,
            max_target=scan_max_target,
            ignore_farmed=ignore_farmed,
        )
        if not targets:
            self.log_info("当前图鉴档案中没有未刷满的奇波，无需盘点仓库。")
            self.info_set("当前状态", "无待盘点奇波")
            self._emit_report_and_logs(
                store,
                elements=filter_elements,
                audited_elements=[],
                near_misses={},
                priority_max_target=priority_max_target,
                ignore_farmed=ignore_farmed,
                auto_open=auto_open,
            )
            beep_notify(beep_enabled, alert=False)
            return

        frame = self.next_frame()
        in_formation = self._is_formation_page(frame)
        drawer_open = self._is_kibo_drawer_open(frame)
        if not (in_formation or drawer_open):
            self.log_info("[终止] 未检测到深渊编队界面或奇波抽屉，请先手动进入深渊编队页后再启动本任务。")
            self.info_set("当前状态", "未检测到深渊编队页")
            beep_notify(beep_enabled, alert=True)
            return

        if in_formation:
            self._detect_formation_layout(frame)

        by_element: dict[str, list[KiboEntry]] = {}
        for entry in targets:
            el = normalize_element(entry.element)
            if el:
                by_element.setdefault(el, []).append(entry)

        ordered_base = filter_elements or list(ALL_ELEMENTS)
        elements_to_audit = [el for el in ordered_base if el in by_element]
        for el in by_element:
            if el not in elements_to_audit:
                elements_to_audit.append(el)

        watchdog = TaskWatchdog(self, stall_timeout=stall_timeout, max_consecutive_failures=3)
        started_at = self.active_time()
        all_near_misses: dict[str, tuple[str, float]] = {}
        audited_elements: list[str] = []
        skipped_elements: list[str] = []

        self.info_set("当前状态", "开始盘点仓库")
        self.log_info(
            f"开始盘点仓库缺失奇波：待核对 {len(targets)} 只，涉及 {len(elements_to_audit)} 个属性 "
            f"{elements_to_audit}（包含50档={include_high_target}，熔断超时={stall_timeout:.0f}s）"
        )

        try:
            if not self._ensure_kibo_drawer_and_names(slot_idx=0, keep_if_open=True):
                self.log_info("[终止] 无法展开左侧奇波抽屉，请确认停留在深渊编队页。")
                self.info_set("当前状态", "展开奇波抽屉失败")
                beep_notify(beep_enabled, alert=True)
                return

            for element in elements_to_audit:
                watchdog.check(f"切换盘点 {element}")
                elem_targets = by_element[element]
                self.log_info(f"--- 开始盘点 [{element}]（未刷满目标 {len(elem_targets)} 只） ---")
                res = self._scan_element_drawer_presence(
                    element=element,
                    targets=elem_targets,
                    all_entries=store.entries,
                    watchdog=watchdog,
                    slot_idx=0,
                )
                if not res.completed:
                    skipped_elements.append(element)
                    self.log_info(f"[跳过] [{element}] 本轮未完整扫完，保留原有缺失标记不覆盖")
                    continue

                store.apply_box_audit(found_nos=res.found_nos, missing_nos=res.missing_nos)
                audited_elements.append(element)
                for no, nm in res.near_misses.items():
                    if no in res.missing_nos:
                        all_near_misses[no] = nm

                missing_entries = [e for e in elem_targets if e.no in res.missing_nos]
                if missing_entries:
                    brief = ", ".join(
                        f"{e.no} {e.name}({e.skill_current}/{e.skill_target})" if e.skill_target > 0 else f"{e.no} {e.name}"
                        for e in missing_entries
                    )
                    self.log_info(
                        f"[{element}] 盘点完成（扫 {res.pages_scanned} 屏 / {res.houses_scanned} 仓）："
                        f"持有 {len(res.found_nos)} 只，缺失 {len(res.missing_nos)} 只 -> {brief}"
                    )
                else:
                    self.log_info(
                        f"[{element}] 盘点完成（扫 {res.pages_scanned} 屏 / {res.houses_scanned} 仓）："
                        f"目标 {len(elem_targets)} 只仓库全部持有！"
                    )
        except WatchdogTimeoutError as exc:
            self.info_set("当前状态", "异常超时已熔断停机")
            self.log_info(f"[熔断停机] {exc}（已保存已完成属性的盘点结果并导出阶段性报告）")
            self._emit_report_and_logs(
                store,
                elements=filter_elements,
                audited_elements=audited_elements,
                near_misses=all_near_misses,
                priority_max_target=priority_max_target,
                ignore_farmed=ignore_farmed,
                auto_open=False,
            )
            beep_notify(beep_enabled, alert=True)
            return

        elapsed = self.active_time() - started_at
        self.info_set("当前状态", "盘点完成")
        if skipped_elements:
            self.log_info(f"[提示] 以下属性本轮未完整盘点（已跳过防误标）: {', '.join(skipped_elements)}")

        _, pri_cnt, high_cnt = self._emit_report_and_logs(
            store,
            elements=filter_elements,
            audited_elements=audited_elements,
            near_misses=all_near_misses,
            priority_max_target=priority_max_target,
            ignore_farmed=ignore_farmed,
            auto_open=auto_open,
        )
        self.log_info(
            f"仓库盘点完成！共盘点 {len(audited_elements)}/{len(elements_to_audit)} 个属性，用时 {elapsed:.1f} 秒；"
            f"缺失合计 {pri_cnt + high_cnt} 只（优先 ≤{priority_max_target} 档 {pri_cnt} 只，可选高档 {high_cnt} 只）。"
        )
        beep_notify(beep_enabled, alert=False)
