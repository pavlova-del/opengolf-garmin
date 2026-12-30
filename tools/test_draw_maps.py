"""python3 -m unittest tools.test_draw_maps   (needs numpy and opencv-python)"""
import unittest

import cv2
import numpy as np

from tools import draw_maps


class TestTrace(unittest.TestCase):
    """A made-up 400 m hole: tee at the bottom, green at the top, mown grass bowed 25 m to one side."""

    def course(self, points):
        c = draw_maps.Course.__new__(draw_maps.Course)
        c.h, c.w = 260, 160
        c.lines = {1: np.array(points, float)}
        c.grass = np.full((c.h, c.w), -1, np.float32)
        ys = np.arange(30, 231)
        self.bow = 80 + 12.5 * np.sin((ys - 30) / 200 * np.pi)
        cv2.polylines(c.grass, [np.int32(np.c_[self.bow, ys])], False, 2.0, 13)
        return c

    def test_two_point_line_follows_the_grass_and_a_bent_one_goes_half_way(self):
        full = self.course([(80, 230), (80, 30)]).trace(1)
        half = self.course([(80, 230), (80, 130), (80, 30)]).trace(1)
        middle = len(full["o"]) // 2
        self.assertAlmostEqual(abs(full["o"][middle]), 25, delta=6)     # it leans towards the line on purpose
        self.assertAlmostEqual(abs(half["o"][middle]), 12.5, delta=4)
        self.assertFalse(full["weak"] or full["at_limit"])
        self.assertLess(abs(full["o"][-1]), 5)                  # it still ends at the green

    def test_bare_ground_is_reported_as_a_doubt(self):
        c = self.course([(80, 230), (80, 30)])
        c.grass[:] = -1
        self.assertTrue(c.trace(1)["weak"])


if __name__ == "__main__":
    unittest.main()
