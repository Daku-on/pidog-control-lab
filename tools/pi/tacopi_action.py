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
from statistics import pstdev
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
BEG_R_UP = [30.0, 60.0, 50.0, 30.0, 80.0, -45.0, -80.0, 38.0]  # FR high (FL planted)
BEG_R_WAVE = [30.0, 60.0, 70.0, -50.0, 80.0, -45.0, -80.0, 38.0]
BEG_L_UP = [-50.0, -30.0, -30.0, -60.0, 80.0, -38.0, -80.0, 45.0]  # FL high (FR planted)
BEG_L_WAVE = [-70.0, 50.0, -30.0, -60.0, 80.0, -38.0, -80.0, 45.0]
LIE_ANGLES = [45.0, -45.0, -45.0, 45.0, 45.0, -45.0, -45.0, 45.0]
STRETCH_A = [-80.0, 70.0, 80.0, -70.0, -20.0, 64.0, 20.0, -64.0]
STRETCH_B = [-65.0, 70.0, 65.0, -70.0, -20.0, 64.0, 20.0, -64.0]
MID_TO_SIT = [40.0, 35.0, -40.0, -35.0, 60.0, 5.0, -60.0, -5.0]
PUSH_UP_A = [85.0, -30.0, -85.0, 30.0, 80.0, 70.0, -80.0, -70.0]  # official down (from stand)
PUSH_UP_B = [45.0, 35.0, -45.0, -35.0, 80.0, 70.0, -80.0, -70.0]  # official up
SCRATCH_A = [30.0, 60.0, 50.0, 50.0, 80.0, -45.0, -80.0, 38.0]
SCRATCH_B = [30.0, 60.0, 40.0, 40.0, 80.0, -45.0, -80.0, 38.0]
TWIST_1 = [-80.0, 70.0, 80.0, -70.0, -20.0, 64.0, 20.0, -64.0]
TWIST_2 = [-70.0, 50.0, 80.0, -85.0, 10.0, 20.0, 20.0, -64.0]
TWIST_3 = [-80.0, 85.0, 70.0, -50.0, -20.0, 64.0, -10.0, -20.0]
LICK_A = [30.0, 45.0, 70.0, -32.0, 80.0, -55.0, -80.0, 45.0]
LICK_B = [30.0, 45.0, 66.0, -36.0, 80.0, -55.0, -80.0, 45.0]
SPLOOT_ANGLES = [-60.0, 60.0, 60.0, -60.0, 45.0, -45.0, -45.0, 45.0]
SURPRISE_UP = [30.0, 80.0, -30.0, -80.0, 85.0, -45.0, -85.0, 45.0]
TRICK_ACTIONS = (
    "paw", "okawari", "high_five", "beg", "stretch", "push_up",
    "scratch", "twist", "lick_hand", "feet_shake", "doze_off", "sploot",
    "attack", "howling", "surprise",
)
HEAD_ACTIONS = ("nod", "shake_head", "think", "fluster", "alert", "head_up", "head_down", "head_center")
HEAD_PINS = (4, 6, 5)  # yaw, roll, pitch
HEAD_PITCH_OFFSET = 45.0  # pidog.py と同じく P5 の基準は +45° (範囲 0..+75°)


def min_jerk(t):
    """始点・終点の速度と加速度を0にする5次多項式イージング。"""
    t = max(0.0, min(1.0, float(t)))
    return t * t * t * (10.0 + t * (-15.0 + 6.0 * t))


def is_tipped_pose(raw_x, roll, pitch, ref_r, ref_p, norm, max_roll=45.0, max_pitch=45.0):
    """IMUから横倒れ・仰向け・異常値を判定する。"""
    if not (8000 < norm < 48000) or raw_x >= 0:
        return True
    return abs(ref_r - roll) > max_roll or abs(ref_p - pitch) > max_pitch


def apply_pose_sym_pairs(servos, angles, check_power, dt=0.18):
    """左右対称ペア（前付根→後付根→前ひざ→後ひざ）で同時に揃え、片脚蹴り転倒を防ぐ。"""
    for i, j in ((0, 2), (4, 6), (1, 3), (5, 7)):
        servos[i].angle(angles[i])
        servos[j].angle(angles[j])
        check_power()
        sleep(dt)


def read_head_offsets():
    conf = w.Path.home() / ".config" / "pidog" / "pidog.conf"
    if conf.exists():
        for line in conf.read_text(errors="ignore").splitlines():
            if line.strip().startswith("head_servo_offset_list"):
                try:
                    raw = line.split("=", 1)[1].strip()
                    vals = json.loads(raw)
                    if isinstance(vals, list) and len(vals) == 3:
                        return [float(x) for x in vals]
                except Exception:
                    pass
    return [0.0, 0.0, 0.0]


def clamp_head(yaw, roll, pitch, offsets):
    p = max(-45.0, min(30.0, pitch)) + HEAD_PITCH_OFFSET + offsets[2]
    return [
        max(-75.0, min(75.0, yaw + offsets[0])),
        max(-70.0, min(70.0, roll + offsets[1])),
        max(0.0, min(75.0, p)),
    ]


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
            "lie",
            *TRICK_ACTIONS,
            *HEAD_ACTIONS,
            "dry-run",
        ),
    )
    p.add_argument("--cycles", type=int, default=4)
    p.add_argument("--deg", type=float, default=6.0)
    p.add_argument("--dt", type=float, default=0.020)
    p.add_argument("--left-scale", type=float, default=1.0)
    p.add_argument("--right-scale", type=float, default=0.915)
    p.add_argument("--no-sonar", action="store_true")
    p.add_argument("--quiet", action="store_true", help="アイドル時など首動作を控えめ・低速にする")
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

        if args.action in HEAD_ACTIONS:
            from robot_hat import Servo

            offsets = read_head_offsets()
            h_servos = []
            for pin in HEAD_PINS:
                h_servos.append(Servo(pin))
                check_power()
                sleep(0.05)

            step_scale = 1.35 if args.quiet else 1.0
            amp_scale = (
                0.78
                if args.quiet and args.action in ("nod", "shake_head", "think", "fluster", "alert")
                else 1.0
            )

            def h_move(a, b, n=20, dt=0.020):
                b_s = [v * amp_scale for v in b]
                n_eff = max(6, round(n * step_scale))
                a_c = clamp_head(*a, offsets)
                b_c = clamp_head(*b_s, offsets)
                for j in range(1, n_eff + 1):
                    if stop_requested:
                        return b_s
                    t0 = monotonic()
                    f = min_jerk(j / n_eff)
                    for hs, x, y in zip(h_servos, a_c, b_c):
                        hs.angle(x + f * (y - x))
                    if j % 6 == 0 or j == n_eff:
                        check_power()
                    sleep(max(0.0, dt - (monotonic() - t0)))
                return b_s

            cur_h = [0.0, 0.0, 0.0]
            if args.action == "nod":
                for _ in range(3):
                    cur_h = h_move(cur_h, [0.0, 0.0, 14.0], 14, 0.020)
                    cur_h = h_move(cur_h, [0.0, 0.0, -18.0], 16, 0.020)
            elif args.action == "shake_head":
                for _ in range(3):
                    cur_h = h_move(cur_h, [-26.0, 0.0, 0.0], 18, 0.020)
                    cur_h = h_move(cur_h, [26.0, 0.0, 0.0], 22, 0.020)
            elif args.action == "think":
                cur_h = h_move(cur_h, [18.0, -18.0, 12.0], 24, 0.020)
                sleep(1.2)
                cur_h = h_move(cur_h, [-18.0, 18.0, 12.0], 32, 0.020)
                sleep(0.9)
            elif args.action == "fluster":
                for _ in range(5):
                    cur_h = h_move(cur_h, [-14.0, 0.0, 0.0], 11, 0.020)
                    cur_h = h_move(cur_h, [14.0, 0.0, 0.0], 11, 0.020)
            elif args.action == "alert":
                cur_h = h_move(cur_h, [0.0, 0.0, 12.0], 20, 0.020)
                cur_h = h_move(cur_h, [28.0, 0.0, 6.0], 24, 0.020)
                sleep(0.75)
                cur_h = h_move(cur_h, [-28.0, 0.0, 6.0], 30, 0.020)
                sleep(0.75)
                h_move(cur_h, [0.0, 0.0, 0.0], 20, 0.020)
            elif args.action == "head_up":
                cur_h = h_move(cur_h, [0.0, 0.0, 20.0], 22, 0.022)
                sleep(0.25)
            elif args.action == "head_down":
                cur_h = h_move(cur_h, [0.0, 0.0, -35.0], 22, 0.022)
                sleep(0.25)
            elif args.action == "head_center":
                cur_h = h_move(cur_h, [0.0, 0.0, 0.0], 22, 0.022)
                sleep(0.25)
            if args.action not in ("alert", "head_up", "head_down", "head_center"):
                h_move(cur_h, [0.0, 0.0, 0.0], 18, 0.022)
                sleep(0.15)
            th1, _ = read_throttled()
            print(
                f"RESULT=completed action={args.action} min_V={min_v:.2f}V head_off={offsets} {th1}",
                flush=True,
            )
            return

        if args.action not in ("stand", "sit", "lie") and prev_mode in ("unknown", "moving"):
            print(f"RESULT=need_posture prev_mode={prev_mode}", flush=True)
            return

        if prev_mode not in ("sitting", "lying", "unknown", "moving"):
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
        if args.action == "lie" and prev_mode == "lying":
            print("RESULT=already_lying", flush=True)
            return

        from robot_hat import Servo

        save_mode(boot, "moving")
        servos = []
        for idx, pin in enumerate(w.PINS):
            servos.append(Servo(pin))
            check_power()
            sleep(0.08)

        def wait_settled(label, min_wait=0.55, max_wait=4.0, check_tilt=False):
            sleep(min_wait)
            deadline = monotonic() + max(0.5, max_wait - min_wait)
            calm = 0
            last_pose = None
            while monotonic() < deadline:
                if stop_requested:
                    raise w.Halt("停止指示")
                check_power()
                rolls = []
                pitches = []
                for _ in range(10):
                    raw = rig.raw()
                    norm = hypot(*raw)
                    r, p_ = w.control.inclination(*raw)
                    if not (8000 < norm < 48000) or (check_tilt and raw[0] >= 0):
                        raise w.Halt(f"{label}: 異常/転倒 norm={norm:.0f} pose=({r:+.1f},{p_:+.1f})")
                    if check_tilt:
                        er = w.control.REFERENCE[0] - r
                        ep = w.control.REFERENCE[1] - p_
                        if abs(er) > FALL_DEG or abs(ep) > FALL_DEG:
                            raise w.Halt(f"{label}: 傾き大 pose=({r:+.1f},{p_:+.1f})")
                    rolls.append(r)
                    pitches.append(p_)
                    sleep(0.015)
                last_pose = (rolls[-1], pitches[-1])
                sr, sp = pstdev(rolls), pstdev(pitches)
                rr = max(rolls) - min(rolls)
                rp = max(pitches) - min(pitches)
                if sr <= 0.8 and sp <= 0.8 and rr <= 2.5 and rp <= 2.5:
                    calm += 1
                    if calm >= 2:
                        print(
                            f"settled {label}: pose=({last_pose[0]:+.1f},{last_pose[1]:+.1f}) std=({sr:.2f},{sp:.2f})",
                            flush=True,
                        )
                        return last_pose
                else:
                    calm = 0
            print(f"settled_timeout {label}: last={last_pose}", flush=True)
            return last_pose

        def transition(a, b, n, dt=0.025, check_tilt=True, allow_abort=False):
            last = a
            for j in range(1, n + 1):
                if allow_abort and stop_requested:
                    raise w.Halt("停止指示")
                t0 = monotonic()
                f = min_jerk(j / n)
                row = [x + f * (y - x) for x, y in zip(a, b)]
                for s, ang in zip(servos, row):
                    s.angle(ang)
                last = row
                if j % 6 == 0 or j == n:
                    check_power()
                    check_pose(allow_bounce=True, check_tilt=check_tilt)
                sleep(max(0.0, dt - (monotonic() - t0)))
            return last

        sit_like = args.action in (
            "sit",
            *(a for a in TRICK_ACTIONS if a not in ("push_up", "attack")),
        )
        def read_pose_state():
            raw_v = rig.raw()
            norm_v = hypot(*raw_v)
            r_v, p_v = w.control.inclination(*raw_v)
            return raw_v, norm_v, r_v, p_v

        if prev_mode in ("unknown", "moving"):
            # 再起動・中断直後はIMUで横倒れを確認し、左右対称ペアの伏せ(低重心)を経由して安全に復帰する
            raw0, norm0, r0, p0 = read_pose_state()
            if is_tipped_pose(raw0[0], r0, p0, w.control.REFERENCE[0], w.control.REFERENCE[1], norm0, 45.0, 45.0):
                save_mode(boot, "unknown")
                print(f"RESULT=tipped stage=pre pose=({r0:+.1f},{p0:+.1f}) norm={norm0:.0f}", flush=True)
                return
            apply_pose_sym_pairs(servos, LIE_ANGLES, check_power, dt=0.18)
            wait_settled("init_lie", check_tilt=False)
            raw1, norm1, r1, p1 = read_pose_state()
            if is_tipped_pose(raw1[0], r1, p1, w.control.REFERENCE[0], w.control.REFERENCE[1], norm1, 30.0, 42.0):
                save_mode(boot, "unknown")
                print(f"RESULT=tipped stage=after_lie pose=({r1:+.1f},{p1:+.1f}) norm={norm1:.0f}", flush=True)
                return
            if args.action == "lie":
                save_mode(boot, "lying")
                th1, _ = read_throttled()
                print(f"RESULT=completed action=lie min_V={min_v:.2f} {th1}", flush=True)
                return
            transition(LIE_ANGLES, SIT_ANGLES, 96, dt=0.026, check_tilt=False)
            wait_settled("after_lie_to_sit", check_tilt=False)
            raw2, norm2, r2, p2 = read_pose_state()
            if is_tipped_pose(raw2[0], r2, p2, w.control.REFERENCE[0], w.control.REFERENCE[1], norm2, 30.0, 42.0):
                save_mode(boot, "unknown")
                print(f"RESULT=tipped stage=after_sit pose=({r2:+.1f},{p2:+.1f}) norm={norm2:.0f}", flush=True)
                return
            if args.action == "sit":
                save_mode(boot, "sitting")
                th1, _ = read_throttled()
                print(f"RESULT=completed action=sit min_V={min_v:.2f} {th1}", flush=True)
                return
            # stand
            transition(SIT_ANGLES, stand, 96, dt=0.026, check_tilt=False)
            wait_settled("after_sit_to_stand", check_tilt=True)
            ep = check_pose(allow_bounce=False, check_tilt=True)
            if max(abs(ep[2]), abs(ep[3])) <= 8.0:
                save_mode(boot, "standing")
            print(f"RESULT=completed action=stand min_V={min_v:.2f}", flush=True)
            return

        if prev_mode == "sitting":
            if sit_like or args.action == "lie":
                apply_pose_sym_pairs(servos, SIT_ANGLES, check_power, dt=0.08)
            else:
                transition(SIT_ANGLES, stand, 96, dt=0.026, check_tilt=False)
                wait_settled("after_sit_to_stand", check_tilt=True)
        elif prev_mode == "lying":
            if args.action == "lie":
                apply_pose_sym_pairs(servos, LIE_ANGLES, check_power, dt=0.08)
            else:
                transition(LIE_ANGLES, SIT_ANGLES, 96, dt=0.026, check_tilt=False)
                wait_settled("after_lie_to_sit", check_tilt=False)
                if not sit_like:
                    transition(SIT_ANGLES, stand, 96, dt=0.026, check_tilt=False)
                    wait_settled("after_sit_to_stand", check_tilt=True)
        else:
            apply_pose_sym_pairs(servos, stand, check_power, dt=0.14)
            wait_settled("after_stand_align", check_tilt=True)

        if args.action == "stand":
            ep = check_pose(allow_bounce=False, check_tilt=True)
            if max(abs(ep[2]), abs(ep[3])) <= 8.0:
                save_mode(boot, "standing")
            print(f"RESULT=completed action=stand min_V={min_v:.2f}", flush=True)
            return

        if args.action == "sit":
            if prev_mode not in ("sitting", "lying"):
                transition(stand, SIT_ANGLES, 96, dt=0.026, check_tilt=False)
                wait_settled("after_stand_to_sit", check_tilt=False)
            save_mode(boot, "sitting")
            th1, _ = read_throttled()
            print(f"RESULT=completed action=sit min_V={min_v:.2f} {th1}", flush=True)
            return

        if args.action == "lie":
            start_pose = SIT_ANGLES if prev_mode == "sitting" else stand
            if prev_mode != "lying":
                transition(start_pose, LIE_ANGLES, 96, dt=0.026, check_tilt=False)
                wait_settled("after_to_lie", check_tilt=False)
            save_mode(boot, "lying")
            th1, _ = read_throttled()
            print(f"RESULT=completed action=lie min_V={min_v:.2f} {th1}", flush=True)
            return

        if args.action == "push_up":
            cur = stand
            try:
                cur = transition(cur, PUSH_UP_A, 72, dt=0.025, check_tilt=False, allow_abort=True)
                sleep(0.2)
                for _ in range(3):
                    cur = transition(cur, PUSH_UP_B, 38, dt=0.024, check_tilt=False, allow_abort=True)
                    cur = transition(cur, PUSH_UP_A, 38, dt=0.024, check_tilt=False, allow_abort=True)
                sleep(0.25)
                # 公式 examples と同様に push_up 後は先に lie（伏せ）へ下ろして安全に終える
                transition(cur, LIE_ANGLES, 96, dt=0.026, check_tilt=False)
                wait_settled("after_pushup_lie", check_tilt=False)
                save_mode(boot, "lying")
                th1, _ = read_throttled()
                print(
                    f"RESULT=completed action=push_up min_V={min_v:.2f}V {th1}",
                    flush=True,
                )
            except w.Halt as exc:
                if str(exc) == "停止指示":
                    transition(cur, LIE_ANGLES, 72, dt=0.025, check_tilt=False)
                    save_mode(boot, "lying")
                    print(f"RESULT=stopped action=push_up min_V={min_v:.2f}V", flush=True)
                else:
                    raise
            return

        if args.action == "attack":
            attack_pose = w.validate(w.angles([[-20, 90], [-20, 90], [0, 90], [0, 90]]), 88)
            cur = stand
            try:
                cur = transition(cur, attack_pose, 42, dt=0.022, check_tilt=False, allow_abort=True)
                sleep(1.1)
                transition(cur, stand, 48, dt=0.024, check_tilt=False)
                sleep(0.3)
                save_mode(boot, "standing")
                th1, _ = read_throttled()
                print(f"RESULT=completed action=attack min_V={min_v:.2f}V {th1}", flush=True)
            except w.Halt as exc:
                if str(exc) == "停止指示":
                    transition(cur, stand, 48, dt=0.024, check_tilt=False)
                    save_mode(boot, "standing")
                    print(f"RESULT=stopped action=attack min_V={min_v:.2f}V", flush=True)
                else:
                    raise
            return

        if args.action in TRICK_ACTIONS:
            if args.action in ("doze_off", "sploot"):
                cur = LIE_ANGLES if prev_mode == "lying" else SIT_ANGLES
                if prev_mode != "lying":
                    cur = transition(
                        SIT_ANGLES if prev_mode == "sitting" else stand,
                        LIE_ANGLES,
                        72,
                        dt=0.026,
                        check_tilt=False,
                    )
                    sleep(0.3)
                if args.action == "sploot":
                    cur = transition(cur, SPLOOT_ANGLES, 54, dt=0.024, check_tilt=False, allow_abort=True)
                    sleep(1.8)
                    transition(cur, LIE_ANGLES, 54, dt=0.024, check_tilt=False)
                else:
                    for _ in range(3):
                        for i in range(0, 21, 5):
                            af = -30 + i
                            ab = 45 - i
                            nxt = [45.0, float(af), -45.0, float(-af), 45.0, float(-ab), -45.0, float(ab)]
                            cur = transition(cur, nxt, 10, dt=0.026, check_tilt=False, allow_abort=True)
                        sleep(0.25)
                        for i in range(20, -1, -5):
                            af = -30 + i
                            ab = 45 - i
                            nxt = [45.0, float(af), -45.0, float(-af), 45.0, float(-ab), -45.0, float(ab)]
                            cur = transition(cur, nxt, 10, dt=0.026, check_tilt=False, allow_abort=True)
                        sleep(0.25)
                    transition(cur, LIE_ANGLES, 24, dt=0.026, check_tilt=False)
                save_mode(boot, "lying")
                th1, _ = read_throttled()
                print(f"RESULT=completed action={args.action} min_V={min_v:.2f}V {th1}", flush=True)
                return

            if prev_mode not in ("sitting", "lying"):
                transition(stand, SIT_ANGLES, 96, dt=0.026, check_tilt=False)
                wait_settled("after_stand_to_sit", check_tilt=False)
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
                elif args.action == "high_five":
                    up, down, wd = HIGH_FIVE_SEQ
                    cur = transition(cur, up, 36, dt=0.022, check_tilt=False, allow_abort=True)
                    sleep(0.1)
                    cur = transition(cur, down, 18, dt=0.020, check_tilt=False, allow_abort=True)
                    sleep(0.55)
                    cur = transition(cur, wd, 28, dt=0.022, check_tilt=False, allow_abort=True)
                elif args.action == "beg":
                    # 両前足同時上げは前重心で伏せになるため、3本接地を保つ左右交互ハイタッチにする
                    for _ in range(2):
                        for up, wave in ((BEG_R_UP, BEG_R_WAVE), (BEG_L_UP, BEG_L_WAVE)):
                            cur = transition(cur, up, 28, dt=0.022, check_tilt=False, allow_abort=True)
                            cur = transition(cur, wave, 18, dt=0.020, check_tilt=False, allow_abort=True)
                            cur = transition(cur, up, 18, dt=0.020, check_tilt=False, allow_abort=True)
                            cur = transition(cur, SIT_ANGLES, 26, dt=0.022, check_tilt=False, allow_abort=True)
                elif args.action == "stretch":
                    cur = transition(cur, MID_TO_SIT, 36, dt=0.026, check_tilt=False, allow_abort=True)
                    cur = transition(cur, STRETCH_A, 84, dt=0.026, check_tilt=False, allow_abort=True)
                    sleep(0.3)
                    for _ in range(2):
                        cur = transition(cur, STRETCH_B, 26, dt=0.024, check_tilt=False, allow_abort=True)
                        cur = transition(cur, STRETCH_A, 26, dt=0.024, check_tilt=False, allow_abort=True)
                    sleep(0.3)
                    cur = transition(cur, MID_TO_SIT, 60, dt=0.026, check_tilt=False, allow_abort=True)
                elif args.action == "scratch":
                    cur = transition(cur, SCRATCH_A, 36, dt=0.022, check_tilt=False, allow_abort=True)
                    for _ in range(6):
                        cur = transition(cur, SCRATCH_B, 10, dt=0.018, check_tilt=False, allow_abort=True)
                        cur = transition(cur, SCRATCH_A, 10, dt=0.018, check_tilt=False, allow_abort=True)
                elif args.action == "twist":
                    cur = transition(cur, MID_TO_SIT, 36, dt=0.026, check_tilt=False, allow_abort=True)
                    cur = transition(cur, TWIST_1, 84, dt=0.026, check_tilt=False, allow_abort=True)
                    for _ in range(2):
                        cur = transition(cur, TWIST_2, 32, dt=0.024, check_tilt=False, allow_abort=True)
                        cur = transition(cur, TWIST_1, 28, dt=0.024, check_tilt=False, allow_abort=True)
                        cur = transition(cur, TWIST_3, 32, dt=0.024, check_tilt=False, allow_abort=True)
                        cur = transition(cur, TWIST_1, 28, dt=0.024, check_tilt=False, allow_abort=True)
                    cur = transition(cur, MID_TO_SIT, 60, dt=0.026, check_tilt=False, allow_abort=True)
                elif args.action == "lick_hand":
                    cur = transition(cur, LICK_A, 36, dt=0.022, check_tilt=False, allow_abort=True)
                    for _ in range(4):
                        cur = transition(cur, LICK_B, 12, dt=0.020, check_tilt=False, allow_abort=True)
                        cur = transition(cur, LICK_A, 12, dt=0.020, check_tilt=False, allow_abort=True)
                elif args.action == "feet_shake":
                    l1 = list(SIT_ANGLES)
                    l1[0] += 10.0
                    l1[1] -= 25.0
                    l2 = list(SIT_ANGLES)
                    l2[2] -= 10.0
                    l2[3] += 25.0
                    for _ in range(2):
                        cur = transition(cur, l1, 16, dt=0.020, check_tilt=False, allow_abort=True)
                        cur = transition(cur, SIT_ANGLES, 14, dt=0.020, check_tilt=False, allow_abort=True)
                        cur = transition(cur, l2, 16, dt=0.020, check_tilt=False, allow_abort=True)
                        cur = transition(cur, SIT_ANGLES, 14, dt=0.020, check_tilt=False, allow_abort=True)
                elif args.action == "howling":
                    offsets = read_head_offsets()
                    h_servos = [Servo(pin) for pin in HEAD_PINS]
                    h_down = clamp_head(0.0, 0.0, -25.0, offsets)
                    h_up = clamp_head(0.0, 0.0, 22.0, offsets)
                    h_zero = clamp_head(0.0, 0.0, 0.0, offsets)
                    for hs, ang in zip(h_servos, h_down):
                        hs.angle(ang)
                        sleep(0.04)
                    sleep(0.25)
                    for j in range(1, 31):
                        f = (1 - cos(pi * j / 30)) / 2
                        for hs, x, y in zip(h_servos, h_down, h_up):
                            hs.angle(x + f * (y - x))
                        sleep(0.024)
                    sleep(1.8)
                    for j in range(1, 25):
                        f = (1 - cos(pi * j / 24)) / 2
                        for hs, x, y in zip(h_servos, h_up, h_zero):
                            hs.angle(x + f * (y - x))
                        sleep(0.024)
                elif args.action == "surprise":
                    offsets = read_head_offsets()
                    h_servos = [Servo(pin) for pin in HEAD_PINS]
                    h_up = clamp_head(0.0, 0.0, 16.0, offsets)
                    h_zero = clamp_head(0.0, 0.0, 0.0, offsets)
                    cur = transition(cur, SURPRISE_UP, 18, dt=0.020, check_tilt=False, allow_abort=True)
                    for hs, ang in zip(h_servos, h_up):
                        hs.angle(ang)
                    sleep(0.85)
                    for hs, ang in zip(h_servos, h_zero):
                        hs.angle(ang)
                transition(cur, SIT_ANGLES, 48, dt=0.025, check_tilt=False)
                wait_settled("after_trick_sit", check_tilt=False)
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
                wait_settled("after_walk_exit", check_tilt=True)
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
