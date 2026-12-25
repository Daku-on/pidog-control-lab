"""Compare commands without initializing the Robot HAT or moving any motors."""

import ast
import hashlib
import sys
from pathlib import Path
from unittest.mock import Mock

from src.lesson01 import angle_to_us


def check_angles():
    from robot_hat import Servo

    stub = Mock(MIN_PW=Servo.MIN_PW, MAX_PW=Servo.MAX_PW)
    for deg in range(-90, 91):
        Servo.angle(stub, deg)
        actual = stub.pulse_width_time.call_args.args[0]
        if abs(actual - angle_to_us(deg)) > 1e-8:
            raise ValueError((deg, actual))
    print("181 angle conversions matched")


def check_sequence(path):
    data = path.read_bytes()
    expected = "9d5dd7b4a5add356b6b45ee960d10c841189f3712c86f6e4f06e9c97cc7ba74a"
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("Reference file differs from the tested revision")
    # Extract only the loop, excluding the controller reset and the infinite wait.
    loop, = [n for n in ast.walk(ast.parse(data)) if isinstance(n, ast.For)]
    events = []

    class Recorder:
        def __init__(self, channel):
            self.channel = channel

        def angle(self, deg):
            events.append((self.channel, deg))

    code = compile(ast.Module(body=[loop], type_ignores=[]), str(path), "exec")
    exec(code, {"__builtins__": {}, "range": range, "Servo": Recorder,
                "print": lambda *_: None, "sleep": lambda _: None})
    if events != [(i, a) for i in range(12) for a in (10, 0)]:
        raise ValueError(events)
    print("24 commands matched across 12 channels")


if __name__ == "__main__":
    check_angles()
    check_sequence(Path(sys.argv[1]))
