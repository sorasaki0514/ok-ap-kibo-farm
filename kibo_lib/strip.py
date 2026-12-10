"""横栏卡片的视觉判据（纯 cv2/numpy，无宿主依赖，便于离线单测）。

- 已解锁卡：右上角青蓝徽章连通域定位，再由 find 到"彩色本体"确认；
- 未解锁卡（黑色剪影）：没有徽章、几乎无彩色、明显偏暗，用卡片等距间距补位找出来。
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

CARD_STRIP_MIN_CX = 0.195
CARD_STRIP_MAX_CX = 0.828
CARD_GAP_MIN = 0.075
CARD_GAP_MAX = 0.115
CARD_GAP_DEFAULT = 0.0855
CARD_BADGE_BODY_HW = 0.024
CARD_BADGE_COLOR_MIN = 0.20
# 补位槽位判“彩色卡体”（徽章漏检时的兜底）
CARD_SLOT_COLOR_MIN = 0.12
CARD_SILHOUETTE_COLOR_MAX = 0.10
CARD_SILHOUETTE_DARK_MIN = 0.10


@dataclass(frozen=True)
class StripCard:
    """底部横栏上的一张卡片；unlocked=False 表示图鉴里仍是未捕捉的黑色剪影。"""

    cx: float
    no: str = ""
    hash: object = None
    unlocked: bool = True
    from_badge: bool = False

    def __iter__(self):
        # 兼容既有 (cx, no, hash) 三元解包
        return iter((self.cx, self.no, self.hash))


def crop_rel(frame, x1: float, y1: float, x2: float, y2: float):
    h, w = frame.shape[:2]
    bx1, bx2 = max(0, min(w, int(round(x1 * w)))), max(0, min(w, int(round(x2 * w))))
    by1, by2 = max(0, min(h, int(round(y1 * h)))), max(0, min(h, int(round(y2 * h))))
    if bx2 <= bx1 or by2 <= by1:
        return None
    return frame[by1:by2, bx1:bx2]


def card_body_stats(frame, cx: float, hw: float = 0.030, y1: float = 0.855, y2: float = 0.935) -> tuple[float, float]:
    """返回 (colored, dark)：彩色本体占比 与 极暗像素占比（黑色剪影判据）。"""
    patch = crop_rel(frame, cx - hw, y1, cx + hw, y2)
    if patch is None or patch.size == 0:
        return 0.0, 0.0
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    colored = float(np.mean((hsv[:, :, 1] >= 45) & (hsv[:, :, 2] >= 55)))
    dark = float(np.mean(hsv[:, :, 2] < 70))
    return colored, dark


BADGE_BAND = (0.18, 0.812, 0.855, 0.858)
BADGE_CX_OFFSET = 0.027


def detect_unlocked_centers(frame) -> list[float]:
    """右上角青蓝徽章连通域 + 彩色本体，定位所有完整已解锁卡片中心 X（不依赖 OCR）。"""
    h, w = frame.shape[:2]
    band = crop_rel(frame, BADGE_BAND[0], BADGE_BAND[1], BADGE_BAND[2], BADGE_BAND[3])
    if band is None or band.size == 0:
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
        cx = (centroids[i][0] + BADGE_BAND[0] * w) / w - BADGE_CX_OFFSET
        if not (CARD_STRIP_MIN_CX <= cx <= CARD_STRIP_MAX_CX):
            continue
        colored, _dark = card_body_stats(frame, cx, hw=CARD_BADGE_BODY_HW)
        if colored >= CARD_BADGE_COLOR_MIN:
            centers.append(cx)
    centers.sort()
    deduped: list[float] = []
    for cx in centers:
        if not deduped or cx - deduped[-1] >= 0.045:
            deduped.append(cx)
    return deduped


def card_gap(centers: list[float]) -> float:
    """估计单卡间距：取相邻中心的差值最小值——剪影会吃掉整张卡，让某些差值变成 2×gap，最小值最接近真实单卡间距。"""
    gaps = [b - a for a, b in zip(centers, centers[1:]) if 0.05 < (b - a) < 0.30]
    if not gaps:
        return CARD_GAP_DEFAULT
    base = min(gaps)
    return max(CARD_GAP_MIN, min(CARD_GAP_MAX, base))


def detect_strip_cards(frame, unlocked_centers: list[float]) -> list[tuple[float, bool]]:
    """在已解锁卡中心之外，用等距补位找出未解锁的黑色剪影卡。

    已解锁中心来自青蓝徽章判据（权威，一律保留）；推算槽位只有在"几乎无彩色 + 明显偏暗"时才判为剪影，
    避免把浅色卡或空白背景误判成剪影。
    """
    centers = sorted(float(cx) for cx in unlocked_centers)
    slots: dict[float, bool] = {round(cx, 4): True for cx in centers}
    if len(centers) >= 3:
        gap = card_gap(centers)
        first = centers[0]
        steps_back = int((first - CARD_STRIP_MIN_CX) / gap) + 1
        steps_fwd = int((CARD_STRIP_MAX_CX - first) / gap) + 1
        for step in range(-steps_back, steps_fwd + 1):
            cx = first + step * gap
            if not (CARD_STRIP_MIN_CX <= cx <= CARD_STRIP_MAX_CX):
                continue
            key = round(cx, 4)
            if key in slots:
                continue
            colored, dark = card_body_stats(frame, cx)
            if colored >= CARD_SLOT_COLOR_MIN:
                # 徽章漏检但确认是彩色卡体（含浅色/金框异色卡）：按已解锁处理
                slots[key] = True
            elif colored < CARD_SILHOUETTE_COLOR_MAX and dark >= CARD_SILHOUETTE_DARK_MIN:
                slots[key] = False
    ordered = sorted(slots.items())
    merged: list[tuple[float, bool]] = []
    for cx, unlocked in ordered:
        if merged and cx - merged[-1][0] < 0.045:
            if unlocked and not merged[-1][1]:
                merged[-1] = (merged[-1][0], True)
            continue
        merged.append((cx, unlocked))
    return merged
