"""たこぱいの停止後の姿勢調整。単位は度と mm。実機への入出力は呼び出し側で行う。"""

from dataclasses import dataclass
from math import atan2, degrees, hypot, isfinite, radians, sin
from statistics import median, pstdev

# この機体で、四足が着き、目視で水平だったときの読み値。
REFERENCE = (-4.31, 0.55)
BAND = 1.2
MAX_STEP_MM = 1.0
MAX_TOTAL_MM = 6.0
MAX_STEPS = 9
HALF_SPAN = (49.0, 58.5)  # PiDog BODY_WIDTH と BODY_LENGTH の半分
PINS = (2, 3, 7, 8, 0, 1, 10, 11)
DOWN_MM = (2.0, 0.0, 0.0, 1.5)
BASE = ((-15, 95), (-15, 95), (5, 90), (5, 90))


class Halt(RuntimeError):
    """異常を検出。これ以上の新しい角度指令を禁止する。"""


class Unsettled(Halt):
    """測定は有効だが、まだ揺れている。待機中だけ再測定できる。"""


def inclination(x, y, z):
    return degrees(atan2(-z, hypot(x, y))), degrees(atan2(-y, hypot(x, z)))


def errors(pose):
    r, p = pose
    if not (isfinite(r) and isfinite(p) and abs(r) <= 16 and abs(p) <= 17):
        raise Halt("傾き過大または計測エラー")
    return REFERENCE[0] - r, REFERENCE[1] - p


def standing_errors(pose):
    err = errors(pose)
    if max(map(abs, err)) > 8.0:
        raise Halt("基準からのずれが大きいため、新しい補正を中止")
    return err


def settled(samples):
    """2g 設定でこの個体が静止時に示す長さは約26600。絶対角の校正には使わない。"""
    if len(samples) < 20:
        raise Halt("データ不足")
    values = []
    for x, y, z in samples:
        if not (x < 0 and 23500 <= hypot(x, y, z) <= 29600):
            raise Halt("加速度の範囲外")
        pose = inclination(x, y, z)
        errors(pose)
        values.append(pose)
    axes = tuple(zip(*values))
    if any(pstdev(a) > 0.45 or max(a) - min(a) > 1.8 for a in axes):
        raise Unsettled("静止を確認できない")
    return tuple(median(a) for a in axes)


@dataclass(frozen=True)
class Trim:
    right: float = 0.0  # 正なら右脚を伸ばし、左脚を縮める
    front: float = 0.0  # 正なら前脚を伸ばし、後脚を縮める

    def __post_init__(self):
        if not (abs(self.right) + abs(self.front) <= MAX_TOTAL_MM + 1e-8):
            raise Halt("足先の補正限界")

    def offsets(self):
        r, f = self.right, self.front
        return (-r + f, r + f, -r - f, r - f)

    def feet(self):
        return [
            [x, z + d + adj] for (x, z), d, adj in zip(BASE, DOWN_MM, self.offsets())
        ]


def propose(trim, pose):
    """誤差が大きい軸から少しずつ直し、4脚の平均高さを一定にする。"""
    err = errors(pose)
    axis = 0 if abs(err[0]) >= abs(err[1]) else 1
    if abs(err[axis]) <= BAND:
        return trim
    change = 0.65 * HALF_SPAN[axis] * sin(radians(err[axis]))
    values = [trim.right, trim.front]
    limit = max(0, MAX_TOTAL_MM - abs(values[1 - axis]))
    step = max(-MAX_STEP_MM, min(MAX_STEP_MM, change))
    values[axis] = max(-limit, min(limit, values[axis] + step))
    return Trim(*values)


def barely_changed(before, after):
    """静止時の測定のばらつきと同程度の変化か。"""
    return (
        max(abs(a - b) for a, b in zip(before, after)) <= 0.2
        and hypot(*after) <= hypot(*before) + 0.12
    )


def correct(read, move, initial=Trim(), steps=MAX_STEPS):
    """read は静止を検証して角度を返し、move は現在と次の補正を受け取る。
    電圧・姿勢・通信エラーはそのまま呼び出し側に渡し、復帰動作も行わない。
    """
    if not 1 <= steps <= MAX_STEPS:
        raise ValueError("steps")
    trim, pose = initial, read()
    n = 0
    extra_used = False
    while True:
        old = standing_errors(pose)
        if max(map(abs, old)) <= BAND:
            return trim, "within_band"
        if n == steps:
            return trim, "step_limit"
        nxt = propose(trim, pose)
        if max(abs(a - b) for a, b in zip(trim.offsets(), nxt.offsets())) < 0.15:
            return trim, "travel_limit"
        move(trim, nxt)
        n += 1
        pose = read()
        new = standing_errors(pose)
        axis = 0 if trim.right != nxt.right else 1
        previous = [trim]
        # 大きな傾きに対し1mmの効果がノイズに埋もれたら、もう一度静止を確認。
        # その場合だけ同じ軸をもう1段試す。1回の制御で一度まで。
        if (
            not extra_used
            and n < steps
            and abs(old[axis]) >= 4
            and barely_changed(old, new)
        ):
            pose = read()
            new = standing_errors(pose)
            trial = propose(nxt, pose)
            same = (trial.right != nxt.right) == (axis == 0)
            room = (
                max(abs(a - b) for a, b in zip(nxt.offsets(), trial.offsets())) >= 0.15
            )
            if barely_changed(old, new) and same and room:
                extra_used = True
                previous.append(nxt)
                move(nxt, trial)
                n += 1
                nxt = trial
                pose = read()
                new = standing_errors(pose)
        progress = abs(old[axis]) - abs(new[axis])
        if progress < 0.12 or hypot(*new) >= hypot(*old):
            # 計測が正常な場合だけ来た経路を1段ずつ戻る。
            for target in reversed(previous):
                move(nxt, target)
                returned = standing_errors(read())
                if max(map(abs, returned)) <= BAND:
                    return target, "within_band"
                if hypot(*returned) > hypot(*new) + 0.5:
                    return target, "stop_during_return"
                nxt, new = target, returned
            return nxt, "reverted"
        trim = nxt
        # 脚の荷重が移ると、1mmで予想より大きく姿勢が変わる場合がある。
        # 目標を通り越したらその場で逆向きの補正を繰り返さない。
        if max(map(abs, new)) <= BAND:
            return trim, "within_band"
        if old[axis] * new[axis] < 0 or abs(new[axis] - old[axis]) > 3:
            return trim, "settled_after_shift"
