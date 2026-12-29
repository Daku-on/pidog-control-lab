"""実機のモジュールを読み込まずに姿勢制御と歩行の順序を検証する。"""

import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from src import tacopi_posture as c
from src import tacopi_walk as w


def pose(roll=0, pitch=0):
    return c.REFERENCE[0] + roll, c.REFERENCE[1] + pitch


class Controller(unittest.TestCase):
    def test_axis_and_leg_order(self):
        self.assertEqual(c.propose(c.Trim(), (-9.72, -3.33)).offsets(), (-1, 1, -1, 1))
        self.assertEqual(c.propose(c.Trim(), pose(0, -3)).offsets(), (1, 1, -1, -1))
        self.assertEqual(
            c.Trim(1, 0).feet(), [[-15, 96], [-15, 96], [5, 89], [5, 92.5]]
        )

    def test_deadband_no_writes(self):
        move = Mock()
        initial = c.Trim(1, 2)
        self.assertEqual(
            c.correct(lambda: pose(0.9, -0.9), move, initial), (initial, "within_band")
        )
        move.assert_not_called()

    def test_converges_for_four_directions(self):
        for r, p in [(-3, -3), (-3, 3), (3, 3), (3, -3)]:
            history = [c.Trim()]

            def read():
                t = history[-1]
                return pose(r + 1.1 * t.right, p + t.front)

            def move(a, b):
                self.assertEqual(a, history[-1])
                self.assertLessEqual(w.delta(a.offsets(), b.offsets()), 1.00001)
                self.assertAlmostEqual(sum(b.offsets()), 0)
                history.append(b)

            t, reason = c.correct(read, move)
            self.assertEqual(reason, "within_band")
            self.assertEqual(t, history[-1])
            self.assertLessEqual(max(map(abs, c.errors(read()))), c.BAND)

    def test_worse_ineffective_or_other_axis_worse_reverts(self):
        for second in (pose(-4), pose(-3), pose(-2, 4)):
            read = Mock(side_effect=[pose(-3), second, pose(-3)])
            moves = []
            t, reason = c.correct(read, lambda a, b: moves.append(b))
            self.assertEqual((t, reason), (c.Trim(), "reverted"))
            self.assertEqual(moves, [c.Trim(1, 0), c.Trim()])

    def test_invalid_or_unsafe_reading_means_no_further_motion(self):
        for bad in (c.Halt("sensor"), pose(9), (float("nan"), 0), (0, 19)):
            move = Mock()
            with self.assertRaises(c.Halt):
                c.correct(Mock(side_effect=[pose(-3), bad]), move)
            self.assertEqual(move.call_count, 1)

    def test_measured_overshoot_does_not_chase_target(self):
        move = Mock()
        read = Mock(side_effect=[(-9.73, -3.24), (-2.76, 0.78)])
        self.assertEqual(c.correct(read, move), (c.Trim(1), "settled_after_shift"))
        move.assert_called_once()

    def test_one_extra_increment_only_if_no_measurable_response(self):
        reads = [(-9.62, -2.91), (-9.53, -3.01), (-9.62, -2.94)]
        moves = []
        result = c.correct(
            Mock(side_effect=reads + [pose()]), lambda a, b: moves.append(b.right)
        )
        self.assertEqual((moves, result), ([1, 2], (c.Trim(2), "within_band")))
        moves.clear()
        result = c.correct(
            Mock(side_effect=reads + [reads[0]] * 3), lambda a, b: moves.append(b.right)
        )
        self.assertEqual((moves, result), ([1, 2, 1, 0], (c.Trim(), "reverted")))

    def test_no_extra_increment_if_delayed_response_or_worsening(self):
        for readings, expected in [
            ([pose(-5), pose(-5), pose()], [1]),
            ([pose(-5), pose(-5.5), pose(-5)], [1, 0]),
        ]:
            moves = []
            c.correct(Mock(side_effect=readings), lambda a, b: moves.append(b.right))
            self.assertEqual(moves, expected)

    def test_travel_and_step_limits(self):
        for invalid in (7, float("nan")):
            with self.assertRaises(c.Halt):
                c.Trim(invalid)
        self.assertEqual(
            c.correct(lambda: pose(-3), self.fail, c.Trim(4, 2))[1], "travel_limit"
        )
        move = Mock()
        self.assertEqual(
            c.correct(Mock(side_effect=[pose(-5), pose(-4)]), move, steps=1)[1],
            "step_limit",
        )
        move.assert_called_once()

    def test_sensor_quality(self):
        ok = (-26500, -255, 2000)
        self.assertLess(w.delta(c.settled([ok] * 24), c.REFERENCE), 0.03)
        for data in ([ok] * 5, [(0, 0, 0)] * 24, [ok, (-26500, -255, 3500)] * 12):
            with self.assertRaises(c.Halt):
                c.settled(data)

    @patch.object(w, "sleep")
    def test_drift_without_settling(self, _sleep):
        rig = object.__new__(w.Rig)
        rig.check_sensor = Mock()
        rig.power = Mock(return_value=8.0)
        rig.raw = Mock(
            side_effect=[
                (-26500, -255, z) for z in range(2000, 4400, 400) for _ in range(24)
            ]
        )
        with self.assertRaises(c.Halt):
            rig.read()

    @patch.object(w, "sleep")
    def test_waits_out_brief_vibration(self, _sleep):
        rig = object.__new__(w.Rig)
        rig.check_sensor = Mock()
        rig.power = Mock(return_value=8.0)
        ok = (-26500, -255, 2000)
        rig.raw = Mock(side_effect=[ok, (-26500, -255, 3500)] * 12 + [ok] * 48)
        with redirect_stdout(StringIO()):
            self.assertLess(w.delta(c.REFERENCE, rig.read()), 0.03)
        self.assertEqual(rig.raw.call_count, 72)

    def test_obstacle_or_no_echo(self):
        rig = object.__new__(w.Rig)
        with redirect_stdout(StringIO()):
            for data in ([70] * 6 + [25], [-1] * 7, [43] * 7):
                rig.ping = Mock(side_effect=data)
                with self.assertRaises(c.Halt):
                    rig.clearance()

    def test_voltage_blocks_motion(self):
        rig = object.__new__(w.Rig)
        rig.voltage = Mock(return_value=6.59)
        with self.assertRaises(c.Halt):
            rig.power()


class Walking(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        boot = root / "boot"
        boot.write_text("A")
        self.rig = Mock()
        self.rig.guard.return_value = (pose(), 8)
        self.rig.ping.return_value = 70
        self.rig.read.return_value = pose()
        st = patch.multiple(
            w,
            ROOT=root,
            STATE=root / "state",
            BOOT_ID=boot,
            Rig=Mock(return_value=self.rig),
            sleep=Mock(),
            stance=lambda t: [t.right] * 8,
            trajectory=lambda short: [[1] * 8, [2] * 8],
        )
        st.start()
        self.addCleanup(st.stop)
        out = redirect_stdout(StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)

    def test_automatic_correction_once_after_last_cycle(self):
        w.save_state("A", c.Trim(-1))
        self.rig.read.side_effect = [pose(), pose(-2), pose(-1), pose(-1)]
        self.assertEqual(w.run(cycles=2), (c.Trim(1), "within_band"))
        self.assertEqual(self.rig.transition.call_count, 5)
        self.assertEqual(self.rig.transition.call_args_list[0].args[0], [-1] * 8)
        self.assertEqual(self.rig.transition.call_args_list[-1].args[1], [0] * 8)
        self.rig.adjust.assert_called_once_with(c.Trim(), c.Trim(1))
        self.assertEqual(w.read_state("A"), c.Trim(1))
        names = [call[0] for call in self.rig.method_calls]
        self.assertEqual(names[-5:], ["transition", "read", "adjust", "read", "read"])

    def test_no_motion_when_unknown_interrupted_or_rebooted(self):
        for state in [None, ("A", None), ("B", c.Trim())]:
            if state:
                w.save_state(*state)
            with self.assertRaises(c.Halt):
                w.run(cycles=1)
        self.rig.transition.assert_not_called()
        self.rig.adjust.assert_not_called()

    def test_delay_after_walking_can_reveal_drift(self):
        w.save_state("A", c.Trim())
        self.rig.read.side_effect = [pose(), pose(), pose(-2), pose(-1), pose(-1)]
        self.assertEqual(w.run(cycles=1), (c.Trim(1), "within_band"))
        self.rig.adjust.assert_called_once_with(c.Trim(), c.Trim(1))

    def test_no_adjustment_for_stable_walk(self):
        w.save_state("A", c.Trim())
        self.assertEqual(w.run(cycles=1), (c.Trim(), "within_band"))
        self.rig.adjust.assert_not_called()

    def test_tilt_does_not_trigger_walk(self):
        w.save_state("A", c.Trim())
        self.rig.read.return_value = pose(-4)
        with self.assertRaises(c.Halt):
            w.run(cycles=1)
        self.rig.transition.assert_not_called()

    def test_new_drift_at_final_check_is_reported(self):
        w.save_state("A", c.Trim())
        self.rig.read.side_effect = [pose(), pose(-2), pose(-1), pose(-2)]
        self.assertEqual(w.run(cycles=1), (c.Trim(1), "drift_after_settling"))
        self.rig.adjust.assert_called_once()

    def test_failed_move_disallows_next_walk(self):
        w.save_state("A", c.Trim())
        self.rig.transition.side_effect = c.Halt("power")
        with self.assertRaises(c.Halt):
            w.run(cycles=1)
        with self.assertRaises(c.Halt):
            w.read_state("A")
        self.rig.adjust.assert_not_called()

    def test_check_cannot_adopt_or_move(self):
        w.run(check_only=True)
        self.rig.transition.assert_not_called()
        self.rig.adjust.assert_not_called()
        self.assertFalse(w.STATE.exists())

    def test_clearance_blocks_walk_without_invalidating_stance(self):
        w.save_state("A", c.Trim())
        self.rig.clearance.side_effect = c.Halt("blocked")
        with self.assertRaises(c.Halt):
            w.run(cycles=1)
        self.rig.transition.assert_not_called()
        self.assertEqual(w.read_state("A"), c.Trim())
