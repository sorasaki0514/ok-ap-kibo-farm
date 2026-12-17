from __future__ import annotations

import os
import random
import re

import cv2
import numpy as np

try:
    from .kibo_lib.drawer import AbyssDrawerMixin
    from .kibo_lib.human import (
        TaskWatchdog,
        WatchdogTimeoutError,
        beep_notify,
        human_click,
        human_scroll,
        human_sleep,
        rand_down_time,
    )
    from .kibo_lib.store import (
        KiboEntry,
        KiboFarmStore,
        export_missing_report,
        format_missing_log_lines,
        is_better_matched_by_other_entry,
        is_claimed_by_other_entry,
        match_name_in_box,
        name_similarity_ratio,
        normalize_kibo_name,
        parse_element_list,
    )
except ImportError:
    from kibo_lib.drawer import AbyssDrawerMixin
    from kibo_lib.human import (
        TaskWatchdog,
        WatchdogTimeoutError,
        beep_notify,
        human_click,
        human_scroll,
        human_sleep,
        rand_down_time,
    )
    from kibo_lib.store import (
        KiboEntry,
        KiboFarmStore,
        export_missing_report,
        format_missing_log_lines,
        is_better_matched_by_other_entry,
        is_claimed_by_other_entry,
        match_name_in_box,
        name_similarity_ratio,
        normalize_kibo_name,
        parse_element_list,
    )

from src.combat.team_manager import TeamManager
from src.core.base_game_task import BaseGameTask
from src.data.feature_list import FeatureList
from src.icons import Icons
from src.image.combat_hud import _has_enemy_bar, skill_ready


class AbyssKiboFarmTask(AbyssDrawerMixin, BaseGameTask):
    """深渊（恒渊回影 / 天道の余座）刷奇波技能（国/日服通用，单队/双队深渊自适应，带拟人偏移与异常熔断）。"""

    # 需在深渊编队界面或深渊场内直接启动，关闭新版 ok-ap 启动前自动按 ESC 退出深渊的行为
    ensure_main_on_start = False

    _INTRO_BANNER_RE = re.compile(
        r"任意の場所|タップ|閉じる|クリック|点击任意|点击空白|点击屏幕|关闭",
        re.IGNORECASE,
    )
    _CONFIRM_MODAL_TEXT_RE = re.compile(
        r"満員ではありません|挑戦を開始しますか|放棄しますか|リセットされます|編成を調整すると|"
        r"未满员|不满|开始挑战|放弃关卡|放弃当前|重置关卡|是否替换|确认放弃",
        re.IGNORECASE,
    )
    _FORMATION_ADJUST_RE = re.compile(r"編成調整|编队调整|编成调整|调整编队", re.IGNORECASE)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "深渊刷奇波技能"
        self.icon = Icons.Task
        self.description = (
            "支持国服与日服、单队与双队深渊："
            "① 开启「启用图鉴清单自动换队」后按「图鉴扫描待刷奇波」生成的清单自动换队连刷并保存断点；"
            "② 关闭自动换队时仅刷当前队伍指定轮数。内置随机坐标偏移、随机延迟、装载反验证与超时自动熔断停机。"
        )
        self.default_config.update({
            "启用图鉴清单自动换队": True,
            "图鉴任务目标上限(次)": 25,
            "自动换队筛选属性(留空全部)": "",
            "目标轮数": 25,
            "释放槽位": "1,2,3",
            "奇波技能键": "q",
            "开局点击画面": False,
            "开局前进时长(秒)": 1.0,
            "未见怪自动补走": True,
            "等待刷怪延时(秒)": 0.35,
            "末技能后延时(秒)": 0.45,
            "单槽位施放超时(秒)": 4.5,
            "无进展超时熔断(秒)": 45,
            "重开按钮文本(正则)": "重新挑战本间|重新挑战|ステージやり直し|再挑戦|再チャレンジ|リトライ|やり直|再戦",
            "确认按钮文本(正则)": "确认|确定|確認|確定|はい|OK",
            "最后一轮后重新挑战": False,
            "结束后自动打开缺失报告": False,
            "完成后提示音": True,
        })
        self.config_description.update({
            "启用图鉴清单自动换队": "开启后按 user_data/kibo_farm_state.json 待刷名单自动换队连刷；请先运行「图鉴扫描待刷奇波」。",
            "图鉴任务目标上限(次)": "只挑选图鉴生态任务目标 <= 此值的未完成奇波（0/3 和 0/25 填 25；想刷 50 档填 50）。",
            "自动换队筛选属性(留空全部)": "可选填如「火属性,风属性」只刷指定属性；留空则按清单刷全部待刷属性。",
            "目标轮数": "每批 3 只奇波在深渊里循环放技能的轮数（试跑可先改 2，正式刷改 25）。",
            "释放槽位": "单组模式下要放奇波技能的槽位（自动换队模式下按实际装入的奇波数量自动决定）。",
            "奇波技能键": "游戏内释放奇波主动技能的快捷键，默认 q（视觉判定固定读奇波技能槽）。",
            "开局点击画面": "横幅关闭、队伍 HUD 出现后是否再补点一次画面中央（默认关闭）。",
            "开局前进时长(秒)": "每轮关掉横幅后按住 W 往前走的基础时长（用于触发刷怪），设为 0 则不前进。",
            "未见怪自动补走": "走完基础时长后若未见怪物血条，则小步补按 W（最多 4 步）直到刷怪。",
            "等待刷怪延时(秒)": "往前走触发怪物后、放第一个奇波技能前的短暂缓冲时间。",
            "末技能后延时(秒)": "最后一位角色释放奇波技能后等待入账再按 ESC 的时间。",
            "单槽位施放超时(秒)": "单个角色尝试切换+释放奇波技能的最大等待秒数。",
            "无进展超时熔断(秒)": "中途卡加载或弹出意外窗口导致超过此时长无任何实质进展时，自动停机释放鼠标并警报。",
            "重开按钮文本(正则)": "ESC 暂停菜单里「重新挑战本间 / ステージやり直し」按钮的 OCR 匹配正则。",
            "确认按钮文本(正则)": "弹窗二次确认按钮的 OCR 匹配正则。",
            "最后一轮后重新挑战": "仅在单组模式生效；关闭时刷满最后一轮直接停手。",
            "结束后自动打开缺失报告": "自动换队结束且存在仓库缺失奇波时，是否自动用记事本打开 user_data/kibo_missing_report.txt（无论开关都会导出文件并打印日志）。",
            "完成后提示音": "任务完成或异常熔断停机时播放提示音。",
        })
        self._confirm_pattern = re.compile(r"确认|确定|確認|確定|はい|OK", re.IGNORECASE)
        self._active_slot_y = self._DUAL_TEAM_SLOT_Y
        self._active_lv_band = self._DUAL_TEAM_LV_BAND
        self._session_near_misses: dict[str, tuple[str, float]] = {}

    # ── 配置解析与通用工具 ───────────────────────────────
    def _parse_slots(self) -> list[int]:
        raw = str(self.config.get("释放槽位", "1,2,3"))
        slots: list[int] = []
        for token in re.split(r"[,，\s]+", raw.strip()):
            if token in ("1", "2", "3"):
                idx = int(token) - 1
                if idx not in slots:
                    slots.append(idx)
        return slots or [0, 1, 2]

    def _compile_regex(self, key: str, fallback: str) -> re.Pattern[str]:
        pattern = str(self.config.get(key, fallback) or fallback).strip()
        try:
            return re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            self.log_info(f"[配置警告] {key} 正则无效 ({exc})，已回退默认值")
            return re.compile(fallback, re.IGNORECASE)

    def _jitter(self, base: float, spread: float = 0.04) -> float:
        return max(0.02, base + random.uniform(-spread, spread))

    def _warn_if_auto_combat_enabled(self) -> None:
        for task in getattr(self.executor, "trigger_tasks", ()) or ():
            if type(task).__name__ == "AutoCombatTask" and getattr(task, "enabled", False):
                self.log_info("[提示] 检测到「自动战斗」触发任务已开启，建议先关闭以免抢切人和抢放技能！")
                return

    # ── 战斗界面状态判定 ─────────────────────────────────
    def _combat_hud_ready(self, frame) -> tuple[bool, int, int]:
        if frame is None or self.is_loading_screen(frame):
            return False, -1, 0
        visible, current, count = TeamManager.team_state(frame)
        return visible, current, count

    def _dismiss_intro_banner(self, frame) -> bool:
        """检测深渊开局环境增益横幅底部提示并拟人点击空白处关闭。"""
        if frame is None:
            return False
        boxes = self.ocr(0.30, 0.89, 0.70, 0.99, frame=frame, threshold=0.28)
        for box in boxes:
            text = box.name or ""
            if text and self._INTRO_BANNER_RE.search(text):
                self.log_info(f"检测到开局横幅「{text}」，点击关闭")
                human_click(self, 0.50, 0.85, jitter_rel=0.025, after_sleep=0.35)
                return True
        return False

    def _wait_stage_ready(
        self,
        first_slot: int,
        watchdog: TaskWatchdog,
        timeout: float = 25.0,
        require_q_ready: bool = False,
        click_if_blocked: bool = True,
    ) -> bool:
        """等待关卡加载完成、关掉开局横幅并进入可操作界面（右侧队伍槽位稳定出现）。"""
        self.info_set("当前状态", "等待进图就绪")
        stable_frames = 0
        no_hud_since: float | None = None
        last_unblock_click = -10.0

        for frame in self.loop(time_out=timeout, raise_if_time_out=False):
            watchdog.check("等待深渊进图就绪")
            if frame is None or self.is_loading_screen(frame):
                stable_frames = 0
                no_hud_since = None
                self.sleep(0.1)
                continue

            visible, current, count = self._combat_hud_ready(frame)
            if not visible or count <= 0:
                stable_frames = 0
                if click_if_blocked:
                    confirm_btn = self._find_confirm_popup(frame, self._confirm_pattern)
                    if confirm_btn is not None:
                        self.log_info(f"等待进图期间检测到确认弹窗「{getattr(confirm_btn, 'name', '确认')}」，点击确认")
                        human_click(self, confirm_btn, after_sleep=0.55)
                        no_hud_since = None
                        last_unblock_click = self.active_time()
                        continue
                    if self._dismiss_intro_banner(frame):
                        no_hud_since = None
                        last_unblock_click = self.active_time()
                        continue
                now = self.active_time()
                if no_hud_since is None:
                    no_hud_since = now
                elif click_if_blocked and now - no_hud_since >= 1.2 and now - last_unblock_click >= 1.6:
                    self.log_info("加载已结束但未见队伍 HUD，点击屏幕空白处关闭开局提示")
                    human_click(self, 0.50, 0.85, jitter_rel=0.025, after_sleep=0.35)
                    last_unblock_click = self.active_time()
                else:
                    self.sleep(0.1)
                continue

            no_hud_since = None
            if require_q_ready and not skill_ready(frame, "q") and current == first_slot:
                stable_frames = 0
                self.sleep(0.08)
                continue

            stable_frames += 1
            if stable_frames >= 2:
                return True
            self.sleep(0.06)
        return False

    def _start_round_and_trigger_monsters(
        self,
        round_idx: int,
        target_rounds: int,
        click_start: bool,
        forward_sec: float,
        auto_advance_until_enemy: bool,
        spawn_delay: float,
    ) -> None:
        if click_start:
            self.info_set("当前状态", f"第 {round_idx}/{target_rounds} 轮：点击激活画面")
            human_click(self, 0.50, 0.50, jitter_rel=0.03, after_sleep=0.22)

        if forward_sec > 0:
            self.info_set("当前状态", f"第 {round_idx}/{target_rounds} 轮：前进触发怪物")
            step_time = self._jitter(forward_sec, min(0.08, forward_sec * 0.12))
            self.send_key("w", down_time=step_time, after_sleep=self._jitter(0.15, 0.03))

            if auto_advance_until_enemy:
                for extra_step in range(1, 5):
                    frame = self.next_frame()
                    if frame is not None and _has_enemy_bar(frame):
                        self.log_info(f"第 {round_idx} 轮：已检测到怪物刷新")
                        break
                    self.log_info(f"第 {round_idx} 轮：未检测到怪物血条，补走第 {extra_step} 步")
                    self.send_key("w", down_time=self._jitter(0.45, 0.05), after_sleep=self._jitter(0.15, 0.03))
                else:
                    frame = self.next_frame()
                    if frame is not None and not _has_enemy_bar(frame):
                        self.log_info(f"第 {round_idx} 轮：已完成最大补走步数，直接进入施放阶段")

        if spawn_delay > 0:
            self.info_set("当前状态", f"第 {round_idx}/{target_rounds} 轮：等待刷怪稳定")
            human_sleep(self, spawn_delay)

    # ── 切人 + 施放奇波技能 ──────────────────────────────
    def _switch_to_slot(self, slot_idx: int, timeout: float = 4.0) -> bool:
        last_press = -1.0
        low_count_frames = 0
        low_count_since: float | None = None
        for frame in self.loop(time_out=timeout, raise_if_time_out=False):
            visible, current, count = self._combat_hud_ready(frame)
            if not visible:
                low_count_frames = 0
                low_count_since = None
                self.sleep(0.08)
                continue
            now = self.active_time()
            if slot_idx >= count:
                # 战斗/奇波技能特效短暂遮挡右侧头像徽标时，team_state 可能单帧少识别人数；
                # 连续多帧且持续 >= 0.45s 仍不足时才判定为真实缺人，避免误跳过槽位 3。
                low_count_frames += 1
                if low_count_since is None:
                    low_count_since = now
                if low_count_frames >= 6 and (now - low_count_since) >= 0.45:
                    self.log_info(f"当前队伍持续仅 {count} 人，跳过槽位 {slot_idx + 1}")
                    return False
                self.sleep(0.06)
                continue

            low_count_frames = 0
            low_count_since = None
            if current == slot_idx:
                return True

            if last_press < 0 or now - last_press >= self._jitter(0.22, 0.03):
                self.send_key(str(slot_idx + 1), down_time=rand_down_time(0.055, 0.015))
                last_press = now
            self.sleep(0.05)
        return False

    def _cast_kibo_skill_for_slot(self, slot_idx: int, kibo_key: str, timeout: float) -> bool:
        self.info_set("当前状态", f"槽位 {slot_idx + 1} 放奇波技能")
        deadline = self.active_time() + timeout

        if not self._switch_to_slot(slot_idx, timeout=min(3.0, timeout)):
            self.log_info(f"[警告] 切换到槽位 {slot_idx + 1} 超时")
            return False

        human_sleep(self, 0.11, ratio=0.25)

        pressed = False
        first_press_at = -1.0
        last_press = -1.0
        unready_frames = 0
        low_count_frames = 0
        low_count_since: float | None = None
        mismatch_frames = 0
        wait_ready_start = self.active_time()

        while self.active_time() < deadline:
            frame = self.next_frame()
            visible, current, count = self._combat_hud_ready(frame)
            if not visible:
                low_count_frames = 0
                low_count_since = None
                mismatch_frames = 0
                self.sleep(0.06)
                continue
            now = self.active_time()
            if slot_idx >= count:
                low_count_frames += 1
                if low_count_since is None:
                    low_count_since = now
                if low_count_frames >= 6 and (now - low_count_since) >= 0.45:
                    self.log_info(
                        f"[警告] 槽位 {slot_idx + 1} 施放期间持续检测到队伍仅 {count} 人，中止该槽位（pressed={pressed}）"
                    )
                    return pressed
                self.sleep(0.06)
                continue

            low_count_frames = 0
            low_count_since = None
            if current != slot_idx:
                mismatch_frames += 1
                if mismatch_frames < 2:
                    self.sleep(0.05)
                    continue
                mismatch_frames = 0
                rem = max(0.6, min(1.8, deadline - now))
                if not self._switch_to_slot(slot_idx, timeout=rem):
                    self.log_info(
                        f"[警告] 槽位 {slot_idx + 1} 施放期间切人丢失且补切超时（pressed={pressed}）"
                    )
                    return pressed
                human_sleep(self, 0.08)
                continue

            mismatch_frames = 0
            ready = skill_ready(frame, "q")

            if not pressed:
                if ready:
                    self.send_key(kibo_key, down_time=rand_down_time(0.06, 0.018))
                    pressed = True
                    first_press_at = now
                    last_press = now
                    unready_frames = 0
                elif now - wait_ready_start >= 2.2:
                    self.log_info(f"[兜底] 槽位 {slot_idx + 1} 等待 2.2s 未见白环，强制补按 {kibo_key}")
                    self.send_key(kibo_key, down_time=rand_down_time(0.06, 0.018))
                    pressed = True
                    first_press_at = now
                    last_press = now
                    unready_frames = 0
            else:
                if not ready and (now - first_press_at >= 0.22):
                    unready_frames += 1
                    if unready_frames >= 2:
                        self.log_info(f"槽位 {slot_idx + 1} 奇波技能已确认释放")
                        return True
                else:
                    unready_frames = 0
                    if now - last_press >= self._jitter(0.28, 0.03):
                        self.send_key(kibo_key, down_time=rand_down_time(0.06, 0.018))
                        last_press = now

            self.sleep(0.05)

        self.log_info(f"[警告] 槽位 {slot_idx + 1} 奇波技能确认超时（pressed={pressed}）")
        return pressed

    # ── ESC 暂停、重新挑战与退出编队 ─────────────────────
    def _find_pause_button(self, frame, pattern: re.Pattern[str], region=(0.12, 0.55, 0.88, 0.80)):
        boxes = self.ocr(*region, frame=frame, threshold=0.30)
        for box in boxes:
            if box.name and pattern.search(box.name):
                return box, boxes
        return None, boxes

    def _find_confirm_popup(
        self,
        frame,
        confirm_pattern: re.Pattern[str],
        exclude_pattern: re.Pattern[str] | None = None,
    ):
        template_btn = self.find_one(
            feature=[
                FeatureList.confirm_button,
                FeatureList.confirm_button_2,
                FeatureList.confirm_button_3,
            ],
            vertical_variance=0.02,
            horizontal_variance=0.03,
            frame=frame,
        )
        if template_btn is not None:
            return template_btn

        boxes = self.ocr(0.50, 0.57, 0.76, 0.69, frame=frame, threshold=0.22, target_height=1440)
        for box in boxes:
            text = box.name or ""
            if not text:
                continue
            if exclude_pattern is not None and exclude_pattern.search(text):
                continue
            if confirm_pattern.search(text):
                return box

        body_boxes = self.ocr(0.28, 0.45, 0.72, 0.56, frame=frame, threshold=0.25)
        body_text = "".join((b.name or "") for b in body_boxes)
        if body_text and self._CONFIRM_MODAL_TEXT_RE.search(body_text):
            return self.box_of_screen(0.61, 0.605, 0.69, 0.642, name="确认(兜底)")
        return None

    def _restart_stage(
        self,
        first_slot: int,
        restart_pattern: re.Pattern[str],
        confirm_pattern: re.Pattern[str],
        watchdog: TaskWatchdog,
    ) -> bool:
        self.info_set("当前状态", "ESC 重新挑战")
        self.send_key("esc", down_time=rand_down_time(0.08, 0.02), after_sleep=self._jitter(0.55, 0.06))

        clicked_restart = False
        last_esc_at = self.active_time()
        last_ocr_log_at = -10.0

        for frame in self.loop(time_out=10.0, raise_if_time_out=False):
            watchdog.check("寻找重开按钮")
            if self.is_loading_screen(frame):
                clicked_restart = True
                break

            btn, all_boxes = self._find_pause_button(frame, restart_pattern)
            if btn is not None:
                self.log_info(f"识别到重开按钮「{btn.name}」，点击重新挑战")
                human_click(self, btn, after_sleep=0.45)
                clicked_restart = True
                break

            now = self.active_time()
            visible, _, _ = self._combat_hud_ready(frame)
            if visible and now - last_esc_at >= 1.0:
                self.log_info("暂停菜单未弹出，补按一次 ESC")
                self.send_key("esc", down_time=rand_down_time(0.08, 0.02), after_sleep=0.45)
                last_esc_at = self.active_time()
            elif not visible and now - last_ocr_log_at >= 2.0:
                texts = [b.name for b in all_boxes if b.name]
                self.log_info(f"等待重开按钮... 当前暂停页 OCR 文本: {texts}")
                last_ocr_log_at = now
                self.sleep(0.25)
            else:
                self.sleep(0.15)

        if not clicked_restart:
            self.log_info("[错误] 未能识别到重新挑战按钮，请查看日志中的 OCR 文本并调整「重开按钮文本(正则)」")
            watchdog.record_failure("未识别到重开按钮")
            return False

        self.info_set("当前状态", "等待重开加载")
        saw_transition = False
        saw_loading = False
        restart_clicked_at = self.active_time()
        last_reclick_at = restart_clicked_at
        no_menu_since: float | None = None
        last_banner_click = -10.0

        for frame in self.loop(time_out=25.0, raise_if_time_out=False):
            watchdog.check("等待重开加载新回合")
            if self.is_loading_screen(frame):
                saw_transition = True
                saw_loading = True
                no_menu_since = None
                self.sleep(0.12)
                continue

            visible, current, count = self._combat_hud_ready(frame)
            if not visible:
                saw_transition = True
                now = self.active_time()

                if self._dismiss_intro_banner(frame):
                    no_menu_since = None
                    last_banner_click = self.active_time()
                    continue

                if not saw_loading:
                    confirm_btn = self._find_confirm_popup(frame, confirm_pattern, restart_pattern)
                    if confirm_btn is not None:
                        self.log_info(f"检测到确认弹窗「{getattr(confirm_btn, 'name', '确认')}」，点击确认")
                        human_click(self, confirm_btn, after_sleep=0.45)
                        last_reclick_at = self.active_time()
                        no_menu_since = None
                        continue

                    if now - last_reclick_at >= 1.6:
                        btn, _ = self._find_pause_button(frame, restart_pattern)
                        if btn is not None:
                            self.log_info(f"重开按钮「{btn.name}」仍在画面上，补点一次")
                            human_click(self, btn, after_sleep=0.45)
                            last_reclick_at = self.active_time()
                            no_menu_since = None
                            continue

                if no_menu_since is None:
                    no_menu_since = now
                elif now - no_menu_since >= 1.2 and now - last_banner_click >= 1.6:
                    self.log_info("未见暂停菜单与队伍 HUD，点击屏幕空白处关闭开局横幅")
                    human_click(self, 0.50, 0.85, jitter_rel=0.025, after_sleep=0.35)
                    last_banner_click = self.active_time()
                    continue

                self.sleep(0.12)
                continue

            q_ready = skill_ready(frame, "q")
            if saw_transition and count > 0:
                if q_ready or self.active_time() - restart_clicked_at >= 1.8:
                    return True
            elif not saw_transition and q_ready and current == first_slot and (self.active_time() - restart_clicked_at >= 1.2):
                return True

            self.sleep(0.10)

        self.log_info("[错误] 点击重新挑战后等待新回合超时")
        watchdog.record_failure("重开等待新回合超时")
        return False

    def _exit_to_formation(self, confirm_pattern: re.Pattern[str], watchdog: TaskWatchdog) -> bool:
        self.info_set("当前状态", "退回深渊编队页")
        if self._is_formation_page(self.next_frame()):
            return True

        self.send_key("esc", down_time=rand_down_time(0.08, 0.02), after_sleep=0.55)

        clicked_adjust = False
        last_esc_at = self.active_time()
        for frame in self.loop(time_out=10.0, raise_if_time_out=False):
            watchdog.check("退回编队页寻找编队调整按钮")
            if self._is_formation_page(frame):
                return True
            btn, _ = self._find_pause_button(frame, self._FORMATION_ADJUST_RE)
            if btn is not None:
                self.log_info(f"点击「{btn.name}」返回编队页")
                human_click(self, btn, after_sleep=0.50)
                clicked_adjust = True
                break
            visible, _, _ = self._combat_hud_ready(frame)
            if visible and self.active_time() - last_esc_at >= 1.0:
                self.send_key("esc", down_time=rand_down_time(0.08, 0.02), after_sleep=0.45)
                last_esc_at = self.active_time()
            else:
                self.sleep(0.15)

        if not clicked_adjust:
            self.log_info("[错误] 暂停页未找到「编队调整 / 編成調整」按钮")
            watchdog.record_failure("未找到编队调整按钮")
            return False

        for frame in self.loop(time_out=20.0, raise_if_time_out=False):
            watchdog.check("等待返回深渊编队页")
            if self.is_loading_screen(frame):
                self.sleep(0.15)
                continue
            if self._is_formation_page(frame):
                human_sleep(self, 0.35)
                return True
            confirm_btn = self._find_confirm_popup(frame, confirm_pattern, self._FORMATION_ADJUST_RE)
            if confirm_btn is not None:
                self.log_info(f"确认退出到编队页「{getattr(confirm_btn, 'name', '确认')}」")
                human_click(self, confirm_btn, after_sleep=0.55)
                continue
            self.sleep(0.15)

        self.log_info("[错误] 退回深渊编队页超时")
        watchdog.record_failure("退回编队页超时")
        return False

    # ── 深渊编队页右侧槽位装载校验与换奇波 ────────────────
    def _is_card_equipped_in_current_slot(self, frame, cx: float, cy: float) -> bool:
        """检测左侧奇波卡片是否带有浅青蓝发光底框（代表已装备在当前选中的槽位上，再点会卸下）。"""
        patch = self._crop_rel(frame, cx - 0.035, cy - 0.045, cx + 0.035, cy + 0.040)
        if patch.size == 0:
            return False
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        cyan = cv2.inRange(hsv, (78, 22, 180), (108, 130, 255))
        return float(np.mean(cyan > 0)) >= 0.15

    def _is_right_slot_occupied(self, frame, slot_idx: int, *, use_ocr: bool = True) -> bool:
        """反验证右侧 1 队第 slot_idx 个槽位是否确实装有奇波（自动适配单队与双队深渊的 Lv 徽标位置）。"""
        sx = self._SLOT_XS[slot_idx]
        lv_y1, lv_y2 = self._active_lv_band
        patch = self._crop_rel(frame, sx - 0.014, lv_y1, sx + 0.034, lv_y2)
        if patch.size == 0:
            return False
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        dark_ratio = float(np.mean(gray < 95))
        if dark_ratio >= 0.055:
            return True
        if not use_ocr:
            return False
        boxes = self.ocr(sx - 0.016, lv_y1 - 0.002, sx + 0.036, lv_y2 + 0.002, frame=frame, threshold=0.25, target_height=2160)
        return any(b.name and ("lv" in b.name.lower() or any(ch.isdigit() for ch in b.name)) for b in boxes)

    def _slot_kibo_patch(self, frame, slot_idx: int) -> np.ndarray:
        sx, sy = self._slot_pos(slot_idx)
        return self._crop_rel(frame, sx - 0.024, sy - 0.040, sx + 0.024, sy + 0.040)

    def _equip_one_slot_from_element(
        self,
        slot_idx: int,
        element: str,
        candidates: list[KiboEntry],
        used_nos: set[str],
        confirm_pattern: re.Pattern[str],
        store: KiboFarmStore,
        watchdog: TaskWatchdog,
    ) -> KiboEntry | None:
        remaining_by_no: dict[str, KiboEntry] = {
            e.no: e for e in candidates if e.no not in used_nos
        }
        if not remaining_by_no:
            return None

        if not self._ensure_kibo_drawer_and_names(slot_idx=slot_idx):
            watchdog.record_failure(f"无法展开槽位{slot_idx + 1}抽屉")
            return None

        if not self._filter_abyss_element(element, watchdog):
            return None

        human_sleep(self, 0.22)
        frame = self.next_frame()
        if self._is_kibo_drawer_open(frame) and not self._is_show_name_enabled(frame):
            human_click(self, 0.392, 0.170, jitter_rel=0.003, after_sleep=0.35)

        visited_houses: set[str] = set()
        saw_valid_labels = 0
        seen_raw_names: list[str] = []
        seen_raw_norm: set[str] = set()
        failed_nos_this_pass: set[str] = set()
        near_misses: dict[str, tuple[str, float]] = {}
        completed_all_houses = False
        last_drawer_frame = None

        for house_pass in range(8):
            frame = self.next_frame()
            cur_house = self._read_kibo_house_label(frame)
            if cur_house:
                visited_houses.add(cur_house)

            stall_count = 0
            no_new_name_streak = 0
            prev_grid = None
            prev_label_set: set[str] = set()
            seen_labels_all: set[str] = set()
            reached_bottom = False
            house_tag = f"·{cur_house}" if cur_house else ""

            for scroll_page in range(55):
                watchdog.check(f"槽位{slot_idx + 1}在{element}选奇波")
                self.info_set("当前状态", f"槽位{slot_idx + 1}·{element}{house_tag}(第{scroll_page + 1}屏)")
                frame = self.next_frame()
                if self._is_abyss_filter_modal_open(frame) or not self._is_kibo_drawer_open(frame):
                    self.log_info("[警告] 扫屏时奇波抽屉不可见（可能被筛选弹窗遮挡），终止本属性扫描以免误标")
                    return None

                last_drawer_frame = frame
                h, w = frame.shape[:2]
                pill_boxes = self._ocr_drawer_name_pills(frame)
                boxes = list(pill_boxes)

                def _match_candidates(cand_boxes):
                    hit = None
                    for box in sorted(cand_boxes, key=lambda b: (b.y, b.x)):
                        text = (box.name or "").strip()
                        if not text:
                            continue
                        is_wide_merged = (box.width / w) >= 0.088
                        for entry in remaining_by_no.values():
                            if entry.no in failed_nos_this_pass:
                                continue
                            score, center_ratio = match_name_in_box(text, entry.name, allow_merged=is_wide_merged)
                            if score >= 0.78:
                                claimed, other_lbl, other_sc = is_claimed_by_other_entry(
                                    text, entry, score, store.entries, allow_merged=is_wide_merged
                                )
                                if claimed:
                                    continue
                                if hit is None or score > hit[2]:
                                    hit = (entry, box, score, center_ratio)
                            else:
                                y_top_rel = box.y / max(1, h)
                                y_bot_rel = (box.y + box.height) / max(1, h)
                                if not (y_top_rel <= 0.236 or y_bot_rel >= 0.840):
                                    sim = score if score > 0 else name_similarity_ratio(text, entry.name)
                                    if sim >= 0.62:
                                        better_other, _, _ = is_better_matched_by_other_entry(text, entry, sim, store.entries)
                                        if not better_other:
                                            prev_nm = near_misses.get(entry.no)
                                            if prev_nm is None or sim > prev_nm[1]:
                                                near_misses[entry.no] = (text, sim)
                    return hit

                best_hit = _match_candidates(pill_boxes)
                # 双引擎并集兜底：定向胶囊未命中目标时，同帧补跑标准整区 OCR，确保零回退
                if best_hit is None:
                    std_boxes = self.ocr(
                        0.020, 0.228, 0.428, 0.848,
                        frame=frame,
                        threshold=0.25,
                        target_height=1800,
                    )
                    if std_boxes:
                        boxes.extend(std_boxes)
                        best_hit = _match_candidates(std_boxes)

                saw_valid_labels += len(boxes)
                for b in boxes:
                    raw_t = (b.name or "").strip()
                    norm_t = normalize_kibo_name(raw_t)
                    if norm_t and len(norm_t) >= 2 and norm_t not in seen_raw_norm:
                        seen_raw_norm.add(norm_t)
                        seen_raw_names.append(raw_t)

                if best_hit is not None:
                    entry, box, score, center_ratio = best_hit
                    cx = (box.x + box.width * center_ratio) / w
                    cy = (box.y + box.height * 0.5) / h
                    click_y = min(0.810, max(0.252, cy - 0.032))

                    if self._is_card_equipped_in_current_slot(frame, cx, click_y) and self._is_right_slot_occupied(frame, slot_idx):
                        self.log_info(
                            f"槽位 {slot_idx + 1} 当前已装备「{box.name}」({entry.no} {entry.name})，跳过点击防止误卸"
                        )
                        watchdog.beat()
                        return entry

                    before_patch = self._slot_kibo_patch(frame, slot_idx).astype(np.float32)
                    self.log_info(
                        f"槽位 {slot_idx + 1} 命中「{box.name}」({entry.no} {entry.name}, 分={score:.2f}, pos=({cx:.3f},{click_y:.3f}))，单击装备"
                    )

                    equipped_ok = False
                    for try_idx, py in enumerate((click_y, min(0.810, max(0.252, cy - 0.020)), click_y)):
                        human_click(self, cx, py, jitter_rel=0.005, down_time=0.075, after_sleep=0.55)

                        after_frame = self.next_frame()
                        confirm_btn = self._find_confirm_popup(after_frame, confirm_pattern)
                        if confirm_btn is not None:
                            self.log_info("检测到替换确认弹窗，点击确认")
                            human_click(self, confirm_btn, after_sleep=0.55)
                            after_frame = self.next_frame()

                        occupied = self._is_right_slot_occupied(after_frame, slot_idx)
                        if not occupied:
                            self.log_info(f"[反验证] 槽位 {slot_idx + 1} 点击后为空槽（可能触发了卸下），立即重点击装回 {entry.name}")
                            continue

                        if self._is_card_equipped_in_current_slot(after_frame, cx, click_y):
                            self.log_info(f"槽位 {slot_idx + 1} 卡片亮起青蓝框且右侧已装奇波，确认装备 {entry.name}")
                            equipped_ok = True
                            break

                        after_patch = self._slot_kibo_patch(after_frame, slot_idx).astype(np.float32)
                        diff = (
                            float(np.mean(np.abs(after_patch - before_patch)))
                            if after_patch.shape == before_patch.shape and before_patch.size > 0
                            else 0.0
                        )
                        if diff >= 8.0:
                            self.log_info(f"槽位 {slot_idx + 1} 右侧头像已变化 (diff={diff:.1f}) 且有 Lv 徽标，确认装备 {entry.name}")
                            equipped_ok = True
                            break

                        self.log_info(f"槽位 {slot_idx + 1} 第 {try_idx + 1} 次点击未换上 (diff={diff:.1f})，重试点击")

                    if equipped_ok:
                        watchdog.beat()
                        return entry

                    self.log_info(f"[跳过本只] 槽位 {slot_idx + 1} 尝试装备 {entry.no} {entry.name} 未生效，改选其他奇波")
                    failed_nos_this_pass.add(entry.no)
                    continue

                cur_grid = cv2.resize(self._crop_rel(frame, 0.03, 0.25, 0.41, 0.82), (160, 160)).astype(np.float32)
                cur_label_set = {
                    normalize_kibo_name(b.name)
                    for b in boxes
                    if b.name and len(normalize_kibo_name(b.name)) >= 2 and not b.name.strip().lower().startswith("lv")
                }
                new_labels = cur_label_set - seen_labels_all
                seen_labels_all.update(cur_label_set)

                if prev_grid is not None:
                    grid_diff = float(np.mean(np.abs(cur_grid - prev_grid)))
                    union_cnt = len(cur_label_set | prev_label_set)
                    overlap = (len(cur_label_set & prev_label_set) / union_cnt) if union_cnt > 0 else 1.0

                    # 像素几乎纹丝不动(<1.2)时无视个别 OCR 抖动直接判停；否则结合名字重合度判底
                    is_stalled = (
                        grid_diff < 1.2
                        or (grid_diff < 4.5 and overlap >= 0.80)
                        or (grid_diff < 3.0 and len(new_labels) == 0)
                    )
                    if is_stalled:
                        stall_count += 1
                        self.log_info(
                            f"[{element}{house_tag}] 第{scroll_page + 1}屏疑似触底 "
                            f"(grid_diff={grid_diff:.2f}, overlap={overlap:.2f}, new={len(new_labels)}, stall={stall_count}/2)"
                        )
                        if stall_count >= 2:
                            reached_bottom = True
                            break
                    else:
                        stall_count = 0
                        if len(new_labels) > 0:
                            no_new_name_streak = 0
                            watchdog.beat()
                        else:
                            no_new_name_streak += 1
                            if no_new_name_streak >= 4 and grid_diff < 6.0:
                                self.log_info(
                                    f"[{element}{house_tag}] 第{scroll_page + 1}屏连续无新名字且画面基本静止 "
                                    f"(grid_diff={grid_diff:.2f})，判定已滚到底"
                                )
                                reached_bottom = True
                                break
                            if grid_diff >= 6.0:
                                watchdog.beat()
                prev_grid = cur_grid
                prev_label_set = cur_label_set

                # 小步幅重叠滚动(-3格 ≈ 1.5行)，保证每行奇波至少完整出现 2~3 屏，大幅降低边缘裁切与 OCR 漏读
                human_scroll(self, 0.22, 0.52, -3)
                human_sleep(self, 0.42)

            if not reached_bottom:
                break

            # 若存在多个奇波小屋分页，尝试点右侧「>」切换下一个小屋继续找；若无分页或已绕回则结束
            if cur_house:
                human_click(self, 0.289, 0.200, jitter_rel=0.003, after_sleep=0.45)
                next_house = self._read_kibo_house_label(self.next_frame())
                if next_house and next_house not in visited_houses:
                    self.log_info(f"[{element}] 切换到下一个奇波仓库「{next_house}」继续查找")
                    watchdog.beat()
                    continue
            completed_all_houses = True
            break

        trusted_drawer_scan = saw_valid_labels >= 1 or (
            last_drawer_frame is not None and not self._has_any_drawer_cards(last_drawer_frame)
        )
        if completed_all_houses and trusted_drawer_scan and remaining_by_no:
            truly_missing = [e for e in remaining_by_no.values() if e.no not in failed_nos_this_pass]
            if truly_missing:
                missing_names = ", ".join(f"{e.no} {e.name}" for e in truly_missing)
                self.log_info(f"[{element}] 已滚到底，以下 {len(truly_missing)} 只在仓库中未找到将跳过: {missing_names}")
                nm_notes = [
                    f"{e.no} {e.name}≈{near_misses[e.no][0]}({near_misses[e.no][1]:.2f})"
                    for e in truly_missing
                    if e.no in near_misses
                ]
                if nm_notes:
                    self.log_info(f"[{element}] 疑似 OCR 近似未达阈值: {', '.join(nm_notes[:8])}")
                if seen_raw_names:
                    preview = ", ".join(seen_raw_names[:50])
                    suffix = f" ...等共 {len(seen_raw_names)} 种" if len(seen_raw_names) > 50 else f" (共 {len(seen_raw_names)} 种)"
                    self.log_info(f"[{element}] 本轮仓库名牌 OCR 实际识别到: {preview}{suffix}")
                for entry in truly_missing:
                    if entry.no in near_misses:
                        self._session_near_misses[entry.no] = near_misses[entry.no]
                    store.mark_missing(entry.no)
                watchdog.beat()
        return None

    def _prepare_and_start_next_batch(
        self,
        store: KiboFarmStore,
        max_target: int,
        filter_elements: list[str] | None,
        confirm_pattern: re.Pattern[str],
        watchdog: TaskWatchdog,
    ) -> list[tuple[int, KiboEntry]]:
        pending = store.get_pending(max_target=max_target, elements=filter_elements)
        if not pending:
            return []

        # 每次进入编队页自动校准单队居中 vs 双队上排布局
        self._detect_formation_layout(self.next_frame())
        layout_name = "单队居中" if self._active_slot_y > 0.46 else "双队上排"
        self.log_info(f"检测到深渊编队布局: {layout_name} (slot_y={self._active_slot_y:.3f})")
        self.info_set("待刷奇波剩余", len(pending))

        equipped: list[tuple[int, KiboEntry]] = []
        used_nos: set[str] = set()

        for slot_idx in range(3):
            cur_pending = [
                e for e in store.get_pending(max_target=max_target, elements=filter_elements)
                if e.no not in used_nos
            ]
            if not cur_pending:
                break

            by_element: dict[str, list[KiboEntry]] = {}
            for entry in cur_pending:
                by_element.setdefault(entry.element, []).append(entry)

            for element, elem_entries in by_element.items():
                chosen = self._equip_one_slot_from_element(
                    slot_idx=slot_idx,
                    element=element,
                    candidates=elem_entries,
                    used_nos=used_nos,
                    confirm_pattern=confirm_pattern,
                    store=store,
                    watchdog=watchdog,
                )
                if chosen is not None:
                    equipped.append((slot_idx, chosen))
                    used_nos.add(chosen.no)
                    break

        if not equipped:
            return []

        # ── 发车前总闸门反验证：确认每个已选槽位右侧都真实装有奇波（有 Lv 徽标），空槽自动补装 ──
        equipped_map: dict[int, KiboEntry] = {idx: e for idx, e in equipped}
        for verify_round in range(2):
            verify_frame = self.next_frame()
            empty_slots = [idx for idx in sorted(equipped_map.keys()) if not self._is_right_slot_occupied(verify_frame, idx)]
            if not empty_slots:
                self.log_info(f"[反验证通过] 槽位 {[i + 1 for i in sorted(equipped_map.keys())]} 全部确认已装载奇波")
                break
            self.log_info(f"[反验证拦截] 检测到槽位 {[i + 1 for i in empty_slots]} 为空，开始第 {verify_round + 1} 次自动补装")
            for empty_idx in empty_slots:
                old_entry = equipped_map.get(empty_idx)
                retry_list: list[KiboEntry] = []
                if old_entry is not None:
                    retry_list.append(old_entry)
                for e in store.get_pending(max_target=max_target, elements=filter_elements):
                    if e.no not in used_nos:
                        retry_list.append(e)

                by_elem: dict[str, list[KiboEntry]] = {}
                for e in retry_list:
                    by_elem.setdefault(e.element, []).append(e)

                for el, el_entries in by_elem.items():
                    temp_used = used_nos - ({old_entry.no} if old_entry else set())
                    refilled = self._equip_one_slot_from_element(
                        slot_idx=empty_idx,
                        element=el,
                        candidates=el_entries,
                        used_nos=temp_used,
                        confirm_pattern=confirm_pattern,
                        store=store,
                        watchdog=watchdog,
                    )
                    if refilled is not None and self._is_right_slot_occupied(self.next_frame(), empty_idx):
                        equipped_map[empty_idx] = refilled
                        used_nos.add(refilled.no)
                        break

        final_frame = self.next_frame()
        equipped = [
            (idx, equipped_map[idx])
            for idx in sorted(equipped_map.keys())
            if self._is_right_slot_occupied(final_frame, idx)
        ]
        if not equipped:
            self.log_info("[终止] 反验证失败：编队槽位未能装载任何奇波，已拒绝点击开始挑战")
            return []

        summary = ", ".join(f"槽{idx + 1}:{e.no} {e.name}" for idx, e in equipped)
        self.log_info(f"本批编队反验证通过 [{summary}]，点击开始挑战")
        self.info_set("当前批次奇波", summary)

        # 点击右下角黄色「开始挑战 / 挑戦開始」并处理不满员二次确认弹窗
        for attempt in range(4):
            watchdog.check("点击开始挑战进图")
            frame = self.next_frame()
            if self.is_loading_screen(frame) or self._combat_hud_ready(frame)[0]:
                break

            confirm_btn = self._find_confirm_popup(frame, confirm_pattern)
            if confirm_btn is not None:
                self.log_info(f"检测到出战确认弹窗「{getattr(confirm_btn, 'name', '确认')}」，点击确认")
                human_click(self, confirm_btn, after_sleep=0.65)
                continue

            if self._is_formation_page(frame):
                start_boxes = self.ocr(0.65, 0.80, 0.92, 0.89, frame=frame, threshold=0.28)
                start_btn = next((b for b in start_boxes if b.name and self._START_CHALLENGE_RE.search(b.name)), None)
                if start_btn is not None:
                    human_click(self, start_btn, after_sleep=0.75)
                else:
                    human_click(self, 0.790, 0.845, jitter_rel=0.015, after_sleep=0.75)

            entered_stage = False
            for check_frame in self.loop(time_out=2.4, raise_if_time_out=False):
                if self.is_loading_screen(check_frame) or self._combat_hud_ready(check_frame)[0]:
                    entered_stage = True
                    break
                if self._dismiss_intro_banner(check_frame):
                    entered_stage = True
                    break
                popup_btn = self._find_confirm_popup(check_frame, confirm_pattern)
                if popup_btn is not None:
                    self.log_info(f"点开始挑战后弹出确认框「{getattr(popup_btn, 'name', '确认')}」，自动点击确认")
                    human_click(self, popup_btn, after_sleep=0.65)
                    continue
                self.sleep(0.15)
            if entered_stage:
                watchdog.beat()
                break
            self.log_info(f"第 {attempt + 1} 次尝试开始挑战后尚未进入加载，重试")
            watchdog.record_failure("点击开始挑战未进图")

        return equipped

    # ── 执行单个批次的 N 轮深渊循环 ──────────────────────
    def _run_combat_batch(
        self,
        *,
        slots: list[int],
        target_rounds: int,
        kibo_key: str,
        click_start: bool,
        forward_sec: float,
        auto_advance_until_enemy: bool,
        spawn_delay: float,
        post_last_delay: float,
        slot_timeout: float,
        restart_pattern: re.Pattern[str],
        confirm_pattern: re.Pattern[str],
        restart_after_last: bool,
        watchdog: TaskWatchdog,
    ) -> tuple[bool, int, int]:
        if not self._wait_stage_ready(slots[0], watchdog=watchdog, timeout=25.0, require_q_ready=False):
            self.log_info("[终止] 未检测到深渊战斗界面。")
            return False, 0, 0

        completed_rounds = 0
        total_casts = 0
        slot_casts: dict[int, int] = {idx: 0 for idx in slots}
        max_extra_rounds = 3
        max_total_rounds = target_rounds + max_extra_rounds
        self.info_set("已完成轮数", f"0/{target_rounds}")

        round_idx = 0
        while round_idx < max_total_rounds:
            watchdog.check(f"第 {round_idx + 1} 轮深渊战斗")
            if round_idx >= target_rounds:
                active_slots = [idx for idx in slots if slot_casts[idx] < target_rounds]
                if not active_slots:
                    break
                self.log_info(
                    f"自动补刷：槽位 {[s + 1 for s in active_slots]} 尚未满 {target_rounds} 次"
                    f"（当前 { {s + 1: slot_casts[s] for s in slots} }）"
                )
            else:
                active_slots = slots

            round_idx += 1
            self._start_round_and_trigger_monsters(
                round_idx=round_idx,
                target_rounds=target_rounds,
                click_start=click_start,
                forward_sec=forward_sec,
                auto_advance_until_enemy=auto_advance_until_enemy,
                spawn_delay=spawn_delay,
            )

            round_casts = 0
            for slot_idx in active_slots:
                if self._cast_kibo_skill_for_slot(slot_idx, kibo_key, slot_timeout):
                    round_casts += 1
                    total_casts += 1
                    slot_casts[slot_idx] += 1
                    self.info_set("累计奇波技能", total_casts)
                human_sleep(self, 0.11, ratio=0.25)

            if round_casts > 0:
                watchdog.beat()
            else:
                watchdog.record_failure(f"第 {round_idx} 轮未能释放任何奇波技能")

            completed_rounds = round_idx
            self.info_set("已完成轮数", f"{min(completed_rounds, target_rounds)}/{target_rounds}")
            self.log_info(
                f"第 {round_idx}/{target_rounds} 轮完成（本轮 {round_casts}/{len(active_slots)}，"
                f"各槽累计 { {s + 1: slot_casts[s] for s in slots} }）"
            )

            if post_last_delay > 0:
                human_sleep(self, post_last_delay)

            need_more = (round_idx < target_rounds) or (
                round_idx < max_total_rounds and any(slot_casts[idx] < target_rounds for idx in slots)
            )
            if need_more or restart_after_last:
                if not self._restart_stage(active_slots[0], restart_pattern, confirm_pattern, watchdog):
                    self.info_set("当前状态", "重开失败已停止")
                    return False, completed_rounds, total_casts
                if not self._wait_stage_ready(active_slots[0], watchdog=watchdog, timeout=15.0, require_q_ready=False):
                    self.log_info("[终止] 重开后等待新一轮就绪超时")
                    self.info_set("当前状态", "等待新回合超时")
                    return False, completed_rounds, total_casts

        return True, completed_rounds, total_casts

    # ── 主入口 ───────────────────────────────────────────
    def run(self):
        auto_swap = bool(self.config.get("启用图鉴清单自动换队", True))
        max_target = max(1, int(self.config.get("图鉴任务目标上限(次)", self.config.get("清单最大目标上限(次)", 25))))
        raw_elems = str(self.config.get("自动换队筛选属性(留空全部)", "")).strip()
        filter_elements = parse_element_list(raw_elems) if raw_elems else None

        target_rounds = max(1, int(self.config.get("目标轮数", 25)))
        manual_slots = self._parse_slots()
        kibo_key = str(self.config.get("奇波技能键", "q") or "q").strip().lower()
        click_start = bool(self.config.get("开局点击画面", False))
        forward_sec = max(0.0, float(self.config.get("开局前进时长(秒)", 1.0)))
        auto_advance_until_enemy = bool(self.config.get("未见怪自动补走", True))
        spawn_delay = max(0.0, float(self.config.get("等待刷怪延时(秒)", 0.35)))
        post_last_delay = max(0.0, float(self.config.get("末技能后延时(秒)", 0.45)))
        slot_timeout = max(1.5, float(self.config.get("单槽位施放超时(秒)", 4.5)))
        stall_timeout = max(15.0, float(self.config.get("无进展超时熔断(秒)", 45)))
        restart_pattern = self._compile_regex(
            "重开按钮文本(正则)",
            "重新挑战本间|重新挑战|ステージやり直し|再挑戦|再チャレンジ|リトライ|やり直|再戦",
        )
        confirm_pattern = self._compile_regex(
            "确认按钮文本(正则)",
            "确认|确定|確認|確定|はい|OK",
        )
        self._confirm_pattern = confirm_pattern
        restart_after_last = bool(self.config.get("最后一轮后重新挑战", False))
        auto_open_missing = bool(self.config.get("结束后自动打开缺失报告", False))
        beep_enabled = bool(self.config.get("完成后提示音", True))
        self._session_near_misses = {}

        self._warn_if_auto_combat_enabled()
        watchdog = TaskWatchdog(self, stall_timeout=stall_timeout, max_consecutive_failures=3)
        started_at = self.active_time()
        active_store: KiboFarmStore | None = None

        def _finalize_missing_summary(store_obj: KiboFarmStore, *, allow_auto_open: bool) -> None:
            missing_all = store_obj.get_missing_in_box(elements=filter_elements, max_target=None)
            self.info_set("仓库缺失数", len(missing_all))
            report_path = export_missing_report(
                store_obj,
                elements=filter_elements,
                near_misses=self._session_near_misses,
                source="深渊刷奇波技能",
                priority_max_target=min(25, max_target),
            )
            if missing_all:
                for line in format_missing_log_lines(
                    store_obj,
                    elements=filter_elements,
                    near_misses=self._session_near_misses,
                    priority_max_target=min(25, max_target),
                ):
                    self.log_info(line)
                self.log_info(f"未刷满且仓库缺失清单已更新至: {report_path}")
                if allow_auto_open and auto_open_missing:
                    try:
                        if hasattr(os, "startfile"):
                            os.startfile(str(report_path))
                    except Exception as exc:
                        self.log_info(f"[提示] 无法自动打开缺失报告: {exc}")

        try:
            # ── 模式 1：单组手动换队模式 ──
            if not auto_swap:
                self.log_info(
                    f"启动单组深渊刷奇波：目标 {target_rounds} 轮，槽位 {[s + 1 for s in manual_slots]}，快捷键 {kibo_key}，熔断超时 {stall_timeout:.0f}s"
                )
                ok, rounds, casts = self._run_combat_batch(
                    slots=manual_slots,
                    target_rounds=target_rounds,
                    kibo_key=kibo_key,
                    click_start=click_start,
                    forward_sec=forward_sec,
                    auto_advance_until_enemy=auto_advance_until_enemy,
                    spawn_delay=spawn_delay,
                    post_last_delay=post_last_delay,
                    slot_timeout=slot_timeout,
                    restart_pattern=restart_pattern,
                    confirm_pattern=confirm_pattern,
                    restart_after_last=restart_after_last,
                    watchdog=watchdog,
                )
                if ok:
                    elapsed = self.active_time() - started_at
                    self.info_set("当前状态", "已完成（请换下一组奇波）")
                    self.log_info(f"单组完成！共刷 {rounds} 轮、释放 {casts} 次，用时 {elapsed:.1f} 秒。")
                    beep_notify(beep_enabled, alert=False)
                return

            # ── 模式 2：图鉴清单全自动换队连刷模式 ──
            store = KiboFarmStore()
            active_store = store
            pending = store.get_pending(max_target=max_target, elements=filter_elements)
            if not pending:
                missing_existing = store.get_missing_in_box(elements=filter_elements, max_target=None)
                if missing_existing:
                    self.log_info(
                        f"[完成] 可刷奇波已清空；另有 {len(missing_existing)} 只未刷满奇波标记为仓库缺失（详见下方清单与缺失报告）。"
                    )
                    _finalize_missing_summary(store, allow_auto_open=True)
                    self.info_set("当前状态", "可刷清单为空(含仓库缺失)")
                    beep_notify(beep_enabled, alert=False)
                    return
                self.log_info(
                    f"[终止] 本地清单中没有符合条件（目标 <= {max_target} 次）的待刷奇波。"
                    f"请先打开图鉴运行「图鉴扫描待刷奇波」！（清单文件: {store.path}）"
                )
                self.info_set("当前状态", "待刷清单为空")
                beep_notify(beep_enabled, alert=True)
                return

            self.log_info(
                f"启动全自动换队连刷（国/日服通用）：待刷 {len(pending)} 只，每批 {target_rounds} 轮，"
                f"属性过滤={filter_elements or '全部'}，熔断超时={stall_timeout:.0f}s"
            )

            if not self._is_formation_page(self.next_frame()):
                self.log_info("当前不在深渊编队页，尝试先通过 ESC → 编队调整 返回编队页")
                if not self._exit_to_formation(confirm_pattern, watchdog):
                    self.log_info("[终止] 请先手动进入深渊编队页后再启动自动换队模式。")
                    beep_notify(beep_enabled, alert=True)
                    return

            batch_no = 0
            total_farmed_kibos = 0

            while True:
                watchdog.check("准备下一批奇波编队")
                equipped = self._prepare_and_start_next_batch(
                    store=store,
                    max_target=max_target,
                    filter_elements=filter_elements,
                    confirm_pattern=confirm_pattern,
                    watchdog=watchdog,
                )
                if not equipped:
                    break

                batch_no += 1
                batch_slots = [idx for idx, _ in equipped]
                batch_entries = [entry for _, entry in equipped]
                self.info_set("当前批次数", batch_no)
                self.log_info(
                    f"=== 第 {batch_no} 批开刷：{', '.join(f'{e.no} {e.name}' for e in batch_entries)} ==="
                )

                ok, rounds, casts = self._run_combat_batch(
                    slots=batch_slots,
                    target_rounds=target_rounds,
                    kibo_key=kibo_key,
                    click_start=click_start,
                    forward_sec=forward_sec,
                    auto_advance_until_enemy=auto_advance_until_enemy,
                    spawn_delay=spawn_delay,
                    post_last_delay=post_last_delay,
                    slot_timeout=slot_timeout,
                    restart_pattern=restart_pattern,
                    confirm_pattern=confirm_pattern,
                    restart_after_last=False,
                    watchdog=watchdog,
                )
                if not ok:
                    self.log_info(f"[中断] 第 {batch_no} 批未完整跑完（已跑 {rounds} 轮），未标记已完成，下次启动会自动重刷本批。")
                    beep_notify(beep_enabled, alert=True)
                    return

                store.mark_farmed([e.no for e in batch_entries])
                watchdog.beat()
                total_farmed_kibos += len(batch_entries)
                remaining = store.get_pending(max_target=max_target, elements=filter_elements)
                self.info_set("待刷奇波剩余", len(remaining))
                self.log_info(
                    f"第 {batch_no} 批已完成并保存断点！累计刷满 {total_farmed_kibos} 只，剩余待刷 {len(remaining)} 只。"
                )

                if not remaining:
                    break

                if not self._exit_to_formation(confirm_pattern, watchdog):
                    self.log_info("[中断] 无法返回深渊编队页进行下一批换队，已保存进度。")
                    beep_notify(beep_enabled, alert=True)
                    return

            elapsed = self.active_time() - started_at
            self.info_set("当前状态", "全部清单已完成！")
            self.log_info(
                f"全自动换队连刷结束！共完成 {batch_no} 批 / {total_farmed_kibos} 只奇波，总耗时 {elapsed / 60:.1f} 分钟。"
            )
            _finalize_missing_summary(store, allow_auto_open=True)
            beep_notify(beep_enabled, alert=False)
        except WatchdogTimeoutError as exc:
            self.info_set("当前状态", "异常超时已熔断停机")
            self.log_info(f"[熔断停机] {exc}")
            if active_store is not None and active_store.get_missing_in_box(elements=filter_elements, max_target=None):
                _finalize_missing_summary(active_store, allow_auto_open=False)
            beep_notify(beep_enabled, alert=True)
