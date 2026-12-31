"""たこぱい 音声コマンド用の安全動作ランナー（forward/back/left/right/stand/sit）。
tacopi_posture.py の DOWN_MM と直進トリム right_scale=0.915 を使用する。
"""

import argparse
from contextlib import ExitStack
import fcntl
import json
from math import ceil, cos, hypot, pi
import signal
import subprocess
import sys
from time import monotonic, sleep

from pidog.walk import Walk
import tacopi_walk as w

FALL_DEG = 28.0
STOP_CM = 35.0
MIN_RUN_V = 6.9
MIN_START_V = 7.4
SIT_ANGLES = [30.0, 60.0, -30.0, -60.0, 80.0, -45.0, -80.0, 45.0]
PAW_SEQ = (
    [30.0, 60.0, -20.0, 65.0, 80.0, -45.0, -80.0, 38.0],  # up (FR)
    [30.0, 60.0, 10.0, -25.0, 80.0, -45.0, -80.0, 38.0],  # shake A
    [30.0, 60.0, 10.0, -35.0, 80.0, -45.0, -80.0, 38.0],  # shake B
    [30.0, 60.0, -40.0, 30.0, 80.0, -45.0, -80.0, 38.0],  # withdraw
)
OKAWARI_SEQ = (
    [20.0, -65.0, -30.0, -60.0, 80.0, -38.0, -80.0, 45.0],  # up (FL)
    [-10.0, 25.0, -30.0, -60.0, 80.0, -38.0, -80.0, 45.0],  # shake A
    [-10.0, 35.0, -30.0, -60.0, 80.0, -38.0, -80.0, 45.0],  # shake B
    [40.0, -30.0, -30.0, -60.0, 80.0, -38.0, -80.0, 45.0],  # withdraw
)
HIGH_FIVE_SEQ = (
    [30.0, 60.0, 50.0, 30.0, 80.0, -45.0, -80.0, 38.0],  # up
    [30.0, 60.0, 70.0, -50.0, 80.0, -45.0, -80.0, 38.0],  # clap down
    [30.0, 60.0, -40.0, 30.0, 80.0, -45.0, -80.0, 38.0],  # withdraw
)


def read_throttled():
    s = subprocess.check_output(
        ["vcgencmd", "get_throttled"], text=True, timeout=1
    ).strip()
    return s, int(s.split("=")[1], 16)


def read_posture_mode(boot):
    if not w.STATE.exists():
        return "unknown"
    try:
        saved = json.loads(w.STATE.read_text())
    except Exception:
        return "unknown"
    if saved.get("boot") != boot:
        return "unknown"
    return str(saved.get("mode", "unknown"))


def save_mode(boot, mode):
    obj = {"boot": boot, "mode": mode}
    if mode == "standing":
        obj["trim"] = [0.0, 0.0]
    tmp = w.STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj) + "\n")
    tmp.replace(w.STATE)


def build_walk_path(action, right_scale=0.915, left_scale=1.0):
    if action in ("forward", "back"):
        middle = [left_scale, right_scale, left_scale, right_scale]

        class TrimmedWalk(Walk):
            LEG_STEP_SCALES_MIDDLE = middle
            LEG_STEP_SCALES = [
                Walk.LEG_STEP_SCALES_LEFT,
                middle,
                Walk.LEG_STEP_SCALES_RIGHT,
            ]

        path = [
            w.validate(w.angles(c), 90)
            for c in TrimmedWalk(Walk.FORWARD, Walk.STRAIGHT).get_coords()
        ]
        if action == "back":
            path = list(reversed(path))
        return path

    if action in ("left", "right"):

        class GentleTurn(Walk):
            LEG_STEP_WIDTH = 60
            LEG_STEP_HEIGHT = 16

        side = Walk.LEFT if action == "left" else Walk.RIGHT
        return [
            w.validate(w.angles(c), 90)
            for c in GentleTurn(Walk.FORWARD, side).get_coords()
        ]

    raise ValueError(f"not a walking action: {action}")


def expand_cycle(path, deg_per_frame=6.0):
    frames = []
    for a, b in zip(path, path[1:] + [path[0]]):
        d = w.delta(a, b)
        n = max(1, ceil(d / deg_per_frame))
        for j in range(1, n + 1):
            t = j / n
            frames.append([x + t * (y - x) for x, y in zip(a, b)])
    return frames


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--action",
        required=True,
        choices=(
            "forward",
            "back",
            "left",
            "right",
            "stand",
            "sit",
            "paw",
            "okawari",
            "high_five",
            "dry-run",
        ),
    )
    p.add_argument("--cycles", type=int, default=4)
    p.add_argument("--deg", type=float, default=6.0)
    p.add_argument("--dt", type=float, default=0.020)
    p.add_argument("--left-scale", type=float, default=1.0)
    p.add_argument("--right-scale", type=float, default=0.915)
    p.add_argument("--no-sonar", action="store_true")
    args = p.parse_args()

    if not (0.3 <= args.left_scale <= 1.2 and 0.3 <= args.right_scale <= 1.2):
        raise ValueError("scale must be in 0.3..1.2")

    if args.action == "dry-run":
        for act in ("forward", "back", "left", "right"):
            path = build_walk_path(act, args.right_scale, args.left_scale)
            frames = expand_cycle(path, args.deg)
            max_abs = max(abs(x) for r in frames for x in r)
            max_fd = max(
                w.delta(a, b) for a, b in zip(frames, frames[1:] + [frames[0]])
            )
            print(
                f"{act:7s} frames={len(frames):3d} est={len(frames)*args.dt:.2f}s "
                f"max_abs={max_abs:.2f} max_fd={max_fd:.2f}"
            )
        print("stand  ", [round(x, 2) for x in w.stance(w.Trim())])
        print("sit    ", SIT_ANGLES)
        print("DOWN_MM", w.DOWN_MM)
        return

    if not 1 <= args.cycles <= 12:
        raise ValueError("cycles must be 1..12")

    stop_requested = False

    def handle_sig(_signum, _frame):
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGTERM, handle_sig)
    signal.signal(signal.SIGINT, handle_sig)

    stand = w.stance(w.Trim())
    is_walk = args.action in ("forward", "back", "left", "right")
    use_sonar = (args.action == "forward") and (not args.no_sonar)

    with ExitStack() as stack:
        lock = stack.enter_context((w.ROOT / ".posture.lock").open("a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        boot = w.BOOT_ID.read_text().strip()
        prev_mode = read_posture_mode(boot)
        th0, th0_val = read_throttled()
        mask = 0x5 if (th0_val & 0x50000) else 0x10001
        print(
            f"action={args.action} prev_mode={prev_mode} {th0} DOWN_MM={w.DOWN_MM}",
            flush=True,
        )

        rig = w.Rig(stack)
        if use_sonar:
            rig.open_sonar(stack)
        min_v = 99.0
        tilt_hits = 0
        close_hits = 0
        max_abs_roll = 0.0
        max_abs_pitch = 0.0

        def check_power():
            nonlocal min_v
            v = rig.voltage()
            if v > 1.0:
                min_v = min(min_v, v)
            if monotonic() - rig.last_power > 0.30:
                th, val = read_throttled()
                if val & mask:
                    raise w.Halt(f"低電圧/スロットル {th} V={v:.2f}")
                rig.last_power = monotonic()
            if v < MIN_RUN_V:
                vs = sorted(rig.voltage() for _ in range(3))
                if vs[1] > 1.0:
                    min_v = min(min_v, vs[1])
                if vs[1] < MIN_RUN_V:
                    raise w.Halt(f"電圧低下 {vs[1]:.2f}V")
                v = vs[1]
            return v

        def check_pose(allow_bounce=True, check_tilt=True):
            nonlocal tilt_hits, max_abs_roll, max_abs_pitch
            raw = rig.raw()
            norm = hypot(*raw)
            roll, pitch = w.control.inclination(*raw)
            err_r = w.control.REFERENCE[0] - roll
            err_p = w.control.REFERENCE[1] - pitch
            if check_tilt and 8000 < norm < 48000:
                max_abs_roll = max(max_abs_roll, abs(err_r))
                max_abs_pitch = max(max_abs_pitch, abs(err_p))
            bad = not (8000 < norm < 48000)
            if check_tilt:
                bad = bad or raw[0] >= 0 or abs(err_r) > FALL_DEG or abs(err_p) > FALL_DEG
            if bad:
                tilt_hits += 1
                if not allow_bounce or tilt_hits >= 2:
                    raise w.Halt(
                        f"傾き大/異常 norm={norm:.0f} pose=({roll:+.1f},{pitch:+.1f})"
                    )
            else:
                tilt_hits = 0
            return roll, pitch, err_r, err_p

        def check_sonar():
            nonlocal close_hits
            d = rig.ping()
            if 2 <= d <= STOP_CM:
                close_hits += 1
                if close_hits >= 2:
                    raise w.Halt(f"前方障害物 {d:.1f}cm")
            else:
                close_hits = 0
            return d

        pre_v = check_power()
        if pre_v < MIN_START_V:
            print(f"RESULT=voltage_low pre_V={pre_v:.2f}", flush=True)
            raise w.Halt(f"開始電圧不足 {pre_v:.2f}V")

        if prev_mode != "sitting":
            check_pose(allow_bounce=False, check_tilt=True)

        if use_sonar:
            sonar = [rig.ping() for _ in range(5)]
            print("pre_sonar=", sonar, flush=True)
            if sum(1 for d in sonar if 2 <= d <= STOP_CM) >= 2:
                print(f"RESULT=obstacle pre_sonar={sonar}", flush=True)
                return

        if args.action == "sit" and prev_mode == "sitting":
            print("RESULT=already_sitting", flush=True)
            return

        from robot_hat import Servo

        save_mode(boot, "moving")
        servos = []
        for idx, pin in enumerate(w.PINS):
            servos.append(Servo(pin))
            check_power()
            sleep(0.08)

        def transition(a, b, n, dt=0.025, check_tilt=True, allow_abort=False):
            last = a
            for j in range(1, n + 1):
                if allow_abort and stop_requested:
                    raise w.Halt("停止指示")
                t0 = monotonic()
                f = (1 - cos(pi * j / n)) / 2
                row = [x + f * (y - x) for x, y in zip(a, b)]
                for s, ang in zip(servos, row):
                    s.angle(ang)
                last = row
                if j % 6 == 0 or j == n:
                    check_power()
                    check_pose(allow_bounce=True, check_tilt=check_tilt)
                sleep(max(0.0, dt - (monotonic() - t0)))
            return last

        if prev_mode == "sitting":
            if args.action in ("sit", "paw", "okawari", "high_five"):
                for s, ang in zip(servos, SIT_ANGLES):
                    s.angle(ang)
                    check_power()
                    sleep(0.06)
            else:
                transition(SIT_ANGLES, stand, 72, dt=0.026, check_tilt=False)
                sleep(0.4)
        else:
            for s, ang in zip(servos, stand):
                s.angle(ang)
                check_power()
                sleep(0.16)
            sleep(0.3)

        if args.action == "stand":
            ep = check_pose(allow_bounce=False, check_tilt=True)
            if max(abs(ep[2]), abs(ep[3])) <= 8.0:
                save_mode(boot, "standing")
            print(f"RESULT=completed action=stand min_V={min_v:.2f}", flush=True)
            return

        if args.action == "sit":
            if prev_mode != "sitting":
                transition(stand, SIT_ANGLES, 72, dt=0.026, check_tilt=False)
                sleep(0.4)
            save_mode(boot, "sitting")
            th1, _ = read_throttled()
            print(f"RESULT=completed action=sit min_V={min_v:.2f} {th1}", flush=True)
            return

        if args.action in ("paw", "okawari", "high_five"):
            if prev_mode != "sitting":
                transition(stand, SIT_ANGLES, 72, dt=0.026, check_tilt=False)
                sleep(0.35)
            cur = SIT_ANGLES
            try:
                if args.action in ("paw", "okawari"):
                    up, sa, sb, wd = PAW_SEQ if args.action == "paw" else OKAWARI_SEQ
                    cur = transition(cur, up, 36, dt=0.022, check_tilt=False, allow_abort=True)
                    sleep(0.15)
                    for _ in range(4):
                        cur = transition(cur, sa, 16, dt=0.020, check_tilt=False, allow_abort=True)
                        cur = transition(cur, sb, 10, dt=0.020, check_tilt=False, allow_abort=True)
                    sleep(0.2)
                    cur = transition(cur, wd, 24, dt=0.022, check_tilt=False, allow_abort=True)
                else:
                    up, down, wd = HIGH_FIVE_SEQ
                    cur = transition(cur, up, 36, dt=0.022, check_tilt=False, allow_abort=True)
                    sleep(0.1)
                    cur = transition(cur, down, 18, dt=0.020, check_tilt=False, allow_abort=True)
                    sleep(0.55)
                    cur = transition(cur, wd, 28, dt=0.022, check_tilt=False, allow_abort=True)
                transition(cur, SIT_ANGLES, 36, dt=0.024, check_tilt=False)
                sleep(0.25)
                save_mode(boot, "sitting")
                th1, _ = read_throttled()
                print(
                    f"RESULT=completed action={args.action} min_V={min_v:.2f}V {th1}",
                    flush=True,
                )
            except w.Halt as exc:
                if str(exc) == "停止指示":
                    transition(cur, SIT_ANGLES, 36, dt=0.024, check_tilt=False)
                    save_mode(boot, "sitting")
                    print(f"RESULT=stopped action={args.action} min_V={min_v:.2f}V", flush=True)
                else:
                    raise
            return

        path = build_walk_path(args.action, args.right_scale, args.left_scale)
        frames = expand_cycle(path, args.deg)
        last_row = transition(stand, frames[0], 64, dt=0.024, check_tilt=True, allow_abort=True)

        guard_every = max(1, round(0.08 / args.dt))
        done = 0
        reason = "completed"
        t_start = monotonic()
        try:
            for c in range(1, args.cycles + 1):
                t_c = monotonic()
                for idx, row in enumerate(frames):
                    if stop_requested:
                        raise w.Halt("停止指示")
                    t0 = monotonic()
                    for s, ang in zip(servos, row):
                        s.angle(ang)
                    last_row = row
                    if idx % guard_every == 0:
                        check_power()
                        check_pose(allow_bounce=True, check_tilt=True)
                        if use_sonar and monotonic() - rig.last_ping > 0.20:
                            check_sonar()
                    sleep(max(0.0, args.dt - (monotonic() - t0)))
                done = c
                print(
                    f"cycle {c:02d}/{args.cycles} dt={monotonic()-t_c:.2f}s min_V={min_v:.3f}",
                    flush=True,
                )
        except w.Halt as exc:
            reason = str(exc)
            print("STOP", reason, flush=True)

        elapsed = monotonic() - t_start
        returned = False
        if reason == "completed" or "前方障害物" in reason or reason == "停止指示":
            try:
                transition(last_row, stand, 72, dt=0.024, check_tilt=True)
                sleep(0.5)
                ep = check_pose(allow_bounce=False, check_tilt=True)
                if max(abs(ep[2]), abs(ep[3])) <= 8.0:
                    save_mode(boot, "standing")
                    returned = True
            except w.Halt as exc:
                print("return_stop", exc, flush=True)

        th1, _ = read_throttled()
        tag = (
            "completed"
            if reason == "completed"
            else "stopped"
            if reason == "停止指示"
            else "obstacle"
            if "前方障害物" in reason
            else "error"
        )
        print(
            f"RESULT={tag} action={args.action} done={done}/{args.cycles} "
            f"elapsed={elapsed:.2f}s min_V={min_v:.3f}V "
            f"max_err=({max_abs_roll:.1f},{max_abs_pitch:.1f}) "
            f"returned={returned} reason={reason} {th1}",
            flush=True,
        )


if __name__ == "__main__":
    try:
        main()
    except (w.Halt, OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        print(f"RESULT=error reason={exc}", flush=True)
        raise SystemExit(f"停止  {exc}")
