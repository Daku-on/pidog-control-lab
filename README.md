# PiDog Control Lab

SunFounder PiDog の四脚ロボットを使って、角度の指令が脚の動きになるまでを調べる制御工学の学習記録です。

**[開発の引き継ぎと次の実験](HANDOFF.md)** · [歩行の記録](experiments/02-walking.md) · [箱の測距データ](experiments/03-sweep.md) · [カメラと音声](experiments/04-peripherals.md) · [トロット低電圧・10周期・左後脚比較](experiments/05-trot-and-power.md) · [タッチ＋LED連動・トロット初動作・P8切り分け](experiments/06-touch-led-and-trot.md) · [3段AI音声会話とDNS 5秒遅延解消](experiments/07-voice-ai.md) · [P8交換後・校正・直進トリム・音声コマンド＆画像認識](experiments/08-gait-calibration-and-voice-control.md)

`P8` 交換と内蔵カメラ（`ov5647`）復旧後、硬い床での対角接地校正（`(0.0, 3.25, 3.25, 0.0)`）と直進トリム（`right_scale=0.915`）でほぼ直進の高速ウォーク（`1.95s/周期`, `10/10`, `min_V=8.292V`, `throttled=0x0`）およびミニトロット `8/8` 初完走を確認しました。さらに `robot_hat_v5x` のスピーカー制御ピン（`GPIO 12`）を修正し、`eleven_v4_turbo`（`pcm_48000` 直再生）＋ **`Jev` × `gemini-4-carbon` 非同期ルーター**＋関西弁の音声コマンド30種＋カメラ画像認識・3方向探索・自律アイドル挙動・首ピッチ基準 `+45°` 修正・**完全ローカル顔認識（YuNet＋SFace）＆話者認識（CAM++）＋会話式自動登録モード＋充電「えさ」／腹減り監視＆LLM一言生成（`temperature=1.0`）＋外部 `.speech.lock` ミュート／Gemini単独移動抑止／アイドル中の声掛け優先＋minimum-jerk 静音化／低信頼度聞き返し／対称ペア安全復帰／顔認識 `1.5s` 化**まで実機で確認しました。

## 01　0度を指示すると、信号は何秒オンになる？

Robot HAT の設定では、0度の指令は **20ミリ秒ごとに1.5ミリ秒オン** に相当します。Python で角度から信号の長さを計算し、公式ライブラリが出す指令と比較しました。

| 検証項目 | 結果 |
| --- | --- |
| −90度から＋90度までの整数角度 | 181点すべてで公式の計算値と一致 |
| ゼロ調整の指令順序 | 全12チャンネルで10度から0度の順、合計24指令 |
| 実際の電気信号・軸の角度 | 未測定。組み立て後の姿勢は目視とセンサーで確認 |

[初めての方向けの解説](docs/lesson01.md) · [計算コード](src/lesson01.py) · [実験記録と再現手順](experiments/01-servo.md)

## 02　歩いたあとの傾きを自分で直せる？

四足が床に着いていても、胴体には傾きが残ることがあります。たこぱいが歩行後に自分で傾きを測り、脚の長さの指令を少し変えて、その効果を測り直す処理を作りました。実機では同じ1mmの指令でも効果に差が出ました。

[フィードバック制御の解説と実測値](docs/lesson02.md) · [補正の計算](src/tacopi_posture.py) · [歩行への組み込み](src/tacopi_walk.py) · [自動テスト](tests/test_posture.py)

## 03　超音波が返ってこないとき、進んでいい？

正面と左右の距離から、前進・停止・左右どちらかへの旋回を選びます。たこぱいが箱の前で止まった例を使って、測定できない場合の判断も記録しました。

[距離の読み方と実験記録](docs/lesson03.md) · [自律歩行](src/tacopi_patrol.py) · [判断のテスト](tests/test_patrol.py)

## 実機を動かさずに試す

Python 3.10 以降の標準ライブラリだけで試せます。下のコマンドはモーターを動かしません。

```sh
git clone https://github.com/Daku-on/pidog-control-lab.git
cd pidog-control-lab
python3 -m src.lesson01
python3 -m unittest discover -s tests -v
python3 -m experiments.replay
```

[公式コードとの比較](experiments/01-servo.md)は Raspberry Pi 上で別途実行します。

## 使用機材と次の実験

Raspberry Pi 4 Model B（8GB）と PiDog Standard（V1、`robot_hat_v5x` / `spk_en=GPIO12`）を使用します。次は正面の箱の有無だけを変え、左32°と35°で近い反射と遠い反射が混ざる原因を調べます。
