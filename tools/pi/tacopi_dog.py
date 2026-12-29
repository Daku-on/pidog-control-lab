"""tacopi用。from tacopi_dog import Pidog で使う。起動すると全身が動く。"""
from ast import literal_eval
from robot_hat.filedb import fileDB
from pidog.pidog import Pidog as BaseDog, config_file

class Pidog(BaseDog):
    """P6の水平位置は実測で−41度。標準補正−20度と追加分を一度ずつ適用。"""
    TRIM = -21
    # 実際に試したP6の範囲（−44〜0度）内に制限する。
    HEAD_ROLL_MIN = -24
    HEAD_ROLL_MAX = 20

    @classmethod
    def _trim(cls, angles):
        yaw, roll, pitch = angles
        return [yaw, max(cls.HEAD_ROLL_MIN, min(cls.HEAD_ROLL_MAX, roll + cls.TRIM)), pitch]

    def __init__(self, **kwargs):
        offsets = literal_eval(fileDB(config_file).get("head_servo_offset_list", "[]"))
        if len(offsets) != 3 or offsets[1] != -20:
            raise ValueError("P6の標準補正値が変更されています。再調整してください。")
        if list(kwargs.get("head_pins", self.DEFAULT_HEAD_PINS)) != [4,6,5]:
            raise ValueError("首の配線はP4・P6・P5専用です")
        initial = kwargs.pop("head_init_angles", None)
        super().__init__(head_init_angles=self._trim([0,0,0] if initial is None else initial), **kwargs)

    def head_rpy_to_angle(self, target_yrp, roll_comp=0, pitch_comp=0):
        return self._trim(super().head_rpy_to_angle(target_yrp, roll_comp, pitch_comp))

    def head_move_raw(self, target_angles, immediately=True, speed=50):
        return super().head_move_raw([self._trim(a) for a in target_angles], immediately, speed)

    def set_head_offsets(self, cali_list):
        raise ValueError("このクラスは補正済みです。再校正には標準のPidogを使用してください。")
