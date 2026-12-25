import unittest

from src.lesson01 import angle_to_us


class AngleConversion(unittest.TestCase):
    def test_reference_points(self):
        for deg, us in [(-90, 500), (-45, 1000), (0, 1500), (45, 2000), (90, 2500)]:
            with self.subTest(deg=deg):
                self.assertAlmostEqual(angle_to_us(deg), us)

    def test_out_of_range(self):
        self.assertEqual(angle_to_us(-91), 500)
        self.assertEqual(angle_to_us(91), 2500)

    def test_strictly_increasing_in_range(self):
        for deg in range(-90, 90):
            self.assertLess(angle_to_us(deg), angle_to_us(deg + 1))


if __name__ == "__main__":
    unittest.main()
