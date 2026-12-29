"""実験02の連続10周期版。試行時の関数を記録用に保存。自動呼び出しなし。
実機の attempt() は全脚を動かす。通常の歩行コマンドとは別の実験。
"""

from contextlib import ExitStack
import fcntl
from math import ceil, hypot
from time import sleep
from src.tacopi_walk import (
    BOOT_ID,
    ROOT,
    Halt,
    Rig,
    Trim,
    control,
    delta,
    read_state,
    save_state,
    stance,
    trajectory,
)


class Track(Rig):
    phase = (0, 0)

    def guard(self, walking):
        try:
            return super().guard(walking)
        except Halt as exc:
            raw = self.raw()
            print(
                "stop at cycle/frame",
                self.phase,
                "inclination",
                control.inclination(*raw),
                "V",
                self.voltage(),
                flush=True,
            )
            raise


def ten(rig, initial, path):
    rig.transition(stance(initial), path[0], 72, True)
    completed = 0
    for i in range(10):
        if i:
            rig.transition(path[-1], path[0], 4, True)
        for a, b in zip(path, path[1:]):
            rig.phase = (i + 1, path.index(a))
            rig.transition(a, b, max(4, ceil(delta(a, b) / 2.4)), True)
        completed += 1
        print("歩行完了", completed, "/ 10", flush=True)
        if completed == 10:
            break
        pose, v = rig.guard(True)
        distances = [rig.ping(), rig.ping()]
        err = control.errors(pose)
        print(
            "次の周期の前",
            distances,
            "cm",
            round(v, 2),
            "V",
            tuple(round(x, 2) for x in pose),
            flush=True,
        )
        if (
            not all(50 <= d <= 400 for d in distances)
            or v < 7.4
            or max(map(abs, err)) > 7
        ):
            print("追加の周期を中止", flush=True)
            break
    rig.transition(path[-1], stance(Trim()), 72, True)
    return completed


def attempt():
    with ExitStack() as stack:
        lock = stack.enter_context((ROOT / ".posture.lock").open("a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        boot = BOOT_ID.read_text().strip()
        initial = read_state(boot)
        rig = Track(stack)
        path = trajectory(False)
        if delta(path[-1], path[0]) > 3 or delta(stance(initial), stance(Trim())) > 3:
            raise Halt("開始時の脚の指令が想定外")
        rig.open_sonar(stack)
        p = rig.read()
        rig.clearance()
        q = rig.read()
        for pos in [p, q]:
            e = control.standing_errors(pos)
            if max(map(abs, e)) > 2.5 or hypot(*e) > 5 or delta(p, q) > 0.35:
                raise Halt("安定した立位を確認できない")
        rig.clearance()
        save_state(boot, None)
        completed = ten(rig, initial, path)
        sleep(1.8)
        print("立位指令完了", completed, flush=True)
        first = rig.read()
        control.standing_errors(first)
        result, reason = control.correct(rig.read, rig.adjust, Trim())
        sleep(1.5)
        err = control.standing_errors(rig.read())
        save_state(boot, result)
        print("終了", completed, reason, result, "残りのずれ", err, flush=True)
