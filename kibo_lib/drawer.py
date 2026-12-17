from __future__ import annotations

import re
from dataclasses import dataclass, field

import cv2
import numpy as np

from .human import TaskWatchdog, human_click, human_scroll, human_sleep
from .store import (
    KiboEntry,
    element_matches_text,
    is_better_matched_by_other_entry,
    is_claimed_by_other_entry,
    match_name_in_box,
    name_similarity_ratio,
    normalize_kibo_name,
)


@dataclass
class ElementAuditResult:
    """单个属性在深渊奇波仓库抽屉中的盘点结果。"""

    element: str
    completed: bool
    found_nos: set[str] = field(default_factory=set)
    missing_nos: set[str] = field(default_factory=set)
    near_misses: dict[str, tuple[str, float]] = field(default_factory=dict)
    seen_raw_names: list[str] = field(default_factory=list)
    pages_scanned: int = 0
    houses_scanned: int = 0
    saw_valid_labels: int = 0


class AbyssDrawerMixin:
    """深渊编队页与左侧奇波仓库抽屉复用能力（布局检测、属性筛选、名牌胶囊定向 OCR、多小屋扫屏）。"""

    # 右侧 1 队 3 个奇波槽 X 坐标（单队与双队水平对齐一致）
    _SLOT_XS = (0.668, 0.761, 0.854)
    # 双队深渊 1 队在上方 (y=0.415, Lv条 0.432..0.468)；单队深渊居中 (y=0.506, Lv条 0.520..0.558)
    _DUAL_TEAM_SLOT_Y = 0.415
    _DUAL_TEAM_LV_BAND = (0.432, 0.468)
    _SINGLE_TEAM_SLOT_Y = 0.506
    _SINGLE_TEAM_LV_BAND = (0.520, 0.558)

    _START_CHALLENGE_RE = re.compile(r"挑戦開始|开始挑战|挑戰開始", re.IGNORECASE)
    _SHOW_NAME_LABEL_RE = re.compile(r"名前|表示|显示名字|显示名称|名字", re.IGNORECASE)
    _HOUSE_LABEL_RE = re.compile(r"(?:小屋|ハウス|仓库|倉庫|ボックス|box|\d+号)", re.IGNORECASE)
    _DRAWER_COL_XS = (0.080, 0.155, 0.230, 0.305, 0.381)

    _active_slot_y: float = _DUAL_TEAM_SLOT_Y
    _active_lv_band: tuple[float, float] = _DUAL_TEAM_LV_BAND

    class _PillOcrBox:
        __slots__ = ("x", "y", "width", "height", "name", "confidence")

        def __init__(self, x: int, y: int, width: int, height: int, name: str, confidence: float):
            self.x = x
            self.y = y
            self.width = width
            self.height = height
            self.name = name
            self.confidence = confidence

    def _crop_rel(self, frame, x1: float, y1: float, x2: float, y2: float) -> np.ndarray:
        h, w = frame.shape[:2]
        return frame[
            max(0, round(y1 * h)):min(h, round(y2 * h)),
            max(0, round(x1 * w)):min(w, round(x2 * w)),
            :3,
        ]

    # ── 单队居中 vs 双队上排深渊编队布局自适应 ───────────
    def _detect_formation_layout(self, frame) -> None:
        """自动判断当前深渊编队是双队（上排 y=0.415）还是单队居中（y=0.506）。"""
        if frame is None:
            return
        row2_dark = 0
        for sx in self._SLOT_XS:
            p = self._crop_rel(frame, sx - 0.014, 0.628, sx + 0.034, 0.665)
            if p.size > 0 and float(np.mean(cv2.cvtColor(p, cv2.COLOR_BGR2GRAY) < 95)) >= 0.055:
                row2_dark += 1

        char_row2_boxes = self.ocr(0.58, 0.615, 0.89, 0.675, frame=frame, threshold=0.30) if row2_dark == 0 else []
        has_row2 = row2_dark >= 1 or any(
            b.name and ("lv" in b.name.lower() or "lv." in b.name.lower()) for b in char_row2_boxes
        )

        if has_row2:
            self._active_slot_y = self._DUAL_TEAM_SLOT_Y
            self._active_lv_band = self._DUAL_TEAM_LV_BAND
            return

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

    def _is_formation_page(self, frame) -> bool:
        if frame is None or self.is_loading_screen(frame):
            return False
        boxes = self.ocr(0.65, 0.80, 0.92, 0.89, frame=frame, threshold=0.30)
        return any(b.name and self._START_CHALLENGE_RE.search(b.name) for b in boxes)

    # ── 左侧奇波抽屉开关与属性筛选 ───────────────────────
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

    def _ensure_show_name_enabled(self, frame=None) -> None:
        cur = frame if frame is not None else self.next_frame()
        if not self._is_kibo_drawer_open(cur) or self._is_show_name_enabled(cur):
            return
        self.log_info("打开「显示名字 / 名前を表示」开关")
        human_click(self, 0.392, 0.170, jitter_rel=0.003, after_sleep=0.35)
        next_f = self.next_frame()
        if not self._is_show_name_enabled(next_f):
            boxes = self.ocr(0.28, 0.145, 0.42, 0.210, frame=next_f, threshold=0.28)
            if boxes:
                b = boxes[0]
                cx = (b.x + b.width) / self.width + 0.025
                cy = (b.y + b.height * 0.5) / self.height
                human_click(self, min(0.41, cx), cy, jitter_rel=0.003, after_sleep=0.35)

    def _ensure_kibo_drawer_and_names(self, slot_idx: int = 0, *, keep_if_open: bool = False) -> bool:
        frame = self.next_frame()
        if keep_if_open and self._is_kibo_drawer_open(frame):
            self._ensure_show_name_enabled(frame)
            return True

        sx, sy = self._slot_pos(slot_idx)
        human_click(self, sx, sy, jitter_rel=0.005, after_sleep=0.45)
        frame = self.next_frame()
        if not self._is_kibo_drawer_open(frame):
            human_click(self, sx, sy, jitter_rel=0.005, after_sleep=0.50)
            frame = self.next_frame()
        if not self._is_kibo_drawer_open(frame):
            self.log_info(f"[错误] 点击槽位 {slot_idx + 1} ({sx:.3f}, {sy:.3f}) 后未能打开左侧奇波抽屉")
            return False

        self._ensure_show_name_enabled(frame)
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

        human_scroll(self, 0.50, 0.52, 25)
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
            human_scroll(self, 0.50, 0.52, -5)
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

    # ── 分仓标题与 5 列名牌胶囊定向批量 OCR ──────────────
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
        is_neutral = S <= 65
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

    def _has_any_drawer_cards(self, frame) -> bool:
        """判断左侧奇波抽屉网格内是否存在任何奇波卡片（用于区分“该属性为空仓/极少奇波”与“OCR失效”）。"""
        if frame is None or frame.size == 0:
            return False
        if self._detect_drawer_name_pills(frame):
            return True
        patch = self._crop_rel(frame, 0.04, 0.24, 0.42, 0.82)
        if patch.size == 0:
            return False
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        colored_ratio = float(np.mean((hsv[:, :, 1] >= 55) & (hsv[:, :, 2] >= 60)))
        if colored_ratio >= 0.025:
            return True
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        edge_ratio = float(np.mean(cv2.Canny(gray, 60, 150) > 0))
        return edge_ratio >= 0.035

    def _extract_clean_pill_crop(self, frame, cx: int, cy: int) -> np.ndarray:
        """从深灰名牌胶囊平直内腔精准裁切纯白文字区并补齐深灰底边（彻底剥离圆角浅灰弧边，严格贴合 rec.onnx 48px 输入）。"""
        h, w = frame.shape[:2]
        sw = max(24, int(round(w * 0.041)))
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

        # 先确定当前卡片胶囊的外包水平区间 [tx1_outer, tx2_outer]（从中心扩展，绝不串到相邻列）
        full_v = V[ty1:ty2 + 1, :]
        full_s = S[ty1:ty2 + 1, :]
        col_is_pill = (full_v.min(axis=0) <= 152) & (np.median(full_s, axis=0) <= 60)
        tx1_outer = mid_x
        while tx1_outer > 0 and col_is_pill[tx1_outer - 1]:
            tx1_outer -= 1
        tx2_outer = mid_x
        while tx2_outer + 1 < pw and col_is_pill[tx2_outer + 1]:
            tx2_outer += 1

        # 上下内缩剥离胶囊上下浅灰细边框与立绘底座接缝
        if ty2 - ty1 >= 12:
            ty1 += 2
            ty2 -= 2
        elif ty2 - ty1 >= 10:
            ty1 += 1
            ty2 -= 1

        # 在本胶囊外包区间内取最左/最右「上下缘均为深灰」的列，精准停在左右圆角弧边内侧（跳过中间白字笔画，杜绝「【】/()/と」幻觉）
        sub_v = V[ty1:ty2 + 1, tx1_outer:tx2_outer + 1]
        sub_s = S[ty1:ty2 + 1, tx1_outer:tx2_outer + 1]
        body_mask = (sub_v[0, :] <= 150) & (sub_v[-1, :] <= 150) & (np.median(sub_s, axis=0) <= 60)
        body_xs = np.where(body_mask)[0]
        if len(body_xs) >= 8:
            tx1 = tx1_outer + int(body_xs[0]) + 1
            tx2 = tx1_outer + int(body_xs[-1]) - 1
        else:
            tx1, tx2 = tx1_outer, tx2_outer
            cap_trim = max(2, int(round(w * 0.0028)))
            if tx2 - tx1 > cap_trim * 2 + 10:
                tx1 += cap_trim
                tx2 -= cap_trim

        inner_g = gray[ty1:ty2 + 1, tx1:tx2 + 1]
        inner_s = S[ty1:ty2 + 1, tx1:tx2 + 1]
        if inner_g.size > 0:
            bg_val = int(np.percentile(inner_g, 20))
            is_white_px = (inner_g >= max(bg_val + 45, 145)) & (inner_s <= 45)
            text_cols = np.where(is_white_px.any(axis=0))[0]
            if len(text_cols) >= 3:
                pad_x = max(2, int(round(w * 0.0012)))
                lx1 = max(0, int(text_cols[0]) - pad_x)
                lx2 = min(inner_g.shape[1] - 1, int(text_cols[-1]) + pad_x)
                tx1, tx2 = tx1 + lx1, tx1 + lx2

        clean = patch[ty1:ty2 + 1, tx1:tx2 + 1]
        if clean.shape[0] < 4 or clean.shape[1] < 6:
            clean = patch

        bg_color = tuple(int(v) for v in np.percentile(clean.reshape(-1, 3), 18, axis=0))
        scale = max(1.0, 34.0 / max(clean.shape[0], 1))
        up = cv2.resize(clean, None, fx=scale, fy=scale, interpolation=cv2.INTER_LANCZOS4)
        return cv2.copyMakeBorder(up, 7, 7, 16, 16, cv2.BORDER_CONSTANT, value=bg_color)

    def _ocr_drawer_name_pills(self, frame):
        """对左侧奇波抽屉做名牌胶囊内部精裁 + 批量定向 OCR，避免整图 det 漏框与圆角/立绘底座干扰。"""
        pills = self._detect_drawer_name_pills(frame)
        if len(pills) < 1:
            return []

        raw_crops: list[np.ndarray] = [
            self._extract_clean_pill_crop(frame, px + pw // 2, py + ph // 2)
            for px, py, pw, ph in pills
        ]

        results: list[AbyssDrawerMixin._PillOcrBox] = []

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

                retry_indices: list[int] = []
                retry_crops: list[np.ndarray] = []
                for idx, (txt, sc) in enumerate(rec_list):
                    if not txt or float(sc) < 0.92:
                        ug = cv2.cvtColor(raw_crops[idx], cv2.COLOR_BGR2GRAY).astype(np.float32)
                        b_p = float(np.percentile(ug, 20))
                        w_p = max(b_p + 40.0, float(np.percentile(ug, 98)))
                        alpha = np.clip((ug - (b_p + 18.0)) / max(20.0, w_p - (b_p + 18.0)), 0.0, 1.0)
                        bw = ((1.0 - alpha) * 255.0).astype(np.uint8)
                        retry_indices.append(idx)
                        retry_crops.append(cv2.cvtColor(bw, cv2.COLOR_GRAY2BGR))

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

    # ── 纯只读盘点：扫描单个属性仓库确认目标奇波持有情况 ─
    def _scan_element_drawer_presence(
        self,
        *,
        element: str,
        targets: list[KiboEntry],
        all_entries: dict[str, KiboEntry],
        watchdog: TaskWatchdog,
        slot_idx: int = 0,
    ) -> ElementAuditResult:
        """筛选指定属性并从头到尾只读扫完仓库抽屉（支持多小屋），核对目标奇波是否持有。"""
        remaining_by_no: dict[str, KiboEntry] = {e.no: e for e in targets if e.name}
        if not remaining_by_no:
            return ElementAuditResult(element=element, completed=True)

        if not self._ensure_kibo_drawer_and_names(slot_idx=slot_idx, keep_if_open=True):
            watchdog.record_failure(f"盘点{element}时无法展开奇波抽屉")
            return ElementAuditResult(element=element, completed=False)

        if not self._filter_abyss_element(element, watchdog):
            return ElementAuditResult(element=element, completed=False)

        human_sleep(self, 0.22)
        frame = self.next_frame()
        if self._is_kibo_drawer_open(frame) and not self._is_show_name_enabled(frame):
            self._ensure_show_name_enabled(frame)

        found_nos: set[str] = set()
        near_misses: dict[str, tuple[str, float]] = {}
        visited_houses: set[str] = set()
        seen_raw_names: list[str] = []
        seen_raw_norm: set[str] = set()
        saw_valid_labels = 0
        pages_scanned = 0
        houses_scanned = 0
        completed_all_houses = False
        last_drawer_frame = None

        def _match_boxes(cand_boxes, frame_w: int, frame_h: int = 1080, *, allow_near_miss: bool = True) -> None:
            matched_now: list[str] = []
            for box in sorted(cand_boxes, key=lambda b: (b.y, b.x)):
                text = (box.name or "").strip()
                if not text:
                    continue
                is_wide_merged = (box.width / max(1, frame_w)) >= 0.088
                # 贴近抽屉上下滚动裁切线的碎片框容易丢首尾字，允许精确命中但不写入疑似近似噪音
                y_top_rel = box.y / max(1, frame_h)
                y_bot_rel = (box.y + box.height) / max(1, frame_h)
                is_edge_clipped = y_top_rel <= 0.236 or y_bot_rel >= 0.840
                for no, entry in list(remaining_by_no.items()):
                    score, _ = match_name_in_box(text, entry.name, allow_merged=is_wide_merged)
                    if score >= 0.78:
                        claimed, _, _ = is_claimed_by_other_entry(
                            text, entry, score, all_entries, allow_merged=is_wide_merged
                        )
                        if claimed:
                            continue
                        found_nos.add(no)
                        matched_now.append(no)
                        near_misses.pop(no, None)
                    elif allow_near_miss and not is_edge_clipped and no not in found_nos:
                        sim = score if score > 0 else name_similarity_ratio(text, entry.name)
                        if sim >= 0.62:
                            better_other, _, _ = is_better_matched_by_other_entry(text, entry, sim, all_entries)
                            if not better_other:
                                prev_nm = near_misses.get(no)
                                if prev_nm is None or sim > prev_nm[1]:
                                    near_misses[no] = (text, sim)
            for no in matched_now:
                remaining_by_no.pop(no, None)

        for _house_pass in range(8):
            frame = self.next_frame()
            cur_house = self._read_kibo_house_label(frame)
            if cur_house:
                visited_houses.add(cur_house)
            houses_scanned += 1

            stall_count = 0
            no_new_name_streak = 0
            prev_grid = None
            prev_label_set: set[str] = set()
            seen_labels_all: set[str] = set()
            reached_bottom = False
            house_tag = f"·{cur_house}" if cur_house else ""

            for scroll_page in range(55):
                watchdog.check(f"盘点{element}仓库")
                self.info_set("当前状态", f"盘点·{element}{house_tag}(第{scroll_page + 1}屏)")
                frame = self.next_frame()
                if self._is_abyss_filter_modal_open(frame) or not self._is_kibo_drawer_open(frame):
                    self.log_info(f"[警告] 盘点 {element} 时奇波抽屉不可见（可能被弹窗遮挡），终止本属性以免误标")
                    return ElementAuditResult(
                        element=element,
                        completed=False,
                        found_nos=found_nos,
                        missing_nos=set(),
                        near_misses=near_misses,
                        seen_raw_names=seen_raw_names,
                        pages_scanned=pages_scanned,
                        houses_scanned=houses_scanned,
                        saw_valid_labels=saw_valid_labels,
                    )

                pages_scanned += 1
                last_drawer_frame = frame
                fh, w = frame.shape[:2]

                pill_boxes = self._ocr_drawer_name_pills(frame)
                boxes = list(pill_boxes)
                _match_boxes(pill_boxes, w, fh, allow_near_miss=True)

                if not remaining_by_no:
                    watchdog.beat()
                    return ElementAuditResult(
                        element=element,
                        completed=True,
                        found_nos=found_nos,
                        missing_nos=set(),
                        near_misses=near_misses,
                        seen_raw_names=seen_raw_names,
                        pages_scanned=pages_scanned,
                        houses_scanned=houses_scanned,
                        saw_valid_labels=saw_valid_labels + len(boxes),
                    )

                # 仍有未命中目标时，同帧补跑标准整区 OCR 做双引擎并集兜底
                std_boxes = self.ocr(
                    0.020, 0.228, 0.428, 0.848,
                    frame=frame,
                    threshold=0.25,
                    target_height=1800,
                )
                if std_boxes:
                    boxes.extend(std_boxes)
                    _match_boxes(std_boxes, w, fh, allow_near_miss=True)

                saw_valid_labels += len(boxes)
                for b in boxes:
                    raw_t = (b.name or "").strip()
                    norm_t = normalize_kibo_name(raw_t)
                    if norm_t and len(norm_t) >= 2 and norm_t not in seen_raw_norm:
                        seen_raw_norm.add(norm_t)
                        seen_raw_names.append(raw_t)

                if not remaining_by_no:
                    watchdog.beat()
                    return ElementAuditResult(
                        element=element,
                        completed=True,
                        found_nos=found_nos,
                        missing_nos=set(),
                        near_misses=near_misses,
                        seen_raw_names=seen_raw_names,
                        pages_scanned=pages_scanned,
                        houses_scanned=houses_scanned,
                        saw_valid_labels=saw_valid_labels,
                    )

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

                    is_stalled = (
                        grid_diff < 1.2
                        or (grid_diff < 4.5 and overlap >= 0.80)
                        or (grid_diff < 3.0 and len(new_labels) == 0)
                    )
                    if is_stalled:
                        stall_count += 1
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
                                reached_bottom = True
                                break
                            if grid_diff >= 6.0:
                                watchdog.beat()
                else:
                    watchdog.beat()

                prev_grid = cur_grid
                prev_label_set = cur_label_set

                human_scroll(self, 0.22, 0.52, -3)
                human_sleep(self, 0.40)

            if not reached_bottom:
                break

            if cur_house:
                human_click(self, 0.289, 0.200, jitter_rel=0.003, after_sleep=0.45)
                next_house = self._read_kibo_house_label(self.next_frame())
                if next_house and next_house not in visited_houses:
                    self.log_info(f"[{element}] 切换到下一个奇波仓库「{next_house}」继续盘点")
                    watchdog.beat()
                    continue
            completed_all_houses = True
            break

        # 确认抽屉有效：识别到至少 1 个名牌，或确认抽屉网格内确实没有任何奇波卡片（空仓）
        trusted_scan = completed_all_houses and (
            saw_valid_labels >= 1
            or (last_drawer_frame is not None and not self._has_any_drawer_cards(last_drawer_frame))
        )
        if not trusted_scan:
            self.log_info(
                f"[警告] [{element}] 盘点结果未通过完整性校验"
                f"（completed_all_houses={completed_all_houses}, labels={saw_valid_labels}），跳过缺失标记"
            )
            return ElementAuditResult(
                element=element,
                completed=False,
                found_nos=found_nos,
                missing_nos=set(),
                near_misses=near_misses,
                seen_raw_names=seen_raw_names,
                pages_scanned=pages_scanned,
                houses_scanned=houses_scanned,
                saw_valid_labels=saw_valid_labels,
            )

        missing_nos = set(remaining_by_no.keys())
        watchdog.beat()
        return ElementAuditResult(
            element=element,
            completed=True,
            found_nos=found_nos,
            missing_nos=missing_nos,
            near_misses=near_misses,
            seen_raw_names=seen_raw_names,
            pages_scanned=pages_scanned,
            houses_scanned=houses_scanned,
            saw_valid_labels=saw_valid_labels,
        )
