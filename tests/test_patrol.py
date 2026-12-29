"""センサーの読み値を入れ替え、実機を使わずに判断と動作の順序を確かめる。"""

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch, call

from src import tacopi_patrol as p


class Decisions(unittest.TestCase):
    def test_sweep_only_accepts_adjacent_clear_angles(self):
        wall = [82] * 6
        gap = [82, 83, None, 129, 124, 123]
        self.assertEqual(p.sweep_choice(82, gap, wall), "left")
        self.assertEqual(p.sweep_choice(82, wall, gap), "right")
        for side in (
            [82, None, None, None, None, None],
            [82, 82, 120, None, 130, None],
            [82, 80, 99, 101, 101, 100],
            [82, 30, 120, 120, 120, 120],
            [None, 111, 110, 110, 110, 110],
        ):
            self.assertEqual(p.sweep_choice(82, side, wall), "stop")
        self.assertEqual(p.sweep_choice(55, wall, gap), "stop")
        self.assertEqual(p.sweep_choice(117, wall, gap), "stop")
        self.assertEqual(p.sweep_choice(117, [110] * 6, [107] * 6), "forward")

    def test_echo_quality(self):
        self.assertEqual(p.distance([70, 71, 72, 70, 73, -1, -1]), 70)
        for data in (
            [-1] * 7,
            [70] * 4 + [-1] * 3,
            [61, 150, 150, 150, 61, 61, 150],
            [150] * 6 + [29],
            [80] * 6 + [-2],
            [60] * 6 + [0],
            [60] * 6 + [float("nan")],
        ):
            self.assertIsNone(p.distance(data))

    def test_near_or_unsafe_never_go(self):
        for d in (None, -1, 0, 15, 55, 401):
            self.assertEqual(p.choose(d, 150, 130), "stop")
        for pair in ((None, 130), (130, None), (29, 180), (87, 79), (89, 90)):
            self.assertEqual(p.choose(66, *pair), "stop")

    def test_direction(self):
        for inputs, action in [
            ((66, 150, 60), "left"),
            ((66, 78, 140), "right"),
            ((86, 65, 65), "forward"),
            ((85, 94, 125), "right"),
        ]:
            self.assertEqual(p.choose(*inputs), action)

    def test_partial_side_echo_requires_fresh_consistent_batch(self):
        first = [110.62, 110.72, 110.69, 112.49, -1, -1, -1]
        for second, expected in [
            ([111] * 5 + [-1] * 2, 110.62),
            (first, None),
            ([160] * 7, None),
            ([110] * 6 + [22], None),
        ]:
            rig = object.__new__(p.Scout)
            rig.guard = Mock()
            rig.ping = Mock(side_effect=first + second)
            with redirect_stdout(StringIO()):
                self.assertEqual(rig.measure("左"), expected)
            self.assertEqual(rig.ping.call_count, 14)

    def test_close_missing_and_inconsistent_are_not_retried(self):
        for label, values in [
            ("正面", [110] * 4 + [-1] * 3),
            ("右", [-1] * 7),
            ("左", [130, 30, 130, 130, -1, -1, -1]),
            ("右", [110, 110, 210, 110, -1, -1, -1]),
        ]:
            rig = object.__new__(p.Scout)
            rig.guard = Mock()
            rig.ping = Mock(side_effect=values)
            with redirect_stdout(StringIO()):
                self.assertIsNone(rig.measure(label))
            self.assertEqual(rig.ping.call_count, 7)

    def test_emergency_guard(self):
        rig = object.__new__(p.Scout)
        rig.active = Mock()
        rig.sweeping = False
        rig.in_motion = True
        with patch.object(p.w.Rig, "ping", return_value=35):
            with self.assertRaises(p.Halt):
                rig.ping()


class Scenarios(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        output = redirect_stdout(StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)
        self.routes = Mock(return_value=[[1] * 8, [2] * 8])
        for ctx in (
            patch.multiple(
                p,
                HEAD_MARKER=root / "head",
                STOP_FILE=root / "stop",
                sleep=Mock(),
                route=self.routes,
            ),
            patch.multiple(p.w, STATE=root / "pose", stance=lambda t: [0] * 8),
        ):
            ctx.start()
            self.addCleanup(ctx.stop)
        self.rig = Mock()
        self.rig.yaw = 0
        self.rig.read.return_value = p.w.control.REFERENCE
        p.w.save_state("same", p.w.Trim())

    def go(self, data, count=1):
        self.rig.measure.side_effect = data
        return p.patrol(self.rig, "same", p.w.Trim(), count)

    def test_clear_then_near_no_extra_motion(self):
        result = self.go([145, 145, 140, 40], 3)
        self.assertEqual(result, ["forward"])
        self.rig.look.assert_not_called()
        self.assertEqual(self.rig.transition.call_count, 3)

    def test_both_turns_center_before_moving(self):
        for a, b, direction in [(130, 69, "left"), (82, 140, "right")]:
            self.rig.reset_mock()
            result = self.go([68, a, b, 69, 68, 120])
            self.assertEqual(result, [direction])
            self.assertEqual(
                self.rig.look.call_args_list,
                [call(p.YAW), call(0), call(-p.YAW), call(0)],
            )
            calls = [c[0] for c in self.rig.method_calls]
            self.assertLess(
                max(i for i, n in enumerate(calls) if n == "look"),
                calls.index("transition"),
            )
            self.assertFalse(p.HEAD_MARKER.exists())
            self.assertEqual(p.w.read_state("same"), p.w.Trim())

    def test_right_then_clear(self):
        self.assertEqual(
            self.go([70, 60, 160, 70, 70, 160, 145, 145, 145], 2), ["right", "forward"]
        )

    def test_turn_then_still_blocked(self):
        self.assertEqual(self.go([70, 60, 160, 70, 70, 72], 3), ["right"])
        self.assertEqual(self.rig.transition.call_count, 3)

    def test_missing_data_and_changed_scene(self):
        for data in (
            [None],
            [50],
            [120, 65],
            [68, 130, 65, 38],
            [70, None, 143, 70],
            [68, 110, None, 70],
            [80, 120, 70, 79, 43],
            [180, 180, 62],
        ):
            self.assertEqual(self.go(data), [])
            self.rig.transition.assert_not_called()
            self.assertFalse(p.HEAD_MARKER.exists())

    def test_scan_only(self):
        self.assertEqual(self.go([65, 72, 135, 65], 0), [])
        self.rig.transition.assert_not_called()

    def test_sweep_box_and_turn(self):
        self.rig.measure.side_effect = (
            [82, 82, 83, None, 135, 132, 129, 82] + [82] * 6 + [82, 82, 78]
        )
        self.assertEqual(
            p.patrol(self.rig, "same", p.w.Trim(), 1, wide=True, sweep=True), ["left"]
        )
        self.assertEqual(
            [a.args[0] for a in self.rig.look.call_args_list],
            [12, 20, 25, 29, 32, 35, 0, -12, -20, -25, -29, -32, -35, 0],
        )
        self.assertFalse(p.HEAD_MARKER.exists())

    def test_sweep_missing_left_is_not_open(self):
        self.rig.measure.side_effect = (
            [81.78, 82.35, None, None, None, None, None, 81.45] + [82] * 6 + [81.58]
        )
        self.assertEqual(
            p.patrol(self.rig, "same", p.w.Trim(), 1, wide=True, sweep=True), []
        )
        self.rig.transition.assert_not_called()
        self.assertEqual(self.rig.look.call_count, 14)

    def test_sweep_close_echo_goes_back_to_center(self):
        self.rig.measure.side_effect = [82, 82, 34]
        self.assertEqual(
            p.patrol(self.rig, "same", p.w.Trim(), 1, wide=True, sweep=True), []
        )
        self.rig.transition.assert_not_called()
        self.assertEqual(self.rig.look.call_args_list, [call(12), call(20), call(0)])

    def test_missing_left_echo_still_looks_right_then_centers(self):
        for wide, angle in [(False, 24), (True, 35)]:
            self.rig.reset_mock()
            self.rig.measure.side_effect = [81.9, None, 155, 81.7]
            self.assertEqual(p.patrol(self.rig, "same", p.w.Trim(), 1, wide=wide), [])
            self.assertEqual(
                self.rig.look.call_args_list,
                [call(angle), call(0), call(-angle), call(0)],
            )
            self.assertEqual(
                self.rig.measure.call_args_list,
                [call("正面"), call("左"), call("右"), call("正面に復帰")],
            )
            self.rig.transition.assert_not_called()
            self.assertFalse(p.HEAD_MARKER.exists())

    def test_close_left_stops_the_scan(self):
        self.assertEqual(self.go([72, 26]), [])
        self.assertEqual(self.rig.look.call_args_list, [call(p.YAW), call(0)])
        self.rig.transition.assert_not_called()

    def test_head_failure_blocks_reload(self):
        self.rig.look.side_effect = p.Halt("power")
        with self.assertRaises(p.Halt):
            self.go([70])
        self.assertTrue(p.HEAD_MARKER.exists())
        self.rig.transition.assert_not_called()

    def test_interrupted_step_invalidates_joint_state(self):
        self.rig.transition.side_effect = p.Halt("blocked")
        with self.assertRaises(p.Halt):
            self.go([130, 130, 130])
        with self.assertRaises(p.Halt):
            p.w.read_state("same")
        self.rig.adjust.assert_not_called()

    def test_stop_request_and_timeout(self):
        rig = object.__new__(p.Scout)
        rig.until = 0
        with self.assertRaises(p.Halt):
            rig.active()
        rig.until = float("inf")
        p.STOP_FILE.touch()
        with self.assertRaises(p.Halt):
            rig.active()

    def test_limit(self):
        for n in (-1, 4):
            with self.assertRaises(ValueError):
                self.go([], n)
        self.assertEqual(self.go([120] * 9, 3), ["forward"] * 3)

    def test_large_tilt(self):
        self.rig.read.return_value = (-9, 1)
        with self.assertRaises(p.Halt):
            self.go([130, 130, 130])
        self.rig.transition.assert_not_called()
