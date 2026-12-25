"""PiDog 第1回。電気信号の長さを計算するだけで、実機には送信しません。"""

# ここを変えて試してみよう。単位は度。
target_deg = 0

# Robot HAT 2.5.8 の Servo.angle() と同じ換算です。
# 引数は目標角度、戻り値は信号をオンにする時間（マイクロ秒）。
def angle_to_us(angle_deg):
    angle_deg = max(-90, min(90, angle_deg))
    return 500 + (angle_deg + 90) * 2000 / 180


if __name__ == "__main__":
    # 仕様から答えが分かる3点で、式が合っているか確かめます。
    assert angle_to_us(-90) == 500
    assert angle_to_us(0) == 1500
    assert angle_to_us(90) == 2500

    pulse_us = angle_to_us(target_deg)
    print(f"指定した角度  {target_deg} 度")
    print(f"オンの長さ    {pulse_us:.1f} マイクロ秒")
    print(f"20ミリ秒のうち {pulse_us / 1000:.3f} ミリ秒だけオン")
    print("計算のみ。実際の角度は測定していません。")
