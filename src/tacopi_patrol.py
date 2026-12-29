"""たこぱい専用。前を測り、必要なときだけ首を左右に向ける短い自律歩行。"""

import argparse
from contextlib import ExitStack
import fcntl
from math import ceil, cos, isfinite, pi
from statistics import median
import subprocess
from time import monotonic, sleep

if __package__:
    from . import tacopi_walk as w
else:
    import tacopi_walk as w

Halt = w.Halt
YAW = 24  # P4の正方向は犬から見て左
WIDE_YAW = 35
SWEEP = (8, 16, 20, YAW)
WIDE_SWEEP = (12, 20, 25, 29, 32, WIDE_YAW)
STOP_CM, STRAIGHT_CM, SIDE_CM = 55, 85, 100
MAX_ACTIONS = 3
STOP_FILE = w.ROOT / ".patrol-stop"
HEAD_MARKER = w.ROOT / ".patrol-head-active"
NAMES = {"forward": "前進", "left": "左旋回", "right": "右旋回", "stop": "停止"}


def distance(values):
    """単位はcm。遠い反射を近い反射より優先しない。"""
    if len(values) != 7 or any(
        not isfinite(v) or (v != -1 and not 2 <= v <= 400) for v in values
    ):
        return None
    valid = [v for v in values if v != -1]
    if len(valid) < 5 or max(valid) - min(valid) > max(10, 0.20 * median(valid)):
        return None
    return min(valid)


def choose(front, left=None, right=None):
    if front is None or not STOP_CM < front <= 400:
        return "stop"
    if front > STRAIGHT_CM:
        return "forward"
    if left is None or right is None or not all(30 < d <= 400 for d in (left, right)):
        return "stop"
    if max(left, right) < SIDE_CM or max(left, right) < front + 20:
        return "stop"
    return "left" if left >= right else "right"


def stable_pair(first, second):
    if first is None or second is None or abs(first - second) > max(10, 0.15 * first):
        return None
    return min(first, second)


def sweep_choice(front, left, right):
    """左右は内側から外側の順。欠測をまたいだ組や単独の遠い値を使わない。"""
    if front is None or not STOP_CM < front <= 400:
        return "stop"
    if not left or len(left) != len(right):
        return "stop"
    for side in (left, right):
        if side[0] is None or any(
            d is not None and not STOP_CM < d <= 400 for d in side
        ):
            return "stop"
    if front > STRAIGHT_CM:
        return "forward" if min(left[0], right[0]) > STRAIGHT_CM else "stop"

    def score(side):
        best = 0
        for a, b in zip(side, side[1:]):
            if a is None or b is None:
                continue
            if min(a, b) >= max(SIDE_CM, front + 20):
                best = max(best, min(a, b))
        return best

    l_gap, r_gap = score(left), score(right)
    if max(l_gap, r_gap) == 0:
        return "stop"
    return "left" if l_gap >= r_gap else "right"


def route(direction):
    """直進は10周期を完了した軌道。旋回は内側を短くした公式の歩容。"""
    if direction == "forward":
        return w.trajectory(False)
    from pidog.walk import Walk

    class GentleTurn(Walk):
        LEG_STEP_WIDTH = 60
        LEG_STEP_HEIGHT = 16

    side = {"left": Walk.LEFT, "right": Walk.RIGHT}[direction]
    gait = GentleTurn(Walk.FORWARD, side)
    rows = [w.validate(w.angles(c), 88) for c in gait.get_coords()]
    if len(rows) != 49 or any(w.delta(a, b) >= 26 for a, b in zip(rows, rows[1:])):
        raise Halt("旋回の角度変化が想定外")
    return rows


class Scout(w.Rig):
    def __init__(self, stack):
        super().__init__(stack)
        self.yaw = 0
        self.head = None
        self.in_motion = False
        self.sweeping = False
        self.near = False
        self.until = monotonic() + 105
        self.open_sonar(stack)

    def active(self):
        if STOP_FILE.exists() or monotonic() >= self.until:
            raise Halt("停止要求または制限時間")

    def guard(self, walking):
        self.active()
        self.in_motion = walking
        try:
            return super().guard(walking)
        finally:
            self.in_motion = False

    def ping(self):
        self.active()
        cm = super().ping()
        if self.sweeping and cm != -1 and not STOP_CM < cm <= 400:
            self.near = True
        if self.in_motion and cm != -1 and not 40 < cm <= 400:
            raise Halt(f"歩行中に近距離または異常を検出 {cm}cm")
        return cm

    def measure(self, label):
        self.guard(False)
        values = [self.ping() for _ in range(7)]
        d = distance(values)
        print(label, values, "cm", "採用値", d, flush=True)
        # 首を止めた直後、遠くの反射だけが一部欠けた場合に限り、同じ向きでもう1組。
        # 近い反射、異常値、ばらつきの大きい組を捨てて都合のよい距離を選ばない。
        known = [v for v in values if v != -1]
        if (
            label in ("左", "右")
            and 3 <= len(known) <= 4
            and all(SIDE_CM <= v <= 400 for v in known)
            and max(known) - min(known) <= 10
        ):
            self.guard(False)
            extra = [self.ping() for _ in range(7)]
            d = stable_pair(min(known), distance(extra))
            print(label, "再測定", extra, "cm", "採用値", d, flush=True)
        return d

    def look(self, angle):
        if abs(angle) not in (0, *SWEEP, *WIDE_SWEEP):
            raise Halt("首の範囲外")
        self.guard(False)
        if self.head is None:
            from pidog.pidog import Pidog
            from robot_hat import Servo

            if tuple(Pidog.DEFAULT_HEAD_PINS) != (4, 6, 5):
                raise Halt("首の配線設定が違う")
            self.head = Servo(4)
        start = self.yaw
        frames = max(1, ceil(abs(angle - start) * 1.3))
        for i in range(1, frames + 1):
            if i % 4 == 1:
                self.guard(False)
            self.head.angle(start + (angle - start) * (1 - cos(pi * i / frames)) / 2)
            sleep(0.025)
        self.yaw = angle
        sleep(0.4)
        self.guard(False)


def inspect_sweep(rig, wide):
    angles = WIDE_SWEEP if wide else SWEEP
    front = rig.measure("正面")
    if front is None or front <= STOP_CM:
        return "stop"
    sides = []
    rig.near = False
    rig.sweeping = True
    for label, sign in (("左", 1), ("右", -1)):
        values = []
        HEAD_MARKER.touch(exist_ok=False)
        for angle in angles:
            rig.look(sign * angle)
            print(label, angle, "度", flush=True)
            d = rig.measure(label)
            values.append(d)
            if rig.near or (d is not None and d <= STOP_CM):
                rig.near = True
                break
        rig.look(0)
        HEAD_MARKER.unlink()
        sides.append(values)
        if rig.near:
            print("近い反応または異常値を検出", flush=True)
            return "stop"
        front = stable_pair(front, rig.measure("正面に復帰"))
        if rig.near or front is None or front <= STOP_CM:
            return "stop"
    rig.sweeping = False
    return sweep_choice(front, *sides)


def inspect_route(rig, force=False, wide=False):
    yaw = WIDE_YAW if wide else YAW
    front = rig.measure("正面")
    if front is None or front <= STOP_CM:
        return "stop"
    if front > STRAIGHT_CM and not force:
        other = rig.measure("正面を再確認")
        return choose(stable_pair(front, other))
    # センサー異常・中断時には首を勝手に動かさず、次回も正面と仮定しない。
    HEAD_MARKER.touch(exist_ok=False)
    rig.look(yaw)
    left = rig.measure("左")
    rig.look(0)
    # 反射が返らない側は「不明」。進行は許可しないが、反対側も調べる。
    # 近距離が実測されたときだけ、この段階で首振りを切り上げる。
    if left is not None and left <= 30:
        HEAD_MARKER.unlink()
        return "stop"
    rig.look(-yaw)
    right = rig.measure("右")
    rig.look(0)
    HEAD_MARKER.unlink()
    check = rig.measure("正面に復帰")
    front = stable_pair(front, check)
    return choose(front, left, right)


def stable(rig):
    pose = rig.read()
    if max(map(abs, w.control.standing_errors(pose))) > 2.5:
        raise Halt("歩き出すには傾きが大きい")
    return pose


def stride(rig, trim, rows):
    if rig.yaw != 0:
        raise Halt("首が正面に戻っていない")
    rig.transition(w.stance(trim), rows[0], 72, True)
    for a, b in zip(rows, rows[1:]):
        rig.transition(a, b, max(4, ceil(w.delta(a, b) / 2.4)), True)
    rig.transition(rows[-1], w.stance(w.Trim()), 72, True)


def patrol(rig, boot, trim, count, wide=False, sweep=False):
    if type(count) is not int or not 0 <= count <= MAX_ACTIONS:
        raise ValueError("動作回数が範囲外")
    actions = []
    for _ in range(max(1, count)):
        stable(rig)
        action = (
            inspect_sweep(rig, wide)
            if sweep
            else inspect_route(rig, force=count == 0, wide=wide)
        )
        print("判断", NAMES[action], flush=True)
        if not count or action == "stop":
            break
        # 同じ場所で旋回を繰り返さない。
        if actions and actions[-1] != "forward" and action != "forward":
            print("旋回後も正面に障害物があるため停止", flush=True)
            break
        rows = route(action)
        stable(rig)
        last = rig.measure("出発前")
        threshold = STRAIGHT_CM if action == "forward" else STOP_CM
        if (
            last is None
            or last <= threshold
            or (action != "forward" and last > STRAIGHT_CM)
        ):
            print("出発前に進路が変わったため停止", flush=True)
            break
        rig.guard(False)
        w.save_state(boot, None)
        stride(rig, trim, rows)
        actions.append(action)
        print("立位に復帰", len(actions), NAMES[action], flush=True)
        sleep(1.8)
        w.control.standing_errors(rig.read())
        trim, reason = w.control.correct(rig.read, rig.adjust, w.Trim())
        final = w.control.standing_errors(rig.read())
        w.save_state(boot, trim)
        print(
            "姿勢",
            w.RESULTS[reason],
            "目標との差",
            tuple(round(x, 2) for x in final),
            flush=True,
        )
        if reason != "within_band" or max(map(abs, final)) > w.control.BAND:
            print("姿勢を再確認するため終了", flush=True)
            break
        if action != "forward":
            after = rig.measure("旋回後の正面")
            if after is None or after <= STRAIGHT_CM:
                print("旋回後の直進は見送り", flush=True)
                break
    return actions


def execute(count, wide=False, sweep=False):
    with ExitStack() as stack:
        lock = stack.enter_context((w.ROOT / ".posture.lock").open("a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        boot = w.BOOT_ID.read_text().strip()
        if HEAD_MARKER.exists():
            raise Halt("前回の首振りが中断。首を正面に戻してから再確認")
        if STOP_FILE.exists():
            raise Halt("停止要求が残っています。周囲を確認してから --clear-stop")
        trim = w.read_state(boot)
        rig = Scout(stack)
        actions = patrol(rig, boot, trim, count, wide=wide, sweep=sweep)
        print("終了", len(actions), "周期", [NAMES[a] for a in actions], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sweep",
        action="store_true",
        help="首を段階的に振って隣接する方向の距離を比較",
    )
    parser.add_argument(
        "--wide",
        action="store_true",
        help="ケーブルに余裕があるときだけ、左右35度まで確認",
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--run", type=int, choices=range(1, MAX_ACTIONS + 1), help="自律歩行の上限周期"
    )
    modes.add_argument(
        "--scan", action="store_true", help="首の左右確認と判断だけを試す"
    )
    modes.add_argument(
        "--stop", action="store_true", help="動作中の自律歩行に停止を要求"
    )
    modes.add_argument(
        "--clear-stop", action="store_true", help="停止要求のみ解除。歩き出さない"
    )
    args = parser.parse_args()
    if (args.wide or args.sweep) and not (args.scan or args.run):
        parser.error("--wide と --sweep は --scan または --run と併用")
    if args.stop:
        STOP_FILE.touch()
        print("停止を要求しました")
    elif args.clear_stop:
        with (w.ROOT / ".posture.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            STOP_FILE.unlink(missing_ok=True)
    elif args.scan or args.run:
        execute(args.run or 0, wide=args.wide, sweep=args.sweep)
    else:
        print("計算のみ。正面65cm・左140cm・右60cmの判断", NAMES[choose(65, 140, 60)])


if __name__ == "__main__":
    try:
        main()
    except (
        Halt,
        OSError,
        ValueError,
        subprocess.SubprocessError,
        KeyboardInterrupt,
    ) as exc:
        raise SystemExit(f"停止  {exc}")
