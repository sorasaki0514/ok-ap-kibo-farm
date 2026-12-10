from __future__ import annotations

import random
import re

import cv2
import numpy as np

try:
    from .kibo_lib.human import (
        TaskWatchdog,
        WatchdogTimeoutError,
        beep_notify,
        human_click,
        human_sleep,
        rand_down_time,
    )
    from .kibo_lib.store import (
        KiboEntry,
        KiboFarmStore,
        element_matches_text,
        is_claimed_by_other_entry,
        match_name_in_box,
        normalize_kibo_name,
        parse_element_list,
    )
    from .kibo_lib.catalog import KiboCatalog
except ImportError:
    from kibo_lib.human import (
        TaskWatchdog,
        WatchdogTimeoutError,
        beep_notify,
        human_click,
        human_sleep,
        rand_down_time,
    )
    from kibo_lib.store import (
        KiboEntry,
        KiboFarmStore,
        element_matches_text,
        is_claimed_by_other_entry,
        match_name_in_box,
        normalize_kibo_name,
        parse_element_list,
    )
    from kibo_lib.catalog import KiboCatalog

from src.combat.team_manager import TeamManager
from src.core.base_game_task import BaseGameTask
from src.data.feature_list import FeatureList
from src.icons import Icons
from src.image.combat_hud import _has_enemy_bar, skill_ready


class AbyssKiboFarmTask(BaseGameTask):
    """深渊（恒渊回影 / 天道の余座）刷奇波技能（国/日服通用，单队/双队深渊自适应，带拟人偏移与异常熔断）。"""

    # 深渊战斗页/编队页都不在 ok-ap 的 Page 拓扑里：框架启动前的 ensure_main(esc=True) 会从深渊连按返回，
    # 一路推到 page_menu → page_main（大世界），任务随即找不到战斗界面。与图鉴扫描任务一致关掉该行为。
    ensure_main_on_start = False

    # 右侧 1 队 3 个奇波槽 X 坐标（单队与双队水平对齐一致）
    _SLOT_XS = (0.668, 0.761, 0.854)
    # 双队深渊 1 队在上方 (y=0.415, Lv条 0.432..0.468)；单队深渊居中 (y=0.506, Lv条 0.520..0.558)
    _DUAL_TEAM_SLOT_Y = 0.415
    _DUAL_TEAM_LV_BAND = (0.432, 0.468)
    _SINGLE_TEAM_SLOT_Y = 0.506
    _SINGLE_TEAM_LV_BAND = (0.520, 0.558)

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
    _START_CHALLENGE_RE = re.compile(r"挑戦開始|开始挑战|挑戰開始", re.IGNORECASE)
    _SHOW_NAME_LABEL_RE = re.compile(r"名前|表示|显示名字|显示名称|名字", re.IGNORECASE)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.catalog = KiboCatalog.load()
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
            "使用内置图鉴辅助匹配": True,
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
            "完成后提示音": True,
        })
        self.config_description.update({
            "启用图鉴清单自动换队": "开启后按 user_data/kibo_farm_state.json 待刷名单自动换队连刷；请先运行「图鉴扫描待刷奇波」。",
            "图鉴任务目标上限(次)": "只挑选图鉴生态任务目标 <= 此值的未完成奇波（0/3 和 0/25 填 25；想刷 50 档填 50）。",
            "自动换队筛选属性(留空全部)": "可选填如「火属性,风属性」只刷指定属性；留空则按清单刷全部待刷属性。",
            "使用内置图鉴辅助匹配": "换队选奇波时用内置图鉴把 OCR 候选收窄到同属性条目，降低生僻字漏识别；内置图鉴缺失时自动忽略。",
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
            "完成后提示音": "任务完成或异常熔断停机时播放提示音。",
        })
        self._confirm_pattern = re.compile(r"确认|确定|確認|確定|はい|OK", re.IGNORECASE)
        self._active_slot_y = self._DUAL_TEAM_SLOT_Y
        self._active_lv_band = self._DUAL_TEAM_LV_BAND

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

    def _crop_rel(self, frame, x1: float, y1: float, x2: float, y2: float) -> np.ndarray:
        h, w = frame.shape[:2]
        return frame[
            max(0, round(y1 * h)):min(h, round(y2 * h)),
            max(0, round(x1 * w)):min(w, round(x2 * w)),
            :3,
        ]

    def _warn_if_auto_combat_enabled(self) -> None:
        for task in getattr(self.executor, "trigger_tasks", ()) or ():
            if type(task).__name__ == "AutoCombatTask" and getattr(task, "enabled", False):
                self.log_info("[提示] 检测到「自动战斗」触发任务已开启，建议先关闭以免抢切人和抢放技能！")
                return

    # ── 单队居中 vs 双队上排深渊编队布局自适应 ───────────
    def _detect_formation_layout(self, frame) -> None:
        """自动判断当前深渊编队是双队（上排 y=0.415）还是单队居中（y=0.506）。"""
        if frame is None:
            return
        # 检查双队第 2 排 Lv 区域 (0.628..0.665) 是否有队伍条/等级徽标
        row2_dark = 0
        for sx in self._SLOT_XS:
            p = self._crop_rel(frame, sx - 0.014, 0.628, sx + 0.034, 0.665)
            if p.size > 0 and float(np.mean(cv2.cvtColor(p, cv2.COLOR_BGR2GRAY) < 95)) >= 0.055:
                row2_dark += 1

        # 同时也检查角色等级（左侧角色 Lv 条）在 y=0.628..0.665 是否存在
        char_row2 = self._crop_rel(frame, 0.60, 0.628, 0.88, 0.665)
        char_row2_boxes = self.ocr(0.58, 0.615, 0.89, 0.675, frame=frame, threshold=0.30) if row2_dark == 0 else []
        has_row2 = row2_dark >= 1 or any(
            b.name and ("lv" in b.name.lower() or "lv." in b.name.lower()) for b in char_row2_boxes
        )

        if has_row2:
            self._active_slot_y = self._DUAL_TEAM_SLOT_Y
            self._active_lv_band = self._DUAL_TEAM_LV_BAND
            return

        # 若没有第 2 排，对比居中单队 (0.520..0.558) 是否有队伍信息
        single_dark = sum(
            1
            for sx in self._SLOT_XS
            if (p := self._crop_rel(frame, sx - 0.014, 0.520, sx + 0.034, 0.558)).size > 0
            and float(np.mean(cv2.cvtColor(p, cv2.COLOR_BGR2GRAY) < 95)) >= 0.055
        )
        if single_dark >= 1:
            self._active_slot_y = self._SINGLE_TEAM_SLOT_Y
            self._active_lv_band = self._SINGLE_TEAM_LV_BAND
        else:
            # 兜底用 OCR 看右侧 Lv 文本主要落在哪个 y 区间
            lv_boxes = self.ocr(0.58, 0.39, 0.89, 0.58, frame=frame, threshold=0.28)
            h = frame.shape[0]
            ys = [(b.y + b.height * 0.5) / h for b in lv_boxes if b.name and "lv" in b.name.lower()]
            if ys and float(np.median(ys)) >= 0.49:
                self._active_slot_y = self._SINGLE_TEAM_SLOT_Y
                self._active_lv_band = self._SINGLE_TEAM_LV_BAND
            else:
                self._active_slot_y = self._DUAL_TEAM_SLOT_Y
                self._active_lv_band = self._DUAL_TEAM_LV_BAND

    def _slot_pos(self, slot_idx: int) -> tuple[float, float]:
        return (self._SLOT_XS[slot_idx], self._active_slot_y)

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
        for frame in self.loop(time_out=timeout, raise_if_time_out=False):
            visible, current, count = self._combat_hud_ready(frame)
            if not visible:
                self.sleep(0.08)
                continue
            if slot_idx >= count:
                self.log_info(f"当前队伍仅 {count} 人，跳过槽位 {slot_idx + 1}")
                return False
            if current == slot_idx:
                return True

            now = self.active_time()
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
        wait_ready_start = self.active_time()

        while self.active_time() < deadline:
            frame = self.next_frame()
            visible, current, count = self._combat_hud_ready(frame)
            if not visible:
                self.sleep(0.06)
                continue
            if slot_idx >= count:
                return False
            if current != slot_idx:
                if not self._switch_to_slot(slot_idx, timeout=1.5):
                    return False
                human_sleep(self, 0.08)
                continue

            ready = skill_ready(frame, "q")
            now = self.active_time()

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

    def _is_formation_page(self, frame) -> bool:
        if frame is None or self.is_loading_screen(frame):
            return False
        boxes = self.ocr(0.65, 0.80, 0.92, 0.89, frame=frame, threshold=0.30)
        return any(b.name and self._START_CHALLENGE_RE.search(b.name) for b in boxes)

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

    # ── 深渊编队页自动筛选与换奇波（国/日服 & 单/双队自适应）──
    def _is_kibo_drawer_open(self, frame) -> bool:
        if frame is None:
            return False
        boxes = self.ocr(0.28, 0.145, 0.43, 0.215, frame=frame, threshold=0.28)
        return any(b.name and self._SHOW_NAME_LABEL_RE.search(b.name) for b in boxes)

    def _is_show_name_enabled(self, frame) -> bool:
        patch = self._crop_rel(frame, 0.372, 0.152, 0.415, 0.192)
        if patch.size == 0:
            return False
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        yellow = cv2.inRange(hsv, (14, 95, 160), (42, 255, 255))
        return float(np.count_nonzero(yellow)) / yellow.size >= 0.08

    def _ensure_kibo_drawer_and_names(self, slot_idx: int = 0) -> bool:
        sx, sy = self._slot_pos(slot_idx)
        human_click(self, sx, sy, jitter_rel=0.005, after_sleep=0.45)
        frame = self.next_frame()
        if not self._is_kibo_drawer_open(frame):
            human_click(self, sx, sy, jitter_rel=0.005, after_sleep=0.50)
            frame = self.next_frame()
        if not self._is_kibo_drawer_open(frame):
            self.log_info(f"[错误] 点击槽位 {slot_idx + 1} ({sx:.3f}, {sy:.3f}) 后未能打开左侧奇波抽屉")
            return False

        if not self._is_show_name_enabled(frame):
            self.log_info("打开「显示名字 / 名前を表示」开关")
            human_click(self, 0.392, 0.170, jitter_rel=0.003, after_sleep=0.35)
            if not self._is_show_name_enabled(self.next_frame()):
                boxes = self.ocr(0.28, 0.145, 0.42, 0.210, frame=self.next_frame(), threshold=0.28)
                if boxes:
                    b = boxes[0]
                    cx = (b.x + b.width) / self.width + 0.025
                    cy = (b.y + b.height * 0.5) / self.height
                    human_click(self, min(0.41, cx), cy, jitter_rel=0.003, after_sleep=0.35)
        return True

    def _is_abyss_filter_modal_open(self, frame) -> bool:
        if frame is None:
            return False
        boxes = self.ocr(0.12, 0.22, 0.32, 0.31, frame=frame, threshold=0.30)
        return any(b.name and ("フィルター" in b.name or "筛选" in b.name) for b in boxes)

    def _filter_abyss_element(self, element: str, watchdog: TaskWatchdog) -> bool:
        self.info_set("当前状态", f"深渊筛选：{element}")
        opened = False
        for _ in range(3):
            watchdog.check(f"打开深渊筛选弹窗({element})")
            frame = self.next_frame()
            if self._is_abyss_filter_modal_open(frame):
                opened = True
                break
            human_click(self, 0.065, 0.870, jitter_rel=0.004, after_sleep=0.45)
            if self._is_abyss_filter_modal_open(self.next_frame()):
                opened = True
                break
            human_sleep(self, 0.20)

        if not opened:
            self.log_info(f"[错误] 无法打开深渊奇波筛选弹窗（目标属性: {element}）")
            watchdog.record_failure(f"打不开深渊筛选弹窗({element})")
            return False

        # 点击「重置筛选 / リセット」并滚回顶部避免位置偏移跳过火属性
        frame = self.next_frame()
        reset_boxes = self.ocr(0.50, 0.77, 0.68, 0.86, frame=frame, threshold=0.30)
        reset_btn = next((b for b in reset_boxes if b.name and ("リセット" in b.name or "重置" in b.name)), None)
        if reset_btn is not None:
            human_click(self, reset_btn, after_sleep=0.25)
        else:
            human_click(self, 0.596, 0.815, jitter_rel=0.008, after_sleep=0.25)

        self.scroll_relative(0.50, 0.52, 25)
        human_sleep(self, 0.20)

        target_box = None
        for _ in range(10):
            watchdog.check(f"深渊筛选查找{element}")
            frame = self.next_frame()
            fh = frame.shape[0] if frame is not None else self.height
            boxes = self.ocr(0.22, 0.30, 0.78, 0.76, frame=frame, threshold=0.28)
            for b in boxes:
                if b.name and element_matches_text(element, b.name):
                    cy_rel = (b.y + b.height * 0.5) / max(1, fh)
                    if 0.315 <= cy_rel <= 0.745:
                        target_box = b
                        break
            if target_box is not None:
                break
            self.scroll_relative(0.50, 0.52, -5)
            human_sleep(self, 0.32)

        if target_box is None:
            self.log_info(f"[错误] 深渊筛选弹窗未找到「{element}」")
            human_click(self, 0.875, 0.255, jitter_rel=0.004, after_sleep=0.30)
            watchdog.record_failure(f"深渊筛选未找到{element}")
            return False

        self.log_info(f"深渊筛选命中「{target_box.name}」，点击勾选")
        human_click(self, target_box, after_sleep=0.30)

        for confirm_try in range(3):
            watchdog.check(f"确认深渊筛选({element})")
            frame = self.next_frame()
            if not self._is_abyss_filter_modal_open(frame):
                watchdog.beat()
                return True
            confirm_boxes = self.ocr(0.65, 0.77, 0.85, 0.86, frame=frame, threshold=0.25)
            confirm_btn = next((b for b in confirm_boxes if b.name and ("確認" in b.name or "确认" in b.name)), None)
            if confirm_btn is not None:
                human_click(self, confirm_btn, after_sleep=0.55)
            else:
                human_click(self, 0.746, 0.815, jitter_rel=0.008, after_sleep=0.55)

            if not self._is_abyss_filter_modal_open(self.next_frame()):
                watchdog.beat()
                return True
            self.log_info(f"第 {confirm_try + 1} 次点击筛选确认后弹窗仍开着，补点一次")

        watchdog.record_failure(f"深渊筛选确认未关闭({element})")
        return False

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

    _HOUSE_LABEL_RE = re.compile(r"(?:小屋|ハウス|仓库|倉庫|ボックス|box|\d+号)", re.IGNORECASE)
    _DRAWER_COL_XS = (0.080, 0.155, 0.230, 0.305, 0.381)

    class _PillOcrBox:
        __slots__ = ("x", "y", "width", "height", "name", "confidence")

        def __init__(self, x: int, y: int, width: int, height: int, name: str, confidence: float):
            self.x = x
            self.y = y
            self.width = width
            self.height = height
            self.name = name
            self.confidence = confidence

    def _read_kibo_house_label(self, frame) -> str:
        """读取左侧奇波抽屉顶部的分仓名称（如 奇波小屋1号 / キボハウス1）；筛选合并时若未显示则返回空串。"""
        if frame is None:
            return ""
        boxes = self.ocr(0.180, 0.172, 0.286, 0.220, frame=frame, threshold=0.28)
        text = "".join((b.name or "").strip() for b in sorted(boxes, key=lambda b: b.x))
        if text and self._HOUSE_LABEL_RE.search(text):
            return text
        return ""

    def _detect_drawer_name_pills(self, frame) -> list[tuple[int, int, int, int]]:
        """基于 5 列固定网格与深灰名牌条行投影，精准切出左侧仓库所有奇波名字胶囊，彻底避开上方像素立绘与底座干扰。"""
        if frame is None or frame.size == 0:
            return []
        h, w = frame.shape[:2]
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        S = hsv[:, :, 1]
        V = hsv[:, :, 2]

        is_dark = (S <= 60) & (V >= 28) & (V <= 170)
        is_white = (S <= 60) & (V >= 165)
        is_neutral = (S <= 65)
        hgrad = np.abs(np.diff(gray.astype(np.int16), axis=1))
        hgrad = np.pad(hgrad, ((0, 0), (0, 1)))

        y_min = int(h * 0.225)
        y_max = int(h * 0.850)
        if y_max <= y_min + 20:
            return []

        pill_h = max(8, int(round(h * 0.0165)))
        half_pw = max(10, int(round(w * 0.019)))
        kernel = np.ones(pill_h, dtype=np.float32) / pill_h
        gap_start = pill_h // 2 + max(2, int(round(h * 0.004)))
        gap_len = max(4, int(round(h * 0.014)))
        k_gap = np.ones(gap_len, dtype=np.float32) / gap_len
        gap_shift = gap_start + gap_len // 2

        col_scores = np.zeros((len(self._DRAWER_COL_XS), y_max - y_min), dtype=np.float32)
        for ci, cx_rel in enumerate(self._DRAWER_COL_XS):
            cx = int(round(cx_rel * w))
            x1 = max(0, cx - half_pw)
            x2 = min(w, cx + half_pw)
            if x2 <= x1:
                continue
            dark_y = is_dark[y_min:y_max, x1:x2].mean(axis=1)
            white_y = is_white[y_min:y_max, x1:x2].mean(axis=1)
            neut_y = is_neutral[y_min:y_max, x1:x2].mean(axis=1)
            grad_y = hgrad[y_min:y_max, x1:x2].mean(axis=1)

            d_avg = np.convolve(dark_y, kernel, mode="same")
            w_avg = np.convolve(white_y, kernel, mode="same")
            n_avg = np.convolve(neut_y, kernel, mode="same")
            g_avg = np.convolve(grad_y, kernel, mode="same")

            gap_dark = np.convolve(dark_y, k_gap, mode="same")
            below_dark = np.roll(gap_dark, -gap_shift)
            below_dark[-gap_shift:] = 0.0

            # 真名牌胶囊：核心深灰占比高 + 含白字横向纹理梯度 + 紧贴下方是干净浅灰行间距（排除立绘底座误锁）
            valid = (
                (d_avg >= 0.34)
                & (w_avg >= 0.02)
                & (n_avg >= 0.76)
                & (g_avg >= 2.0)
                & (below_dark <= 0.16)
            )
            col_scores[ci] = np.where(valid, d_avg * np.minimum((g_avg + 4.0) / 22.0, 1.5) * n_avg, 0.0)

        row_profile = col_scores.sum(axis=0)
        min_dist = int(round(h * 0.095))
        peaks: list[int] = []
        prof = row_profile.copy()
        while True:
            idx = int(np.argmax(prof))
            if float(prof[idx]) < 0.06:
                break
            peaks.append(y_min + idx)
            prof[max(0, idx - min_dist):min(len(prof), idx + min_dist + 1)] = 0.0
        peaks.sort()

        pills: list[tuple[int, int, int, int]] = []
        crop_half_w = max(18, int(round(w * 0.035)))
        crop_half_h = max(7, int(round(h * 0.012)))
        for py_center in peaks:
            local_i = py_center - y_min
            lo = max(0, local_i - 4)
            hi = min(col_scores.shape[1], local_i + 5)
            for ci, cx_rel in enumerate(self._DRAWER_COL_XS):
                cx = int(round(cx_rel * w))
                best_local = int(np.argmax(col_scores[ci, lo:hi])) + lo
                if col_scores[ci, best_local] < 0.03:
                    continue
                cy = y_min + best_local
                x1 = max(0, cx - crop_half_w)
                x2 = min(w, cx + crop_half_w)
                y1 = max(0, cy - crop_half_h)
                y2 = min(h, cy + crop_half_h)
                if x2 > x1 + 8 and y2 > y1 + 4:
                    pills.append((x1, y1, x2 - x1, y2 - y1))
        return pills

    def _extract_clean_pill_crop(self, frame, cx: int, cy: int) -> np.ndarray:
        """从深灰名牌胶囊内部精准裁切纯文字区域并补齐统一深灰底边（严格贴合 rec.onnx 48px 输入，去除立绘底座与圆角白边干扰）。"""
        h, w = frame.shape[:2]
        sw = max(24, int(round(w * 0.039)))
        sh = max(8, int(round(h * 0.015)))
        x0, y0 = max(0, cx - sw), max(0, cy - sh)
        x1, y1 = min(w, cx + sw), min(h, cy + sh)
        patch = frame[y0:y1, x0:x1, :3]
        if patch.size == 0:
            return np.full((48, 96, 3), 76, dtype=np.uint8)

        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        S, V = hsv[:, :, 1], hsv[:, :, 2]

        ph, pw = gray.shape
        mid_x = min(pw - 1, max(0, cx - x0))
        mid_y = min(ph - 1, max(0, cy - y0))

        # 1) 定位胶囊垂直净区间 [ty1, ty2]，避开上方立绘底座边缘
        core_x1 = max(0, mid_x - int(w * 0.020))
        core_x2 = min(pw, mid_x + int(w * 0.020))
        dark_in_core = (
            (S[:, core_x1:core_x2] <= 60)
            & (V[:, core_x1:core_x2] >= 30)
            & (V[:, core_x1:core_x2] <= 165)
        ).mean(axis=1)
        y_lo, y_hi = max(0, mid_y - 3), min(ph, mid_y + 4)
        best_y = int(np.argmax(dark_in_core[y_lo:y_hi])) + y_lo
        ty1 = best_y
        while ty1 > 0 and dark_in_core[ty1 - 1] >= 0.35:
            ty1 -= 1
        ty2 = best_y
        while ty2 + 1 < ph and dark_in_core[ty2 + 1] >= 0.35:
            ty2 += 1
        max_pill_h = max(8, int(round(h * 0.020)))
        if ty2 - ty1 + 1 > max_pill_h:
            ty1 = ty2 - max_pill_h + 1

        # 2) 用整条垂直带（内缩前）确定胶囊水平范围：胶囊内每列上下边距必含深灰像素，胶囊外则全为浅灰底
        full_v = V[ty1:ty2 + 1, :]
        full_s = S[ty1:ty2 + 1, :]
        col_is_pill = (full_v.min(axis=0) <= 152) & (np.median(full_s, axis=0) <= 60)
        tx1 = mid_x
        while tx1 > 0 and col_is_pill[tx1 - 1]:
            tx1 -= 1
        tx2 = mid_x
        while tx2 + 1 < pw and col_is_pill[tx2 + 1]:
            tx2 += 1

        # 1080p 及以上内缩 1px，剥离上下抗锯齿边与底座接缝
        if ty2 - ty1 >= 10:
            ty1 += 1
            ty2 -= 1

        # 内缩切掉左右圆角弧边，防止被误读成括号或杂字符
        cap_trim = max(2, int(round(w * 0.0022)))
        if tx2 - tx1 > cap_trim * 2 + 10:
            tx1 += cap_trim
            tx2 -= cap_trim

        # 3) 贴紧白色字迹左右边界，外侧统一用胶囊纯色深灰补边
        inner_g = gray[ty1:ty2 + 1, tx1:tx2 + 1]
        if inner_g.size > 0:
            bg_val = int(np.percentile(inner_g, 20))
            text_cols = np.where(inner_g.max(axis=0) >= max(bg_val + 42, 142))[0]
            if len(text_cols) >= 3:
                pad_x = max(1, int(round(w * 0.0015)))
                lx1 = max(0, int(text_cols[0]) - pad_x)
                lx2 = min(inner_g.shape[1] - 1, int(text_cols[-1]) + pad_x)
                tx1, tx2 = tx1 + lx1, tx1 + lx2

        clean = patch[ty1:ty2 + 1, tx1:tx2 + 1]
        if clean.shape[0] < 4 or clean.shape[1] < 6:
            clean = patch

        bg_color = tuple(int(v) for v in np.percentile(clean.reshape(-1, 3), 18, axis=0))
        scale = max(1.0, 34.0 / max(clean.shape[0], 1))
        up = cv2.resize(clean, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        return cv2.copyMakeBorder(up, 7, 7, 14, 14, cv2.BORDER_CONSTANT, value=bg_color)

    def _ocr_drawer_name_pills(self, frame):
        """对左侧奇波抽屉做名牌胶囊内部精裁 + 批量定向 OCR，避免整图 det 漏框与圆角/立绘底座干扰。"""
        pills = self._detect_drawer_name_pills(frame)
        if len(pills) < 2:
            return []

        raw_crops: list[np.ndarray] = [
            self._extract_clean_pill_crop(frame, px + pw // 2, py + ph // 2)
            for px, py, pw, ph in pills
        ]

        results: list[AbyssKiboFarmTask._PillOcrBox] = []

        # 优先路径：直接批量调用 onnxocr 的 text_recognizer（跳过易漏框的 det，速度更快且召回接近 100%）
        ocr_lib = None
        try:
            if hasattr(self, "executor") and self.executor is not None:
                ocr_lib = self.executor.ocr_lib("default")
        except Exception:
            ocr_lib = None

        text_recognizer = getattr(ocr_lib, "text_recognizer", None) if ocr_lib is not None else None
        if callable(text_recognizer):
            try:
                rec_out = text_recognizer(raw_crops)
                rec_list = rec_out[0] if isinstance(rec_out, tuple) else rec_out

                # 对少量低置信度胶囊补做一次白底黑字反色增强识别，兜底复杂汉字/浊音假名
                retry_indices: list[int] = []
                retry_crops: list[np.ndarray] = []
                for idx, (txt, sc) in enumerate(rec_list):
                    if not txt or float(sc) < 0.80:
                        gray = cv2.cvtColor(raw_crops[idx], cv2.COLOR_BGR2GRAY)
                        inv = 255 - gray
                        lo_p, hi_p = np.percentile(inv, [5, 78])
                        if hi_p > lo_p + 10:
                            inv = np.clip((inv.astype(np.float32) - lo_p) * (255.0 / (hi_p - lo_p)), 0, 255).astype(np.uint8)
                        inv = cv2.copyMakeBorder(inv, 4, 4, 10, 10, cv2.BORDER_CONSTANT, value=255)
                        retry_indices.append(idx)
                        retry_crops.append(cv2.cvtColor(inv, cv2.COLOR_GRAY2BGR))

                retry_map: dict[int, tuple[str, float]] = {}
                if retry_crops:
                    r_out = text_recognizer(retry_crops)
                    r_list = r_out[0] if isinstance(r_out, tuple) else r_out
                    for idx, item in zip(retry_indices, r_list):
                        retry_map[idx] = (str(item[0] or "").strip(), float(item[1] or 0.0))

                for idx, ((px, py, pw, ph), (txt, sc)) in enumerate(zip(pills, rec_list)):
                    t1, s1 = str(txt or "").strip(), float(sc or 0.0)
                    t2, s2 = retry_map.get(idx, ("", 0.0))
                    if t1 and s1 >= 0.25:
                        results.append(self._PillOcrBox(px, py, pw, ph, t1, s1))
                    if t2 and s2 >= 0.35 and normalize_kibo_name(t2) != normalize_kibo_name(t1):
                        results.append(self._PillOcrBox(px, py, pw, ph, t2, s2))

                if results:
                    return results
            except Exception as e:
                self.log_info(f"[提示] 名牌定向批量识别回退至标准 OCR: {e}")

        # 通用兼容路径（非 onnxocr 后端）：将干净的名牌胶囊竖向拼在纯色画布上再走 self.ocr
        try:
            max_cw = max(c.shape[1] for c in raw_crops)
            slot_h = 74
            canvas = np.full((slot_h * len(raw_crops) + 20, max_cw + 40, 3), 224, dtype=np.uint8)
            for idx, crop in enumerate(raw_crops):
                ch, cw = crop.shape[:2]
                y0 = 10 + idx * slot_h + max(0, (slot_h - ch) // 2)
                x0 = 20
                canvas[y0:y0 + ch, x0:x0 + cw] = crop
            strip_boxes = self.ocr(0.0, 0.0, 1.0, 1.0, frame=canvas, threshold=0.25)
            for b in strip_boxes:
                txt = (b.name or "").strip()
                if not txt:
                    continue
                idx = int((b.y + b.height * 0.5 - 10) // slot_h)
                if 0 <= idx < len(pills):
                    px, py, pw, ph = pills[idx]
                    results.append(self._PillOcrBox(px, py, pw, ph, txt, float(getattr(b, "confidence", 0.8))))
            if results:
                return results
        except Exception:
            pass

        return []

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
        catalog_assist = bool(getattr(self, "_cfg_catalog_assist", True))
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
                        # 内置图鉴辅助：先用名字把候选收窄到同属性条目；粘连宽框不收窄，避免漏掉框内另一只
                        narrowed: set[str] | None = None
                        if catalog_assist and self.catalog.available and not is_wide_merged:
                            guesses = [
                                info.no
                                for info, guess_score in self.catalog.find_by_ocr(text, element, 3)
                                if guess_score >= 0.66
                            ]
                            if guesses:
                                narrowed = set(guesses)
                        for entry in remaining_by_no.values():
                            if entry.no in failed_nos_this_pass:
                                continue
                            if narrowed is not None and entry.no not in narrowed:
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
                            elif score >= 0.55:
                                prev_nm = near_misses.get(entry.no)
                                if prev_nm is None or score > prev_nm[1]:
                                    near_misses[entry.no] = (text, score)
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
                self.scroll_relative(0.22, 0.52, -3)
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

        if completed_all_houses and saw_valid_labels >= 3 and remaining_by_no:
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
        self._cfg_catalog_assist = bool(self.config.get("使用内置图鉴辅助匹配", True))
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
        beep_enabled = bool(self.config.get("完成后提示音", True))

        self._warn_if_auto_combat_enabled()
        watchdog = TaskWatchdog(self, stall_timeout=stall_timeout, max_consecutive_failures=3)
        started_at = self.active_time()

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
            summary = store.summary(self.catalog, max_target=max_target, elements=filter_elements)
            pending = store.get_pending(max_target=max_target, elements=filter_elements)
            if summary["locked"]:
                self.log_info(f"台账中未解锁剪影 {summary['locked']} 只，已跳过（不参与换队）")
            if summary["star_reward_known"]:
                self.log_info(
                    f"星结奖励剩余可领 {summary['star_reward_total']} 次"
                    f"（已识别 {summary['star_reward_known']} 只，未知/不适用 "
                    f"{max(0, summary['unlocked'] - summary['star_reward_known'])} 只）"
                )
            if not pending:
                self.log_info(
                    f"[终止] 本地清单中没有符合条件（目标 <= {max_target} 次）的待刷奇波。"
                    f"请先打开图鉴运行「图鉴扫描待刷奇波」！（清单文件: {store.path}）"
                    f"若刚解锁了新奇波，请重扫图鉴刷新档案。"
                )
                self.info_set("当前状态", "待刷清单为空")
                beep_notify(beep_enabled, alert=True)
                return

            self.log_info(
                f"启动全自动换队连刷（国/日服通用）：待刷 {len(pending)} 只，每批 {target_rounds} 轮，"
                f"属性过滤={filter_elements or '全部'}，内置图鉴辅助={getattr(self, '_cfg_catalog_assist', True)}，"
                f"熔断超时={stall_timeout:.0f}s"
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
            beep_notify(beep_enabled, alert=False)
        except WatchdogTimeoutError as exc:
            self.info_set("当前状态", "异常超时已熔断停机")
            self.log_info(f"[熔断停机] {exc}")
            beep_notify(beep_enabled, alert=True)
