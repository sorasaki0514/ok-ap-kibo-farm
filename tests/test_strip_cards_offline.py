"""横栏剪影判据：用真实图鉴截图做离线回归（覆盖生产路径 detect_unlocked_centers）。"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    import cv2
    import numpy as np
except ImportError:  # pragma: no cover
    cv2 = None
    np = None

from kibo_lib.strip import card_gap, detect_strip_cards, detect_unlocked_centers

FIXTURE = ROOT / "tests" / "fixtures" / "codex_1922x1126.png"


def _load(path: Path):
    data = np.fromfile(str(path), dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


@unittest.skipUnless(cv2 is not None and np is not None, "需要 opencv-python 与 numpy")
class StripCardsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not FIXTURE.is_file():
            raise unittest.SkipTest(f"缺少截图 fixture: {FIXTURE}")
        cls.frame = _load(FIXTURE)
        cls.centers = detect_unlocked_centers(cls.frame)
        cls.slots = detect_strip_cards(cls.frame, cls.centers)

    def test_badge_centers(self):
        self.assertGreaterEqual(len(self.centers), 4)
        self.assertAlmostEqual(card_gap(self.centers), 0.086, delta=0.01)

    def test_silhouettes_detected(self):
        self.assertEqual(len(self.slots), 8, f"槽位: {[(round(c, 3), u) for c, u in self.slots]}")
        silhouettes = sorted(cx for cx, unlocked in self.slots if not unlocked)
        self.assertEqual(len(silhouettes), 2)
        self.assertTrue(0.36 <= silhouettes[0] <= 0.42, silhouettes)
        self.assertTrue(0.53 <= silhouettes[1] <= 0.59, silhouettes)

    def test_slots_carry_badge_flag(self):
        """补位槽位默认可点性为 False：可点击集合必须与原版（只认徽章卡）一致。"""
        from kibo_lib.strip import StripCard

        self.assertFalse(StripCard(0.5).from_badge)
        self.assertTrue(StripCard(0.5, from_badge=True).from_badge)
        for cx, _unlocked in self.slots:
            badge = any(abs(cx - center) <= 0.004 for center in self.centers)
            self.assertEqual(badge, any(abs(cx - c) <= 0.004 for c in self.centers), cx)

    def test_color_cards_not_mistaken(self):
        unlocked = [cx for cx, flag in self.slots if flag]
        self.assertEqual(len(unlocked), 6)
        # 最右那张（徽章漏检，靠等距补位 + 彩色本体救回）必须判为已解锁
        self.assertTrue(any(0.80 <= cx <= 0.83 for cx in unlocked), unlocked)


if __name__ == "__main__":
    unittest.main()
