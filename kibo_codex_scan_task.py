from __future__ import annotations

import ctypes
import re

import cv2
import numpy as np
import win32gui

try:
    from .kibo_lib.human import (
        TaskWatchdog,
        WatchdogTimeoutError,
        beep_notify,
        human_click,
        human_sleep,
    )
    from .kibo_lib.store import (
        ALL_ELEMENTS,
        KiboFarmStore,
        element_matches_text,
        normalize_kibo_no,
        parse_element_list,
    )
except ImportError:
    from kibo_lib.human import (
        TaskWatchdog,
        WatchdogTimeoutError,
        beep_notify,
        human_click,
        human_sleep,
    )
    from kibo_lib.store import (
        ALL_ELEMENTS,
        KiboFarmStore,
        element_matches_text,
        normalize_kibo_no,
        parse_element_list,
    )

from src.core.base_game_task import BaseGameTask
from src.icons import Icons
from src.image.stability import hamming_distance, perceptual_hash
from src.interaction.mouse import active_and_send_mouse_delta, click_down, click_up, smooth_drag


class KiboCodexScanTask(BaseGameTask):
    """扫描星临图志 / キボ図鑑（中/日服通用），记录奇波主动技能任务进度并生成待刷清单。"""

    # 需在星临图志 / キボ図鑑界面直接启动，关闭新版 ok-ap 启动前自动按 ESC 返回大世界的行为
    ensure_main_on_start = False

    # 总览页 3x7 网格中心坐标（用于从总览页自动点进第一只已解锁奇波）
    _GRID_COLS = (0.118, 0.244, 0.371, 0.498, 0.625, 0.751, 0.878)
    _GRID_ROWS = (0.255, 0.505, 0.760)

    _NO_PREFIX_RE = re.compile(r"N[O0Q]\.?\s*0*(\d+)\s*([A-Za-z]?)\s*(.*)", re.IGNORECASE)
    _ROLE_SUFFIX_RE = re.compile(
        r"\s*(?:攻撃|攻擊|攻击|支援|辅助|輔助|防御|防禦|バランス|均衡|強攻|强攻|破撃|破击|回復|治疗|治療)+$"
    )
    _PROGRESS_RE = re.compile(r"(\d+)\s*/\s*(\d+)")
    _TIMES_RE = re.compile(r"(\d+)\s*[回次]")
    # 同时支持日服「XXXのアクティブスキル」与国服「累计释放XXX主动战斗技能」
    _JP_SKILL_NAME_RE = re.compile(r"(.+?)のアクティ.?スキル")
    _CN_SKILL_NAME_RE = re.compile(r"(?:累计)?释放(.+?)主动(?:战斗)?技能")
    _SKILL_KEYWORD_RE = re.compile(r"アクティ|スキル|発動|主动|战斗技能|释放", re.IGNORECASE)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "图鉴扫描待刷奇波"
        self.icon = Icons.Task
        self.description = (
            "支持国服（星临图志）与日服（キボ図鑑）：手动打开图鉴总览页或详情页后启动，"
            "按属性自动遍历全部已解锁奇波，读取主动技能生态任务进度并写入 user_data/kibo_farm_state.json，"
            "内置拟人随机偏移与超时安全熔断。"
        )
        self.default_config.update({
            "扫描属性列表": ",".join(ALL_ELEMENTS),
            "统计目标上限(次)": 25,
            "切换奇波等待(秒)": 0.55,
            "横栏拖动距离(比例)": 0.26,
            "无进展超时熔断(秒)": 45,
            "重置旧的已刷标记": False,
            "完成后提示音": True,
        })
        self.config_description.update({
            "扫描属性列表": "要扫描的主属性列表（逗号分隔，中/日文均可，如 火属性,风属性）。",
            "统计目标上限(次)": "汇总日志时统计「主动技能目标 <= 此值」的待刷奇波数量（扫描本身记录全部奇波）。",
            "切换奇波等待(秒)": "点击下一张奇波卡后等待模型与生态记录刷新的基础时间（带随机抖动）。",
            "横栏拖动距离(比例)": "底部横栏单次向左拖动幅度（0.26 约移动 3 张卡，留足重叠防止漏点）。",
            "无进展超时熔断(秒)": "若遇到异常弹窗/卡死导致超过此时长没有任何新进展，自动停机释放鼠标。",
            "重置旧的已刷标记": "开启时会清空本地所有旧的已刷记录；即使关闭，图鉴若明确扫到某只仍未完成（如 0/3、24/25）也会自动纠正为待刷。",
            "完成后提示音": "扫描完成或异常熔断时播放提示音。",
        })

    # ── 视觉区域与页面识别辅助 ───────────────────────────
    def _crop_rel(self, frame, x1: float, y1: float, x2: float, y2: float) -> np.ndarray:
        h, w = frame.shape[:2]
        return frame[
            max(0, round(y1 * h)):min(h, round(y2 * h)),
            max(0, round(x1 * w)):min(w, round(x2 * w)),
            :3,
        ]

    def _is_detail_page(self, frame) -> bool:
        if frame is None:
            return False
        top_boxes = self.ocr(0.35, 0.04, 0.65, 0.12, frame=frame, threshold=0.30)
        if any(b.name and any(k in b.name for k in ("情報", "生息地", "信息", "栖息地", "详情")) for b in top_boxes):
            return True
        right_boxes = self.ocr(0.68, 0.35, 0.80, 0.42, frame=frame, threshold=0.30)
        return any(b.name and ("生態" in b.name or "生态" in b.name) for b in right_boxes)

    def _is_overview_page(self, frame) -> bool:
        if frame is None:
            return False
        top_boxes = self.ocr(0.03, 0.03, 0.18, 0.10, frame=frame, threshold=0.30)
        if any(b.name and ("キボ図鑑" in b.name or "星临图志" in b.name or "图志" in b.name) for b in top_boxes):
            return not self._is_detail_page(frame)
        boxes = self.ocr(0.08, 0.89, 0.28, 0.96, frame=frame, threshold=0.30)
        return any(b.name and any(k in b.name for k in ("ボーナス", "加成", "奖励")) for b in boxes)

    def _is_filter_modal_open(self, frame) -> bool:
        if frame is None:
            return False
        boxes = self.ocr(0.12, 0.21, 0.42, 0.36, frame=frame, threshold=0.30)
        return any(
            b.name and any(k in b.name for k in ("フィルター", "メイン属性", "筛选", "主元素", "主属性"))
            for b in boxes
        )

    def _has_unlocked_badge(self, frame, cx: float, top_y: float, half_w: float = 0.038, badge_h: float = 0.042) -> bool:
        """已解锁奇波卡片右上角有青蓝色徽章，未解锁灰剪影无徽章。"""
        patch = self._crop_rel(frame, cx + half_w * 0.25, top_y, cx + half_w * 1.15, top_y + badge_h)
        if patch.size == 0:
            return False
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        cyan = cv2.inRange(hsv, (80, 70, 120), (118, 255, 255))
        return float(np.count_nonzero(cyan)) / cyan.size >= 0.08

    def _has_colored_card_body(self, frame, cx: float, y1: float = 0.855, y2: float = 0.935, hw: float = 0.024) -> bool:
        """检测奇波卡片中下部是否具有彩色奇波/棕色木底座（未解锁黑色剪影饱和度极低 <=0.13）。"""
        patch = self._crop_rel(frame, cx - hw, y1, cx + hw, y2)
        if patch.size == 0:
            return False
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        colored = (hsv[:, :, 1] >= 45) & (hsv[:, :, 2] >= 55)
        return float(np.mean(colored)) >= 0.20

    def _is_strip_right_empty(self, frame) -> bool:
        """检测底部横栏右侧可视区 (0.785..0.828) 是否已露出模糊空背景（有卡片 Canny 边缘 ~0.18，空背景 ~0.00）。"""
        patch = self._crop_rel(frame, 0.785, 0.822, 0.828, 0.942)
        if patch.size == 0:
            return False
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        edge_ratio = float(np.mean(cv2.Canny(gray, 60, 150) > 0))
        return edge_ratio < 0.025

    def _detect_right_edge_partial_card(
        self,
        frame,
        strip_slots: list[tuple[float, str, object]],
    ) -> tuple[float, object] | None:
        """检测物理触底回弹后卡在最右边缘半截露出的已解锁卡片（其右上青蓝徽章被裁切在 0.830 外，但左侧彩体可见可点）。"""
        if frame is None or not strip_slots:
            return None
        last_cx = max(cx for cx, _, _ in strip_slots)
        est_cx = last_cx + 0.086
        x1 = max(0.765, est_cx - 0.030)
        x2 = min(0.828, est_cx + 0.030)
        if x2 - x1 < 0.016:
            return None
        patch = self._crop_rel(frame, x1, 0.848, x2, 0.942)
        if patch.size == 0:
            return None
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        sat_ratio = float(np.mean((hsv[:, :, 1] >= 45) & (hsv[:, :, 2] >= 55)))
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        edge_ratio = float(np.mean(cv2.Canny(gray, 40, 110) > 0))
        if sat_ratio >= 0.20 and edge_ratio >= 0.08:
            return (x1 + x2) * 0.5, perceptual_hash(patch)
        return None

    # ── 图鉴属性筛选（中/日服双兼容）─────────────────────
    def _select_codex_element(self, element: str, watchdog: TaskWatchdog) -> bool:
        """在图鉴总览页或详情页打开筛选弹窗，选中目标属性并确认（确认关闭防漏点）。"""
        self.info_set("当前状态", f"筛选图鉴：{element}")
        opened = False
        for _ in range(3):
            watchdog.check(f"打开图鉴筛选弹窗({element})")
            frame = self.next_frame()
            if self._is_filter_modal_open(frame):
                opened = True
                break
            if self._is_detail_page(frame):
                human_click(self, 0.133, 0.885, jitter_rel=0.004, after_sleep=0.45)
            else:
                human_click(self, 0.082, 0.936, jitter_rel=0.004, after_sleep=0.45)
            if self._is_filter_modal_open(self.next_frame()):
                opened = True
                break
            human_sleep(self, 0.25)

        if not opened:
            self.log_info(f"[错误] 无法打开图鉴筛选弹窗（当前属性: {element}）")
            watchdog.record_failure(f"打不开图鉴筛选弹窗({element})")
            return False

        # 点击「重置筛选 / リセット」
        frame = self.next_frame()
        reset_boxes = self.ocr(0.50, 0.77, 0.68, 0.86, frame=frame, threshold=0.30)
        reset_btn = next((b for b in reset_boxes if b.name and ("リセット" in b.name or "重置" in b.name)), None)
        if reset_btn is not None:
            human_click(self, reset_btn, after_sleep=0.25)
        else:
            human_click(self, 0.596, 0.815, jitter_rel=0.008, after_sleep=0.25)

        # 查找并点击目标属性（自动兼容简中与日文属性名）
        frame = self.next_frame()
        elem_boxes = self.ocr(0.22, 0.31, 0.78, 0.69, frame=frame, threshold=0.30)
        target_box = next((b for b in elem_boxes if b.name and element_matches_text(element, b.name)), None)
        if target_box is None:
            self.log_info(f"[警告] 图鉴筛选页未找到「{element}」，OCR 文本: {[b.name for b in elem_boxes]}")
            human_click(self, 0.875, 0.255, jitter_rel=0.004, after_sleep=0.30)
            watchdog.record_failure(f"图鉴筛选未找到{element}")
            return False

        human_click(self, target_box, after_sleep=0.28)

        # 点击「确认 / 確認」并校验弹窗确实关闭
        for try_idx in range(3):
            watchdog.check(f"确认图鉴筛选({element})")
            frame = self.next_frame()
            if not self._is_filter_modal_open(frame):
                return True
            confirm_boxes = self.ocr(0.65, 0.77, 0.85, 0.86, frame=frame, threshold=0.22, target_height=1440)
            confirm_btn = next((b for b in confirm_boxes if b.name and ("確認" in b.name or "确认" in b.name)), None)
            if confirm_btn is not None:
                human_click(self, confirm_btn, after_sleep=0.55)
            else:
                human_click(self, 0.746, 0.815, jitter_rel=0.008, after_sleep=0.55)
            if not self._is_filter_modal_open(self.next_frame()):
                return True
            self.log_info(f"第 {try_idx + 1} 次点击图鉴筛选确认后弹窗仍开着，补点一次")

        watchdog.record_failure(f"图鉴筛选弹窗未关闭({element})")
        return False

    def _ensure_in_detail_page(self) -> bool:
        """若当前停留在总览网格页，自动点击第一张已解锁卡片进入详情页。"""
        frame = self.next_frame()
        if self._is_detail_page(frame):
            return True

        for r_y in self._GRID_ROWS:
            for c_x in self._GRID_COLS:
                if self._has_unlocked_badge(frame, c_x, r_y - 0.10, half_w=0.048, badge_h=0.050):
                    human_click(self, c_x, r_y, jitter_rel=0.008, after_sleep=0.60)
                    if self._is_detail_page(self.next_frame()):
                        return True
        human_click(self, self._GRID_COLS[0], self._GRID_ROWS[0], jitter_rel=0.008, after_sleep=0.60)
        return self._is_detail_page(self.next_frame())

    # ── 读取当前详情页奇波信息 ───────────────────────────
    def _clean_kibo_name(self, name: str) -> str:
        return self._ROLE_SUFFIX_RE.sub("", str(name or "").strip()).strip()

    def _read_current_header(self, frame) -> tuple[str, str, str]:
        """读取详情页左上角第一行 NO.XX、奇波名及原始文本（裁掉下方 支援/辅助/攻撃 标签）。"""
        boxes = self.ocr(0.035, 0.205, 0.340, 0.256, frame=frame, threshold=0.20)
        if not boxes:
            return "", "", ""
        ordered = sorted(boxes, key=lambda b: b.x)
        merged = " ".join((b.name or "").strip() for b in ordered if (b.name or "").strip())
        m = self._NO_PREFIX_RE.search(merged)
        if not m:
            return "", self._clean_kibo_name(merged), merged
        no = f"NO.{int(m.group(1))}{m.group(2).upper()}"
        name = self._clean_kibo_name(m.group(3))
        return no, name, merged

    def _card_right_is_golden(self, frame, y1: float, y2: float) -> bool:
        """检测生态记录任务卡片右半区是否为全满暖黄色（已完成状态）。"""
        patch = self._crop_rel(frame, 0.855, y1 + 0.014, 0.918, y2 - 0.014)
        if patch.size == 0:
            return False
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        warm = cv2.inRange(hsv, (10, 28, 175), (38, 255, 255))
        return float(np.count_nonzero(warm)) / warm.size >= 0.38

    def _extract_name_from_task(self, raw_text: str) -> str:
        compact = raw_text.replace(" ", "")
        for regex in (self._CN_SKILL_NAME_RE, self._JP_SKILL_NAME_RE):
            m = regex.search(compact)
            if m:
                return self._clean_kibo_name(m.group(1))
        return ""

    def _read_skill_task(self, frame) -> tuple[bool, int, int, bool, str, str]:
        """读取右侧生态记录中的主动技能释放任务（同时兼容国服与日服文案）。

        返回: (found, current, target, done, fallback_name, raw_text)
        """
        card_bands = (
            (0.405, 0.495),
            (0.495, 0.583),
            (0.583, 0.672),
        )
        for y1, y2 in card_bands:
            boxes = self.ocr(0.742, y1, 0.928, y2, frame=frame, threshold=0.28)
            if not boxes:
                continue
            raw_text = " ".join((b.name or "").strip() for b in sorted(boxes, key=lambda b: (b.y, b.x)))
            if not self._SKILL_KEYWORD_RE.search(raw_text):
                continue

            fallback_name = self._extract_name_from_task(raw_text)
            pm = self._PROGRESS_RE.search(raw_text)
            tm = self._TIMES_RE.search(raw_text)
            golden = self._card_right_is_golden(frame, y1, y2)

            if pm:
                cur = int(pm.group(1))
                tgt = int(pm.group(2))
                return True, cur, tgt, cur >= tgt, fallback_name, raw_text

            if tm:
                tgt = int(tm.group(1))
                return True, tgt, tgt, True, fallback_name, raw_text

            return True, 0, 0, golden, fallback_name, raw_text

        return False, 0, 0, False, "", ""

    # ── 详情页底部横栏物理找卡与零惯性拖动 ───────────────
    def _detect_unlocked_card_centers(self, frame) -> list[float]:
        """通过右上角青蓝徽章连通域定位所有完整已解锁卡片中心 X，不依赖 OCR 彻底避免漏卡。"""
        h, w = frame.shape[:2]
        band = self._crop_rel(frame, 0.18, 0.812, 0.855, 0.858)
        if band.size == 0:
            return []
        hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
        cyan = cv2.inRange(hsv, (80, 70, 120), (118, 255, 255))
        cyan = cv2.morphologyEx(cyan, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        num, _, stats, centroids = cv2.connectedComponentsWithStats(cyan)
        min_area = max(25, int(60 * (w / 1024.0) * (h / 576.0)))
        centers: list[float] = []
        for i in range(1, num):
            if stats[i][4] < min_area:
                continue
            bx = (centroids[i][0] + 0.18 * w) / w
            cx = bx - 0.027
            if 0.195 <= cx <= 0.828 and self._has_colored_card_body(frame, cx):
                centers.append(cx)
        centers.sort()
        deduped: list[float] = []
        for cx in centers:
            if not deduped or cx - deduped[-1] >= 0.045:
                deduped.append(cx)
        return deduped

    def _card_body_hash(self, frame, cx: float):
        crop = self._crop_rel(frame, cx - 0.030, 0.848, cx + 0.030, 0.942)
        return perceptual_hash(crop)

    def _read_strip_slots(self, frame) -> list[tuple[float, str, object]]:
        card_cxs = self._detect_unlocked_card_centers(frame)
        if not card_cxs:
            return []

        boxes = self.ocr(0.172, 0.810, 0.858, 0.858, frame=frame, threshold=0.22)
        h, w = frame.shape[:2]
        cx_to_no: dict[int, str] = {}
        for box in sorted(boxes, key=lambda b: b.x):
            if (box.x + box.width) / w >= 0.852:
                continue
            no = normalize_kibo_no(box.name or "")
            if not no:
                continue
            est_cx = box.x / w + 0.033
            best_i = min(range(len(card_cxs)), key=lambda i: abs(card_cxs[i] - est_cx))
            if abs(card_cxs[best_i] - est_cx) <= 0.035:
                cx_to_no[best_i] = no

        return [
            (cx, cx_to_no.get(i, ""), self._card_body_hash(frame, cx))
            for i, cx in enumerate(card_cxs)
        ]

    def _strip_visual(self, frame) -> np.ndarray:
        crop = self._crop_rel(frame, 0.19, 0.82, 0.84, 0.94)
        return cv2.resize(crop, (160, 40)).astype(np.float32) if crop.size > 0 else np.zeros((40, 160, 3), dtype=np.float32)

    def _drag_strip_left(self, span: float = 0.26, y: float = 0.89, duration: float = 0.52) -> tuple[bool, bool]:
        """温和向左拖动底部奇波栏，终点 ±1px 低速微移消除惯性；松手前多做一次视觉识别判断是否拉出右侧空白（物理触底）。

        返回: (drag_ok, hit_elastic_end)
        """
        hwnd = self.get_game_hwnd()
        if not hwnd or not active_and_send_mouse_delta(hwnd, only_activate=True):
            return False, False
        span = max(0.15, min(0.55, float(span)))
        from_x = min(0.75, 0.50 + span * 0.5)
        to_x = max(0.20, 0.50 - span * 0.5)
        w, h = self.width, self.height
        start = (round(from_x * w), round(y * h))
        end = (round(to_x * w), round(y * h))
        hit_elastic_end = False
        click_down(hwnd, *start)
        try:
            human_sleep(self, 0.08)
            smooth_drag(hwnd, start, end, duration=duration)
            ex, ey = win32gui.ClientToScreen(hwnd, end)
            for dx in (-1, 0, -1, 0):
                ctypes.windll.user32.SetCursorPos(ex + dx, ey)
                self.sleep(0.06)
            # 在松手回弹前于最左端同步视觉采样：若右侧已露出空白背景，说明物理到达列表最末端
            held_frame = self.next_frame()
            hit_elastic_end = self._is_strip_right_empty(held_frame)
        finally:
            click_up(hwnd)
        human_sleep(self, 0.45)
        return True, hit_elastic_end

    def _scroll_strip_next(
        self,
        before_frame,
        before_nos: tuple[str, ...],
        span: float,
    ) -> tuple[bool, bool, object, list[tuple[float, str, object]]]:
        if self._is_strip_right_empty(before_frame):
            return False, True, before_frame, []

        before_vis = self._strip_visual(before_frame)
        drag_ok, hit_elastic_end = self._drag_strip_left(span=span, y=0.89, duration=0.52)
        after_frame = self.next_frame()
        if not drag_ok:
            return False, hit_elastic_end, after_frame, []
        after_vis = self._strip_visual(after_frame)
        strip_diff = float(np.mean(np.abs(after_vis - before_vis)))
        after_slots = self._read_strip_slots(after_frame)
        after_nos = tuple(no for _, no, _ in after_slots)
        # 用像素差(>=2.2)或编号变化判断是否挪动，彻底解决末尾只剩最后 1 张卡时 8x8 pHash 误判“未动”
        moved = (strip_diff >= 2.2) or (after_nos != before_nos)
        return moved, hit_elastic_end, after_frame, after_slots

    def _wait_detail_switched(
        self,
        prev_no: str,
        prev_header_raw: str,
        prev_task_name: str,
        expected_no: str,
        timeout: float = 2.0,
    ) -> bool:
        for frame in self.loop(time_out=timeout, raise_if_time_out=False):
            no, _, raw = self._read_current_header(frame)
            if no and (no == expected_no or (prev_no and no != prev_no)):
                human_sleep(self, 0.22)
                return True
            if raw and prev_header_raw and raw != prev_header_raw:
                human_sleep(self, 0.22)
                return True
            found, _, _, _, task_name, _ = self._read_skill_task(frame)
            if found and task_name and prev_task_name and task_name != prev_task_name:
                human_sleep(self, 0.20)
                return True
            self.sleep(0.10)
        return False

    # ── 扫描单个属性 ─────────────────────────────────────
    def _scan_element(
        self,
        element: str,
        store: KiboFarmStore,
        preserve_farmed: bool,
        switch_wait: float,
        drag_span: float,
        watchdog: TaskWatchdog,
    ) -> int:
        if not self._select_codex_element(element, watchdog):
            return 0
        if not self._ensure_in_detail_page():
            self.log_info(f"[跳过] {element} 下没有可进入的已解锁奇波")
            return 0

        human_sleep(self, 0.35)
        visited: set[str] = set()
        visited_card_hashes: list[object] = []
        failed_retries: dict[str, int] = {}
        scanned_count = 0
        stall_scrolls = 0

        def is_card_visited(no: str, card_hash) -> bool:
            if no and no in visited:
                return True
            if not no and any(hamming_distance(card_hash, h) <= 4 for h in visited_card_hashes):
                return True
            return False

        def record_current(fallback_no: str = "", card_hash=None) -> tuple[str, str, str]:
            nonlocal scanned_count
            frame = self.next_frame()
            no, header_name, header_raw = self._read_current_header(frame)
            found, cur, tgt, done, task_kibo_name, raw_text = self._read_skill_task(frame)
            actual_no = no or fallback_no
            if card_hash is not None:
                visited_card_hashes.append(card_hash)
            if not actual_no:
                self.log_info(f"[跳过] 未识别到编号，左上角原文: {header_raw!r}")
                return "", header_raw, task_kibo_name

            if actual_no in visited:
                if fallback_no:
                    visited.add(fallback_no)
                return actual_no, header_raw, task_kibo_name

            visited.add(actual_no)
            if fallback_no:
                visited.add(fallback_no)

            final_name = self._clean_kibo_name(task_kibo_name) or header_name
            if not final_name:
                self.log_info(f"[跳过] {actual_no} 未识别到名称（左上角原文: {header_raw!r}）")
                return actual_no, header_raw, task_kibo_name
            if not found:
                self.log_info(f"[跳过] {actual_no} {final_name} 未找到主动技能生态任务")
                return actual_no, header_raw, task_kibo_name

            entry = store.upsert_scan(
                no=actual_no,
                name=final_name,
                element=element,
                skill_current=cur,
                skill_target=tgt,
                skill_done=done,
                raw_task_text=raw_text,
                preserve_farmed=preserve_farmed,
            )
            scanned_count += 1
            watchdog.beat()
            status = "已完成" if entry.skill_done else f"未完成 {entry.skill_current}/{entry.skill_target}"
            self.log_info(f"[{element}] {entry.no} {entry.name} -> {status}")
            self.info_set("当前扫描", f"{element} {entry.no} {entry.name}")
            self.info_set("累计扫描奇波", len(store.entries))
            return actual_no, header_raw, task_kibo_name

        current_no, current_raw, current_task_name = record_current()
        init_slots = self._read_strip_slots(self.next_frame())
        if init_slots:
            visited_card_hashes.append(init_slots[0][2])
        no_new_record_scrolls = 0
        reached_elastic_end = False
        checked_partial_right = False

        def try_click_partial_right(check_frame, cur_slots) -> bool:
            nonlocal current_no, current_raw, current_task_name, checked_partial_right
            if checked_partial_right:
                return False
            partial = self._detect_right_edge_partial_card(check_frame, cur_slots)
            if partial is None:
                return False
            checked_partial_right = True
            px, phash = partial
            if is_card_visited("", phash):
                return False
            self.log_info(f"[{element}] 触底复检发现最右边缘半截卡片 (x={px:.3f})，补点读取")
            human_click(self, px, 0.892, jitter_rel=0.004, after_sleep=switch_wait)
            switched = self._wait_detail_switched(
                prev_no=current_no,
                prev_header_raw=current_raw,
                prev_task_name=current_task_name,
                expected_no="",
                timeout=2.0,
            )
            if switched:
                current_no, current_raw, current_task_name = record_current(card_hash=phash)
                return True
            return False

        while True:
            watchdog.check(f"扫描 {element} 底部横栏")
            frame = self.next_frame()
            strip_slots = self._read_strip_slots(frame)
            next_target = next(
                ((cx, no, chash) for cx, no, chash in strip_slots if not is_card_visited(no, chash)),
                None,
            )
            if next_target is not None:
                stall_scrolls = 0
                card_cx, target_no, card_hash = next_target
                retry_key = target_no or f"x={card_cx:.3f}"
                before_scanned = scanned_count
                human_click(self, card_cx, 0.892, jitter_rel=0.007, after_sleep=switch_wait)
                switched = self._wait_detail_switched(
                    prev_no=current_no,
                    prev_header_raw=current_raw,
                    prev_task_name=current_task_name,
                    expected_no=target_no,
                    timeout=2.0,
                )

                if switched:
                    current_no, current_raw, current_task_name = record_current(
                        fallback_no=target_no,
                        card_hash=card_hash,
                    )
                    if scanned_count > before_scanned:
                        no_new_record_scrolls = 0
                else:
                    tries = failed_retries.get(retry_key, 0) + 1
                    failed_retries[retry_key] = tries
                    if tries >= 2:
                        _, _, debug_raw = self._read_current_header(self.next_frame())
                        self.log_info(f"[跳过] 多次点击 {retry_key} 未切换（当前左上角: {debug_raw!r}），已跳过")
                        if target_no:
                            visited.add(target_no)
                        visited_card_hashes.append(card_hash)
                    else:
                        self.log_info(f"[重试] 点击 {retry_key} (x={card_cx:.3f}) 未切换，补点一次")
                        human_sleep(self, 0.25)
                continue

            if self._is_strip_right_empty(frame):
                self.log_info(f"[{element}] 右侧已露出空背景，确认到达末尾")
                break

            if reached_elastic_end:
                try_click_partial_right(frame, strip_slots)
                self.log_info(f"[{element}] 左滑松手前已确认右侧空白并复检完末尾卡片，扫描结束")
                break

            before_nos = tuple(no for _, no, _ in strip_slots)
            moved, hit_elastic_end, after_frame, after_slots = self._scroll_strip_next(frame, before_nos, span=drag_span)
            if hit_elastic_end:
                reached_elastic_end = True

            has_unvisited_after = any(not is_card_visited(no, chash) for _, no, chash in after_slots)
            if has_unvisited_after:
                no_new_record_scrolls = 0
                stall_scrolls = 0
                continue

            if reached_elastic_end or not moved:
                try_click_partial_right(after_frame, after_slots)
                if reached_elastic_end:
                    self.log_info(f"[{element}] 左滑松手前已检测到右侧空白并复检完末尾卡片，确认到达末尾")
                break

            no_new_record_scrolls += 1
            if no_new_record_scrolls <= 2 and not self._is_strip_right_empty(after_frame):
                continue

            try_click_partial_right(after_frame, after_slots)
            stall_scrolls += 1
            if stall_scrolls >= 1 or no_new_record_scrolls >= 2:
                break

        store.save()
        return scanned_count

    # ── 主入口 ───────────────────────────────────────────
    def run(self):
        elements = parse_element_list(str(self.config.get("扫描属性列表", "")))
        max_target = max(1, int(self.config.get("统计目标上限(次)", 25)))
        switch_wait = max(0.25, float(self.config.get("切换奇波等待(秒)", 0.55)))
        drag_span = max(0.15, min(0.55, float(self.config.get("横栏拖动距离(比例)", 0.26))))
        stall_timeout = max(15.0, float(self.config.get("无进展超时熔断(秒)", 45)))
        preserve_farmed = not bool(self.config.get("重置旧的已刷标记", False))
        beep_enabled = bool(self.config.get("完成后提示音", True))

        frame = self.next_frame()
        if not (self._is_detail_page(frame) or self._is_overview_page(frame)):
            self.log_info("[终止] 未检测到星临图志 / キボ図鑑页面，请先手动打开图鉴后再启动本任务。")
            self.info_set("当前状态", "未检测到图鉴页")
            beep_notify(beep_enabled, alert=True)
            return

        store = KiboFarmStore()
        if not preserve_farmed:
            for entry in store.entries.values():
                entry.farmed = False
                entry.missing_in_box = False

        watchdog = TaskWatchdog(self, stall_timeout=stall_timeout, max_consecutive_failures=3)
        self.info_set("当前状态", "开始扫描图鉴")
        self.log_info(
            f"开始扫描图鉴（国/日服通用），属性顺序: {elements}（保留旧已刷标记={preserve_farmed}，熔断超时={stall_timeout:.0f}s）"
        )

        total_scanned = 0
        try:
            for element in elements:
                watchdog.check(f"切换至 {element}")
                count = self._scan_element(
                    element,
                    store,
                    preserve_farmed=preserve_farmed,
                    switch_wait=switch_wait,
                    drag_span=drag_span,
                    watchdog=watchdog,
                )
                total_scanned += count
                self.log_info(f"属性 {element} 扫描结束，本次记录 {count} 只")
        except WatchdogTimeoutError as exc:
            store.save()
            self.info_set("当前状态", "异常超时已熔断停机")
            self.log_info(f"[熔断停机] {exc}（已自动保存截至目前的 {len(store.entries)} 条扫描记录）")
            beep_notify(beep_enabled, alert=True)
            return

        store.save()
        pending = store.get_pending(max_target=max_target, elements=elements)
        by_elem: dict[str, int] = {}
        for item in pending:
            by_elem[item.element] = by_elem.get(item.element, 0) + 1

        self.info_set("当前状态", "扫描完成")
        self.info_set("待刷奇波数", len(pending))
        self.log_info(
            f"图鉴扫描完成！本次扫描 {total_scanned} 只，档案总计 {len(store.entries)} 只；"
            f"目标 <= {max_target} 次的待刷奇波共 {len(pending)} 只，分布: {by_elem}"
        )
        self.log_info(f"清单已保存至: {store.path}")
        beep_notify(beep_enabled, alert=False)
