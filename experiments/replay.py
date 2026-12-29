"""実測した距離だけで、2配置の進路判断を再現する。実機への接続なし。"""

import csv
from itertools import groupby
from pathlib import Path

from src.tacopi_patrol import WIDE_SWEEP, NAMES, distance, stable_pair, sweep_choice

DATA = Path(__file__).parent / "data" / "sweep.csv"


def replay(path=DATA):
    expected = [0, *WIDE_SWEEP, 0, *(-a for a in WIDE_SWEEP), 0]
    with path.open(encoding="utf-8", newline="") as stream:
        for scene, group in groupby(csv.DictReader(stream), key=lambda r: r["scene"]):
            rows = list(group)
            if [int(row["yaw_deg"]) for row in rows] != expected:
                raise ValueError(f"{scene} の測定順序が違います")
            values = [distance([float(r[f"cm{i}"]) for i in range(1, 8)]) for r in rows]
            n = len(WIDE_SWEEP)
            front = stable_pair(stable_pair(values[0], values[n + 1]), values[-1])
            left, right = values[1 : n + 1], values[n + 2 : -1]
            yield scene, front, left, right, sweep_choice(front, left, right)


if __name__ == "__main__":
    for scene, front, left, right, decision in replay():
        print(scene, "正面", front, "左", left, "右", right, "判断", NAMES[decision])
