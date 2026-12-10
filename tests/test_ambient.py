import unittest

import numpy as np
from PIL import Image, ImageDraw

from media_framework import ambient


class AmbientTests(unittest.TestCase):
    def test_drift_deterministic_and_non_stalling(self):
        self.assertEqual(ambient.drift(1.25), ambient.drift(1.25))
        dx0, dy0 = ambient.drift(0.0)
        self.assertAlmostEqual(dx0, 0.0)
        self.assertAlmostEqual(dy0, 12.0)

        # Over any 0.5 s window, at least one axis changes noticeably.
        times = [k * 0.25 for k in range(80)]
        for t in times:
            p0 = ambient.drift(t)
            p1 = ambient.drift(t + 0.5)
            dist = ((p1[0] - p0[0]) ** 2 + (p1[1] - p0[1]) ** 2) ** 0.5
            self.assertGreater(dist, 0.2, f"stalled near t={t}")

        with self.assertRaises(ValueError):
            ambient.drift(0.0, period=0.0)

    def test_breathe_range_and_periodicity(self):
        self.assertAlmostEqual(ambient.breathe(0.0, 4.0), 0.0)
        self.assertAlmostEqual(ambient.breathe(2.0, 4.0), 1.0)
        self.assertAlmostEqual(ambient.breathe(4.0, 4.0), 0.0)
        for i in range(100):
            val = ambient.breathe(i * 0.13, 3.0)
            self.assertGreaterEqual(val, 0.0)
            self.assertLessEqual(val, 1.0)
        with self.assertRaises(ValueError):
            ambient.breathe(0.0, -1.0)

    def test_dash_phase_wraps_and_advances(self):
        cycle = 14.0 + 10.0
        p0 = ambient.dash_phase(0.0, speed=48.0, dash=14.0, gap=10.0)
        p1 = ambient.dash_phase(0.25, speed=48.0, dash=14.0, gap=10.0)
        p_wrap = ambient.dash_phase(0.5, speed=48.0, dash=14.0, gap=10.0)
        self.assertEqual(p0, 0.0)
        self.assertAlmostEqual(p1, 12.0)
        self.assertAlmostEqual(p_wrap, 24.0 % cycle)
        with self.assertRaises(ValueError):
            ambient.dash_phase(0.0, dash=0.0)

    def test_shimmer_progress_and_duty_cycle(self):
        self.assertAlmostEqual(ambient.shimmer(0.0, period=2.0), 0.0)
        self.assertAlmostEqual(ambient.shimmer(1.0, period=2.0), 0.5)
        self.assertIsNone(ambient.shimmer(1.6, period=2.0, duty=0.5))
        self.assertAlmostEqual(ambient.shimmer(0.5, period=2.0, duty=0.5), 0.5)
        with self.assertRaises(ValueError):
            ambient.shimmer(0.0, period=2.0, duty=1.5)

    def test_mix_color(self):
        self.assertEqual(ambient.mix_color("#000000", "#FFFFFF", 0.5), (128, 128, 128, 255))
        self.assertEqual(ambient.mix_color((10, 20, 30), (110, 120, 130), -1.0), (10, 20, 30, 255))
        self.assertEqual(ambient.mix_color((10, 20, 30), (110, 120, 130), 2.0), (110, 120, 130, 255))

    def test_draw_dashed_rounded_rect_animates(self):
        frames = []
        for t in (0.0, 0.25):
            img = Image.new("RGBA", (220, 100), (20, 18, 31, 255))
            draw = ImageDraw.Draw(img)
            phase = ambient.dash_phase(t, speed=40.0, dash=12.0, gap=8.0)
            ambient.draw_dashed_rounded_rect(
                draw, (10, 10, 210, 90), radius=16, outline="#FFC83D", width=4,
                dash=12.0, gap=8.0, phase=phase, fill="#2A2640",
            )
            frames.append(np.asarray(img))
        self.assertGreater(np.abs(frames[1].astype(int) - frames[0].astype(int)).sum(), 0)

    def test_draw_shimmer_sweeps_inside_box(self):
        frames = []
        for t in (0.4, 0.9):
            img = Image.new("RGBA", (300, 120), (20, 18, 31, 255))
            draw = ImageDraw.Draw(img)
            draw.rounded_rectangle((20, 20, 280, 100), 16, fill=(40, 36, 60, 255))
            ambient.draw_shimmer(img, (20, 20, 280, 100), t, radius=16, period=2.0)
            frames.append(np.asarray(img))

        diff = np.abs(frames[1].astype(int) - frames[0].astype(int))
        self.assertGreater(diff.sum(), 0)
        # Pixels outside the target box remain untouched.
        self.assertEqual(diff[:18, :, :].sum(), 0)
        self.assertEqual(diff[102:, :, :].sum(), 0)
