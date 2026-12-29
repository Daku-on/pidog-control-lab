"""PiDog V1 たこぱい専用。引数なしでは計算のみ。すでに四足で立っている状態から使う。"""

import argparse
from contextlib import ExitStack
import fcntl
import json
from math import ceil, cos, pi, hypot
from pathlib import Path
from statistics import median
import struct
import subprocess
from time import monotonic, sleep

if __package__:
    from . import tacopi_posture as control
else:
    import tacopi_posture as control

DOWN_MM, PINS = control.DOWN_MM, control.PINS
Halt, Trim = control.Halt, control.Trim
ROOT = Path(__file__).resolve().parent
STATE = ROOT / ".posture.json"
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
RESULTS = {
    "within_band": "基準の範囲内",
    "travel_limit": "補正できる範囲の端で停止",
    "step_limit": "調整回数の上限で停止",
    "reverted": "改善を確認できず直前の指令に戻した",
    "stop_during_return": "戻す途中で傾きが増えたので停止",
    "settled_after_shift": "目標を通過または大きく変化したので停止",
    "drift_after_settling": "最終確認で基準の範囲を外れた",
}


def angles(coords):
    from pidog.pidog import Pidog

    if len(coords) != 4:
        raise ValueError("Expected four feet")
    return Pidog.legs_angle_calculation(
        [[x, z + d] for (x, z), d in zip(coords, DOWN_MM)]
    )


def validate(row, limit):
    if len(row) != 8 or not all(abs(x) < limit for x in row):
        raise Halt("脚の目標角が範囲外")
    return row


def stance(trim):
    from pidog.pidog import Pidog

    if tuple(Pidog.DEFAULT_LEGS_PINS) != PINS:
        raise Halt("脚の配線設定が違う")
    return validate(Pidog.legs_angle_calculation(trim.feet()), 78)


def trajectory(short):
    from pidog.walk import Walk

    class Short(Walk):
        LEG_STEP_WIDTH = 40
        LEG_STEP_HEIGHT = 10

    gait = Short if short else Walk
    path = [
        validate(angles(c), 85 if short else 90)
        for c in gait(Walk.FORWARD, Walk.STRAIGHT).get_coords()
    ]
    if len(path) != 49 or any(delta(a, b) >= 26 for a, b in zip(path, path[1:])):
        raise Halt("歩行データが想定と違う")
    return path


def delta(a, b):
    return max(abs(x - y) for x, y in zip(a, b))


def read_state(boot, adopt=False):
    if adopt:
        return Trim()
    if not STATE.exists():
        raise Halt("立ち姿勢が未登録")
    saved = json.loads(STATE.read_text())
    if saved.get("boot") != boot or saved.get("mode") != "standing":
        raise Halt("再起動または動作中断後。既知の立ち姿勢に戻してから再登録する")
    return Trim(*saved["trim"])


def save_state(boot, trim):
    obj = {"boot": boot, "mode": "moving" if trim is None else "standing"}
    if trim is not None:
        obj["trim"] = [trim.right, trim.front]
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj) + "\n")
    tmp.replace(STATE)


class Rig:
    """ロボット全体の初期化を避け、使う機器だけを開く。"""

    def __init__(self, stack):
        from smbus2 import SMBus
        from robot_hat.device import get_battery_voltage

        self.bus = stack.enter_context(SMBus(1))
        self.voltage = get_battery_voltage
        self.servos = None
        self.sonar = None
        self.last_ping = 0
        self.last_power = 0
        self.check_sensor()

    def check_sensor(self):
        if (
            self.bus.read_byte_data(0x36, 15) != 0x61
            or self.bus.read_byte_data(0x36, 0x25) != 5
        ):
            raise Halt("姿勢センサー未準備またはレンジ違い")

    def raw(self):
        return struct.unpack("<hhh", bytes(self.bus.read_i2c_block_data(0x36, 0, 6)))

    def power(self, start=False):
        v = median(self.voltage() for _ in range(3))
        if not (7.5 if start else 6.9) <= v <= 8.6:
            raise Halt(f"電圧範囲外 {v:.2f}V")
        if start or monotonic() - self.last_power > 0.35:
            status = subprocess.check_output(
                ["vcgencmd", "get_throttled"], text=True, timeout=1
            )
            if int(status.split("=")[1], 16) & 0x10001:
                raise Halt("ラズパイの低電圧記録あり")
            self.last_power = monotonic()
        return v

    def read(self):
        sleep(0.55)
        prev = None
        for _ in range(6):
            self.check_sensor()
            samples = []
            for _ in range(24):
                samples.append(self.raw())
                sleep(0.015)
            v = self.power(start=True)
            try:
                pose = control.settled(samples)
            except control.Unsettled:
                prev = None
                continue
            if prev is not None and delta(pose, prev) <= 0.35:
                print("静止  横 %+.2f°  前後 %+.2f°  %.2fV" % (*pose, v), flush=True)
                return pose
            prev = pose
        raise Halt("続けて測った姿勢が安定しない")

    def open_sonar(self, stack):
        from robot_hat import Pin, Ultrasonic

        self.sonar = Ultrasonic(
            Pin("D1"), Pin("D0", mode=Pin.IN, pull=Pin.PULL_DOWN), timeout=0.03
        )
        stack.callback(self.sonar.close)
        sleep(0.1)

    def ping(self):
        sleep(max(0, 0.082 - (monotonic() - self.last_ping)))
        self.last_ping = monotonic()
        return self.sonar._read()

    def clearance(self):
        values = [self.ping() for _ in range(7)]
        valid = [d for d in values if 2 <= d <= 400]
        print("前方 cm", values, flush=True)
        if len(valid) < 5 or min(valid) <= 32 or median(valid) <= 50:
            raise Halt("前方の余裕を確認できない")

    def guard(self, walking):
        raw = self.raw()
        if raw[0] >= 0 or not 12000 < hypot(*raw) < 41000:
            raise Halt("加速度異常")
        pose = control.inclination(*raw)
        control.errors(pose)
        v = self.power()
        if walking and monotonic() - self.last_ping > 0.22:
            d = self.ping()
            if not 2 <= d <= 400:
                d = self.ping()
            if not 30 <= d <= 400:
                raise Halt(f"前方距離異常 {d}cm")
        return pose, v

    def transition(self, a, b, n, walking=False):
        validate(a, 90)
        validate(b, 90)
        self.guard(walking)
        if self.servos is None:
            from robot_hat import Servo

            self.servos = [Servo(p) for p in PINS]
        for j in range(1, n + 1):
            start = monotonic()
            if j % 5 == 0:
                self.guard(walking)
            f = (1 - cos(pi * j / n)) / 2
            for servo, x, y in zip(self.servos, a, b):
                servo.angle(x + f * (y - x))
            sleep(max(0, 0.022 - (monotonic() - start)))

    def adjust(self, a, b):
        row, target = stance(a), stance(b)
        if (
            delta(row, target) > 3
            or max(abs(x - y) for x, y in zip(a.offsets(), b.offsets())) > 1.00001
        ):
            raise Halt("1回の調整幅が大きすぎる")
        print(
            "足先の追加量 mm（左前・右前・左後・右後）",
            [round(x, 2) for x in b.offsets()],
            flush=True,
        )
        self.transition(row, target, 16)


def walk(rig, initial, path, cycles):
    if cycles not in (1, 2):
        raise ValueError("cycles")
    rig.transition(stance(initial), path[0], 54, True)
    for cycle in range(cycles):
        if cycle:
            rig.transition(path[-1], path[0], 3, True)
        for a, b in zip(path, path[1:]):
            rig.transition(a, b, max(3, ceil(delta(a, b) / 3)), True)
        print("歩行周期完了", cycle + 1, flush=True)
        if cycle + 1 < cycles:
            pose, v = rig.guard(True)
            dist = [rig.ping(), rig.ping()]
            if (
                not all(50 <= d <= 400 for d in dist)
                or v < 7.4
                or max(map(abs, control.errors(pose))) > 7
            ):
                print("2周期目を省略", flush=True)
                break
    rig.transition(path[-1], stance(Trim()), 54, True)
    # 脚を基準位置に戻して揺れが収まってから測る。
    sleep(1.8)


def run(cycles=0, short=False, adopt=False, steps=control.MAX_STEPS, check_only=False):
    if cycles not in (0, 1, 2) or (adopt and cycles):
        raise Halt("姿勢の登録と歩行を同時に実行できない")
    with ExitStack() as stack:
        lock = stack.enter_context((ROOT / ".posture.lock").open("a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        boot = BOOT_ID.read_text().strip()
        rig = Rig(stack)
        pose = rig.read()
        if check_only:
            print("基準との差", control.errors(pose))
            return
        initial = read_state(boot, adopt)
        err = control.standing_errors(pose)
        if cycles and max(map(abs, err)) > 2.5:
            raise Halt("開始時の傾きが大きい。歩行前に四足の接地を確認する")
        stance(initial)
        if cycles:
            path = trajectory(short)
            rig.open_sonar(stack)
            rig.clearance()
            save_state(boot, None)
            walk(rig, initial, path, cycles)
            initial = Trim()
        else:
            save_state(boot, None)

        # 歩行直後は荷重が遅れて移ることがある。初めから基準内なら
        # もう一度静止を確認し、その時点の値から1回だけ制御を開始する。
        def measure_after_walk():
            nonlocal first
            current = rig.read()
            if first:
                first = False
                if max(map(abs, control.standing_errors(current))) <= control.BAND:
                    sleep(1.5)
                    current = rig.read()
            return current

        first = bool(cycles)
        result, reason = control.correct(measure_after_walk, rig.adjust, initial, steps)
        sleep(1.5)
        final = control.standing_errors(rig.read())
        if reason == "within_band" and max(map(abs, final)) > control.BAND:
            reason = "drift_after_settling"
        save_state(boot, result)
        print(
            "終了",
            RESULTS[reason],
            result,
            "基準との差  横 %+.2f°  前後 %+.2f°" % final,
            flush=True,
        )
        return result, reason


def walk_once():
    return run(cycles=1, short=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    modes = cli.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="姿勢を測るだけ")
    modes.add_argument("--balance", action="store_true", help="立ち姿勢を調整")
    modes.add_argument(
        "--walk", action="store_true", help="従来の短い歩幅で1周期と姿勢調整"
    )
    modes.add_argument(
        "--forward", type=int, choices=(1, 2), help="公式歩幅で1〜2周期と姿勢調整"
    )
    cli.add_argument(
        "--from-stand", action="store_true", help="既知の基準立位から登録し直す"
    )
    cli.add_argument("--one-step", action="store_true", help="補正は最大1回")
    args = cli.parse_args()
    if (args.from_stand or args.one_step) and not args.balance:
        cli.error("登録または1回の調整は --balance と併用")
    if args.check or args.balance or args.walk or args.forward:
        outcome = run(
            args.forward or int(args.walk),
            args.walk,
            args.from_stand,
            1 if args.one_step else control.MAX_STEPS,
            args.check,
        )
        if outcome is not None and outcome[1] != "within_band":
            raise SystemExit(2)
    else:
        print("計算のみ。基準の足先 mm", Trim().feet())


if __name__ == "__main__":
    try:
        main()
    except (Halt, OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"停止  {exc}")
