import unittest
from unittest.mock import Mock, patch
from experiments import ten_cycles
from experiments.replay import replay


class RecordedRuns(unittest.TestCase):
    def test_sweep(self):
        box, reflector = replay()
        self.assertEqual(
            (box[0], box[1], box[2], box[4]),
            ("box", 81.45, [82.35, None, None, None, None, None], "stop"),
        )
        self.assertEqual(
            (reflector[0], reflector[1], reflector[2], reflector[4]),
            ("reflector", 81.21, [82.23, 83.31, 82.61, 83.7, None, None], "stop"),
        )
        self.assertEqual(reflector[3], [81.68, 81.82, 82.04, 82.09, 82.17, 82.05])

    @patch("builtins.print")
    @patch.object(ten_cycles, "stance", return_value=[0] * 8)
    def test_ten_cycle_bounds(self, _stance, _print):
        rig = Mock()
        rig.guard.return_value = (ten_cycles.control.REFERENCE, 8.35)
        for d, want in [(100, 10), (49, 1)]:
            rig.ping.return_value = d
            self.assertEqual(
                ten_cycles.ten(rig, ten_cycles.Trim(), [[1] * 8] * 49), want
            )
