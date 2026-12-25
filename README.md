# PiDog Control Lab

SunFounder PiDog の四脚ロボットを使って、角度の指令が脚の動きになるまでを調べる制御工学の学習記録です。

## 01　0度を指示すると、信号は何秒オンになる？

Robot HAT の設定では、0度の指令は **20ミリ秒ごとに1.5ミリ秒オン** に相当します。Python で角度から信号の長さを計算し、公式ライブラリが出す指令と比較しました。

| 検証項目 | 結果 |
| --- | --- |
| −90度から＋90度までの整数角度 | 181点すべてで公式の計算値と一致 |
| ゼロ調整の指令順序 | 全12チャンネルで10度から0度の順、合計24指令 |
| 実際の電気信号・軸の角度 | 未測定。組み立て時に確認予定 |

[初めての方向けの解説](docs/lesson01.md) · [計算コード](src/lesson01.py) · [実験記録と再現手順](experiments/01-servo.md)

## 手元で試す

Python 3.10 以降の標準ライブラリだけで試せます。下のコマンドはモーターを動かしません。

```sh
git clone https://github.com/Daku-on/pidog-control-lab.git
cd pidog-control-lab
python3 -m src.lesson01
python3 -m unittest discover -s tests -v
```

[公式コードとの比較](experiments/01-servo.md)は Raspberry Pi 上で別途実行します。

## 使用機材と次の実験

Raspberry Pi 4 Model B（8GB）と PiDog Standard（V1、Robot HAT V4）を使用します。次は、サーボを基準位置に合わせ、脚を取り付けたときの姿勢を記録します。
