"""たこぱい 脚高さオフセット(mm)を滑らかに切り替えて姿勢を測定する校正用スクリプト。"""

import argparse
from contextlib import ExitStack
import fcntl
from math import cos, hypot, pi
import subprocess
from time import monotonic, sleep

from pidog.pidog import Pidog
from robot_hat import Servo
import tacopi_walk as w


def read_throttled():
    s = subprocess.check_output(
        ["vcgencmd", "get_throttled"], text=True, timeout=1
    ).strip()
    return s, int(s.split("=")[1], 16)


def angles_for_mm(mm4):
    feet = [[x, z + d] for (x, z), d in zip(w.control.BASE, mm4)]
    return w.validate(Pidog.legs_angle_calculation(feet), 78)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--from-mm", type=float, nargs=4, default=[2.0, 0.0, 0.0, 1.5], metavar=("FL", "FR", "RL", "RR"))
    p.add_argument("--to-mm", type=float, nargs=4, required=True, metavar=("FL", "FR", "RL", "RR"))
    p.add_argument("--frames", type=int, default=45)
    p.add_argument("--dt", type=float, default=0.025)
    args = p.parse_args()

    for label, mm in (("from", args.from_mm), ("to", args.to_mm)):
        if any(not (-15.0 <= v <= 20.0) for v in mm):
            raise ValueError(f"{label}-mm out of range (-15..20): {mm}")

    a0 = angles_for_mm(args.from_mm)
    a1 = angles_for_mm(args.to_mm)
    print("from_mm", args.from_mm, "angles", [round(x, 2) for x in a0], flush=True)
    print("to_mm  ", args.to_mm, "angles", [round(x, 2) for x in a1], flush=True)

    with ExitStack() as stack:
        lock = stack.enter_context((w.ROOT / ".posture.lock").open("a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        boot = w.BOOT_ID.read_text().strip()
        rig = w.Rig(stack)
        th0, val0 = read_throttled()
        mask = 0x5 if (val0 & 0x50000) else 0x10001
        print("start_throttled", th0, flush=True)
        min_v = 99.0

        def check_power():
            nonlocal min_v
            v = rig.voltage()
            min_v = min(min_v, v)
            _, val = read_throttled()
            if val & mask:
                raise w.Halt(f"低電圧/スロットル {hex(val)} V={v:.2f}")
            if v < 6.9:
                vs = sorted(rig.voltage() for _ in range(3))
                min_v = min(min_v, vs[1])
                if vs[1] < 6.9:
                    raise w.Halt(f"電圧低下 {vs[1]:.2f}V")
            return v

        def read_settled(label):
            sleep(0.5)
            prev = None
            for _ in range(6):
                rig.check_sensor()
                samples = []
                for _ in range(24):
                    samples.append(rig.raw())
                    sleep(0.015)
                v = check_power()
                try:
                    pose = w.control.settled(samples)
                except w.control.Unsettled:
                    prev = None
                    continue
                if prev is not None and w.delta(pose, prev) <= 0.35:
                    err = w.control.errors(pose)
                    print(
                        f"{label}: pose=({pose[0]:+.2f},{pose[1]:+.2f}) "
                        f"err=({err[0]:+.2f},{err[1]:+.2f}) |err|={hypot(*err):.2f} V={v:.3f}",
                        flush=True,
                    )
                    return pose
                prev = pose
            raise w.Halt(f"{label}: 静止を確認できない")

        read_settled("before")
        w.save_state(boot, None)

        servos = []
        for pin in w.PINS:
            servos.append(Servo(pin))
            check_power()
            sleep(0.06)

        for j in range(1, args.frames + 1):
            t0 = monotonic()
            f = (1 - cos(pi * j / args.frames)) / 2
            for s, x, y in zip(servos, a0, a1):
                s.angle(x + f * (y - x))
            if j % 5 == 0 or j == args.frames:
                check_power()
            sleep(max(0.0, args.dt - (monotonic() - t0)))

        read_settled("after")
        th1, _ = read_throttled()
        print(f"DONE to_mm={args.to_mm} min_V={min_v:.3f}V {th1}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (w.Halt, OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        raise SystemExit(f"停止  {exc}")
