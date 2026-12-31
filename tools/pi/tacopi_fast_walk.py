"""たこぱい 高速通常ウォーク（最小分割数なし・最大角差で補間）。引数なしは計算のみ。"""

import argparse
from contextlib import ExitStack
import fcntl
from math import ceil, cos, hypot, pi
import subprocess
from time import monotonic, sleep

import tacopi_walk as w
from pidog.walk import Walk

FALL_DEG = 28.0
STOP_CM = 35.0
MIN_RUN_V = 6.9
MIN_START_V = 7.4


def walk_path(width=None, height=None, left_scale=1.0, right_scale=1.0):
    if width is None and height is None and left_scale == 1.0 and right_scale == 1.0:
        return w.trajectory(False)

    middle = [left_scale, right_scale, left_scale, right_scale]

    class CustomWalk(Walk):
        LEG_STEP_WIDTH = width if width is not None else Walk.LEG_STEP_WIDTH
        LEG_STEP_HEIGHT = height if height is not None else Walk.LEG_STEP_HEIGHT
        LEG_STEP_SCALES_MIDDLE = middle
        LEG_STEP_SCALES = [
            Walk.LEG_STEP_SCALES_LEFT,
            middle,
            Walk.LEG_STEP_SCALES_RIGHT,
        ]

    path = [
        w.validate(w.angles(c), 90)
        for c in CustomWalk(Walk.FORWARD, Walk.STRAIGHT).get_coords()
    ]
    if len(path) != 49:
        raise w.Halt(f"unexpected walk len {len(path)}")
    return path


def expand_cycle(path, deg_per_frame=6.0):
    frames = []
    for a, b in zip(path, path[1:] + [path[0]]):
        d = w.delta(a, b)
        n = max(1, ceil(d / deg_per_frame))
        for j in range(1, n + 1):
            t = j / n
            frames.append([x + t * (y - x) for x, y in zip(a, b)])
    return frames


def summarize(path, deg_per_frame, dt):
    frames = expand_cycle(path, deg_per_frame)
    max_abs = max(abs(x) for r in frames for x in r)
    max_fd = max(w.delta(a, b) for a, b in zip(frames, frames[1:] + [frames[0]]))
    return {
        "keyframes": len(path),
        "frames_per_cycle": len(frames),
        "est_cycle_sec": round(len(frames) * dt, 3),
        "max_abs_deg": round(max_abs, 2),
        "max_frame_delta": round(max_fd, 2),
    }


def read_throttled():
    s = subprocess.check_output(
        ["vcgencmd", "get_throttled"], text=True, timeout=1
    ).strip()
    return s, int(s.split("=")[1], 16)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run", type=int, help="実行周期数 (1..25)")
    p.add_argument("--deg", type=float, default=6.0, help="1フレーム最大角差")
    p.add_argument("--dt", type=float, default=0.020, help="フレーム間隔(秒)")
    p.add_argument("--width", type=float, default=None, help="歩幅 mm（省略時は公式）")
    p.add_argument("--height", type=float, default=None, help="上げ高 mm（省略時は公式）")
    p.add_argument("--left-scale", type=float, default=1.0, help="左脚(FL/RL)の歩幅倍率")
    p.add_argument("--right-scale", type=float, default=1.0, help="右脚(FR/RR)の歩幅倍率")
    p.add_argument("--from-stand", action="store_true", help="立位確認済みとして開始")
    p.add_argument("--no-sonar", action="store_true", help="走行中の超音波停止を無効化")
    args = p.parse_args()

    if not (0.3 <= args.left_scale <= 1.2 and 0.3 <= args.right_scale <= 1.2):
        raise ValueError("left/right scale must be in 0.3..1.2")

    path = walk_path(args.width, args.height, args.left_scale, args.right_scale)
    frames = expand_cycle(path, args.deg)
    info = summarize(path, args.deg, args.dt)
    if not args.run:
        print(
            "DRY RUN",
            info,
            f"width={args.width} height={args.height} "
            f"scale=({args.left_scale},{args.right_scale}) dt={args.dt}",
        )
        return
    if not 1 <= args.run <= 25:
        raise ValueError("run must be 1..25")

    print(
        "plan fast_walk",
        info,
        f"width={args.width} height={args.height} "
        f"scale=({args.left_scale},{args.right_scale}) cycles={args.run} dt={args.dt}",
        flush=True,
    )

    with ExitStack() as stack:
        lock = stack.enter_context((w.ROOT / ".posture.lock").open("a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        boot = w.BOOT_ID.read_text().strip()
        stand = w.stance(w.read_state(boot, adopt=args.from_stand))
        th0, th0_val = read_throttled()
        allow_sticky = bool(th0_val & 0x50000)
        mask = 0x5 if allow_sticky else 0x10001
        print("start_throttled=", th0, flush=True)

        rig = w.Rig(stack)
        rig.open_sonar(stack)
        min_v = 99.0
        max_abs_roll = 0.0
        max_abs_pitch = 0.0
        tilt_hits = 0
        close_hits = 0

        def check_power():
            nonlocal min_v
            v = rig.voltage()
            min_v = min(min_v, v)
            if monotonic() - rig.last_power > 0.30:
                th, val = read_throttled()
                if val & mask:
                    raise w.Halt(f"ラズパイ低電圧/スロットル {th} V={v:.2f}")
                rig.last_power = monotonic()
            if v < MIN_RUN_V:
                vs = sorted(rig.voltage() for _ in range(3))
                min_v = min(min_v, vs[1])
                if vs[1] < MIN_RUN_V:
                    raise w.Halt(f"電圧低下 {vs[1]:.2f}V")
            return v

        def check_pose(allow_bounce=True):
            nonlocal tilt_hits, max_abs_roll, max_abs_pitch
            raw = rig.raw()
            norm = hypot(*raw)
            roll, pitch = w.control.inclination(*raw)
            err_r = w.control.REFERENCE[0] - roll
            err_p = w.control.REFERENCE[1] - pitch
            if 8000 < norm < 48000:
                max_abs_roll = max(max_abs_roll, abs(err_r))
                max_abs_pitch = max(max_abs_pitch, abs(err_p))
            bad = (
                raw[0] >= 0
                or not (8000 < norm < 48000)
                or abs(err_r) > FALL_DEG
                or abs(err_p) > FALL_DEG
            )
            if bad:
                tilt_hits += 1
                if not allow_bounce or tilt_hits >= 2:
                    raise w.Halt(
                        f"傾き大/異常 norm={norm:.0f} pose=({roll:+.1f},{pitch:+.1f}) err=({err_r:+.1f},{err_p:+.1f})"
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
                    raise w.Halt(f"前方障害物 {d}cm")
            else:
                close_hits = 0
            return d

        pre_pose = check_pose(allow_bounce=False)
        pre_v = check_power()
        if pre_v < MIN_START_V:
            raise w.Halt(f"開始電圧不足 {pre_v:.2f}V")
        print(
            "pre_pose=",
            (round(pre_pose[0], 2), round(pre_pose[1], 2)),
            "pre_V=",
            round(pre_v, 3),
            flush=True,
        )
        sonar = [rig.ping() for _ in range(5)]
        print("pre_sonar=", sonar, flush=True)
        if sum(1 for d in sonar if 2 <= d <= STOP_CM) >= 2:
            raise w.Halt(f"前方障害物 {sonar}")

        w.save_state(boot, None)
        from robot_hat import Servo

        servos = []
        for idx, pin in enumerate(w.PINS):
            servos.append(Servo(pin))
            v = check_power()
            print(f"init servo[{idx}] P{pin} V={v:.3f}", flush=True)
            sleep(0.10)

        for idx, (s, ang) in enumerate(zip(servos, stand)):
            s.angle(ang)
            v = check_power()
            print(f"stand[{idx}] P{w.PINS[idx]}={ang:+.1f} V={v:.3f}", flush=True)
            sleep(0.18)

        sleep(0.4)
        sp = check_pose(allow_bounce=False)
        print(
            "after_stand_pose=",
            (round(sp[0], 2), round(sp[1], 2)),
            "V=",
            round(check_power(), 3),
            flush=True,
        )

        # Reset peak error tracking after initial stand setup so SUMMARY reflects walking.
        max_abs_roll = 0.0
        max_abs_pitch = 0.0
        last_row = stand

        def transition(a, b, n, dt=0.024, label=None):
            nonlocal last_row
            for j in range(1, n + 1):
                t0 = monotonic()
                f = (1 - cos(pi * j / n)) / 2
                row = [x + f * (y - x) for x, y in zip(a, b)]
                for s, ang in zip(servos, row):
                    s.angle(ang)
                last_row = row
                if j % 6 == 0 or j == n:
                    v = check_power()
                    r, p_, _, _ = check_pose()
                    if label and (j % 18 == 0 or j == n):
                        print(
                            f"{label} {j}/{n} V={v:.3f} pose=({r:+.1f},{p_:+.1f})",
                            flush=True,
                        )
                sleep(max(0.0, dt - (monotonic() - t0)))

        transition(stand, frames[0], 72, dt=0.024, label="enter")

        guard_every = max(1, round(0.08 / args.dt))
        use_sonar = not args.no_sonar
        done = 0
        stop_reason = "completed"
        t_start = monotonic()
        try:
            for c in range(1, args.run + 1):
                t_c = monotonic()
                last_v = None
                last_pose = None
                last_d = None
                for idx, row in enumerate(frames):
                    t0 = monotonic()
                    for s, ang in zip(servos, row):
                        s.angle(ang)
                    last_row = row
                    if idx % guard_every == 0:
                        last_v = check_power()
                        last_pose = check_pose()
                        if use_sonar and monotonic() - rig.last_ping > 0.20:
                            last_d = check_sonar()
                    sleep(max(0.0, args.dt - (monotonic() - t0)))
                done = c
                v = check_power() if last_v is None else last_v
                pose = check_pose() if last_pose is None else last_pose
                if use_sonar and last_d is None:
                    last_d = check_sonar()
                print(
                    f"walk cycle {c:02d}/{args.run} dt={monotonic()-t_c:.2f}s "
                    f"V={v:.3f} min_V={min_v:.3f} "
                    f"pose=({pose[0]:+.1f},{pose[1]:+.1f}) d={last_d}",
                    flush=True,
                )
        except w.Halt as exc:
            stop_reason = str(exc)
            print("STOP", exc, flush=True)

        elapsed = monotonic() - t_start
        returned = False
        if stop_reason == "completed" or "前方障害物" in stop_reason:
            try:
                transition(last_row, stand, 90, dt=0.024, label="exit")
                sleep(1.0)
                ep = check_pose(allow_bounce=False)
                print(
                    f"end_pose=({ep[0]:+.2f},{ep[1]:+.2f}) "
                    f"end_err=({ep[2]:+.2f},{ep[3]:+.2f})",
                    flush=True,
                )
                if max(abs(ep[2]), abs(ep[3])) <= 8.0:
                    w.save_state(boot, w.Trim())
                    returned = True
            except w.Halt as exc:
                print("return_stop", exc, flush=True)

        th1, _ = read_throttled()
        print(
            f"SUMMARY done={done}/{args.run} elapsed={elapsed:.2f}s "
            f"min_V={min_v:.3f}V max_err=({max_abs_roll:.1f},{max_abs_pitch:.1f}) "
            f"reason={stop_reason} returned={returned} {th1}",
            flush=True,
        )


if __name__ == "__main__":
    try:
        main()
    except (w.Halt, OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        raise SystemExit(f"停止  {exc}")
