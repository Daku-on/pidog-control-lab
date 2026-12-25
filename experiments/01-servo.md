# 実験01　角度指令とゼロ調整

2026年12月25日 · Raspberry Pi 4B · Raspberry Pi OS 64-bit（Trixie）· Python 3.13.5

## 仮説と判定方法

目標角度が1度増えると、オン時間は約11.11マイクロ秒増えると予想しました。−90度では500マイクロ秒、＋90度では2,500マイクロ秒なので、差の2,000を180で割って求めます。

1. 公式の [Robot HAT 2.5.8](https://github.com/sunfounder/robot-hat/blob/074e167f4055ed5176147c03279d748eb722c466/robot_hat/servo.py) の出力先を記録用の代役に置き換え、丸め処理前の数値を取得します。−90度から＋90度まで1度刻みで、計算値との差が各点で 0.00000001 マイクロ秒以内なら合格です。
2. [PiDog 1.4.0 のゼロ調整スクリプト](https://github.com/sunfounder/pidog/blob/cee4bff0874641143c1dad101a40ba88897a4c20/examples/servo_zeroing.py) から繰り返し部分だけを取り出します。サーボの代役に記録させた指令が、チャンネル0から11の順に各10度、0度であれば合格です。

## 再現方法

上記の Robot HAT が使える Raspberry Pi の Python 環境で、リポジトリのルートから実行します。比較プログラムはゼロ調整ファイルの SHA-256 を照合し、検証した版と異なる場合は停止します。

```sh
git clone https://github.com/sunfounder/pidog.git reference-pidog
git -C reference-pidog checkout cee4bff0874641143c1dad101a40ba88897a4c20
python3 -m experiments.compare reference-pidog/examples/servo_zeroing.py
```

## 結果と限界

181点の角度変換、12チャンネルの計24指令がすべて一致しました。数値の許容差はソフトウェア同士の比較用です。電気信号の時間精度や実際の軸の角度を保証するものではありません。

次は0度を指示した状態で、軸と脚の取り付け位置を記録します。左右の脚で姿勢が異なるときに、指令値と機械的な取り付けの影響を切り分けるためです。
