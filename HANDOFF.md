# たこぱいの開発引き継ぎ

2027年1月1日更新。SunFounder PiDog を使って、初めて制御工学に触れる人が実験と結果の読み方を学ぶプロジェクトです。呼び名は「たこぱい」。ファイル名は既存の `tacopi` 表記を残しています。

## 次の担当者が最初に見ること

**直進は連続10周期で約50cm前進。箱の前では左右6段階ずつ測って停止。箱を避けて曲がるところはまだ実証できていません。** 最後の実機試行は脚の動作が0周期、首を正面に戻す指令まで完了。立位の記録があり、低電圧の警告はありませんでした。これは試験終了時の状態です。

実機に接続しなくても、リポジトリ直下で次の2行を実行できます。Python 3.10以降の標準ライブラリだけを使います。

```sh
python3 -m unittest discover -s tests -v
python3 -m experiments.replay
```

2つの配置で「停止」が出れば、記録時の判断を再現できています。1回目の `box` は首だけで測った記録に新しい判定を適用したものです。2回目の `reflector` では実機でその判断を実行しました。生の距離を読む場合は [測定CSV](experiments/data/sweep.csv) を開いてください。

## どこまでできたか

| 観点 | 確認したこと | まだ分からないこと |
| --- | --- | --- |
| サーボ | [181点の角度指令と12系統のゼロ調整](experiments/01-servo.md)を公式の計算と比較 | 軸が実際に動いた角度、荷重によるずれ |
| 直進 | [歩行6試行](experiments/02-walking.md)、[10周期の測定値](experiments/data/walk-10.csv)、[午後のトロット・10周期・電圧記録](experiments/05-trot-and-power.md)、[トロット初動作（0.50s）・ミニトロット（0.40s）](experiments/06-touch-led-and-trot.md)、[P8交換後のウォーク3段階・高速ウォーク（1.95s）・ミニトロット8/8初完走・直進トリム0.915](experiments/08-gait-calibration-and-voice-control.md) | 公式 `Trot`（`0.44s`）の転倒防止、滑り止めと上げ高の関係、移動距離の定量計測 |
| 姿勢 | [脚を1mmずつ指令して再測定](docs/lesson02.md)、[左後ろ脚の接地確認とヨガマットでの傾き復帰](experiments/05-trot-and-power.md)、[`P7`/`P8` 入れ替えテスト](experiments/06-touch-led-and-trot.md)、[硬い床での対角接地校正 `(0.0, 3.25, 3.25, 0.0)`](experiments/08-gait-calibration-and-voice-control.md) | `REFERENCE` の水準器基準確認、硬い床とヨガマットでの歩容比較（`src/tacopi_posture.py` は既存テスト維持のため旧値） |
| タッチ・LED・音声AI・画像認識 | [D2/D3・しっぽ・音声・RGBStrip連動](experiments/06-touch-led-and-trot.md)、[Scribe＋Gemini＋ElevenLabs TTS](experiments/07-voice-ai.md)、[`GPIO 12` 修正・`eleven_v4_turbo`/`pcm_48000`・芸30種・首オフセット0戻し＆`P5=+45°`修正・CSI画像認識＆3方向探索・自律アイドル・完全ローカル顔認識＆話者認識・会話式自動登録・充電「えさ」／腹減り＆LLM一言生成（`temperature=1.0`）・`.speech.lock`ミュート＆Gemini単独移動抑止＆アイドル中の声掛け優先・minimum-jerk静音化＆低信頼度聞き返し＆安全復帰3ステップ＆顔認識`1.5s`化・ミニ落語（上下＋LED保持＋ネタ帳先読み）・Jevオフ運用＆現在時刻注入](experiments/08-gait-calibration-and-voice-control.md) | USBマイクカード名の自動検出、複数ターンの会話声紋収集の実機確認、`gemini-4-carbon` 16k設定でのネタ帳補充確認、未試行の芸や「伏せ→お手」再試行の個別確認 |
| 箱の回避 | [検知・停止・左右の測距](docs/lesson03.md)を実機で確認。左右の旋回指令は模擬テストを通過 | 実際の旋回角、横への移動量、箱との最小間隔、通過の成否 |
| 撮影と音声 | [内蔵カメラ（OV5647）の切り分けとケーブル交換復旧](experiments/camera-csi.md)、[外付けカメラ、マイク、発話、LED](experiments/04-peripherals.md)、[CSIカメラ×Gemini Vision実機応答](experiments/08-gait-calibration-and-voice-control.md) | 自律歩行への視覚活用の検討 |

## 一番新しい実験

正面の箱は約82cm。左斜め前に平らな反射物を追加しても、左32°では83〜87cmと166cm、左35°では85〜99cmと163cmが混在しました。右は約82cmでそろいました。反射した場所を特定できず、左の奥へ安全に進めるという証拠は不足しています。角度はサーボへの指令値で、測距した物体の方位を直接測った値ではありません。

1. [角度ごとの数値と判定方法](experiments/03-sweep.md) を読み、[再現プログラム](experiments/replay.py) を実行する。
2. [進路の判断](src/tacopi_patrol.py) は `distance`、`inspect_sweep`、`sweep_choice`、`patrol` の順に追う。欠測を無限遠として扱うと、障害物を見落としたときに進んでしまう。
3. **次は首だけで比較する。** 本体と反射物は同じ位置に置き、正面の箱の有無だけを変えて各3回測る。左32°と35°の近い反射が箱を外すと消えるか、角度ごとの有効回数と最短距離を比較する。一度に変える条件を一つに絞る。
4. 曲がれる見通しが立ったら、平らで開けた床で1周期だけ旋回を試し、床の目印で向きと横移動を測る。曲がる指令の完了と、胴体が箱を通過したことを分けて記録する。

## 実機の前提

- Raspberry Pi 4 Model B、PiDog Standard V1、`robot_hat_v5x`（`spk_en = GPIO 12`、`tacopi-say` と `tacopi_companion.py` は `robot_hat.__device__.spk_en` を自動検出）、Raspberry Pi OS 64-bit Trixie。実機は Python 3.13.5、pidog 1.4.0、robot_hat 2.5.8、smbus2 0.4.3。
- 実機の `~/pidog-lab` に [姿勢計算](src/tacopi_posture.py)、[歩行](src/tacopi_walk.py)、[自律歩行](src/tacopi_patrol.py) に加え、[高速歩行](tools/pi/tacopi_fast_walk.py)、[対角校正](tools/pi/tacopi_cal_legs.py)、[音声動作ランナー](tools/pi/tacopi_action.py)、[ローカル顔認識](tools/pi/tacopi_face.py)、[ローカル話者認識](tools/pi/tacopi_speaker.py)、[コンパニオン](tools/pi/tacopi_companion.py) を配置。実機側の `tacopi_posture.py` は 12/31 校正後の `DOWN_MM = (0.0, 3.25, 3.25, 0.0)` に更新済み（公開版 `src/` はテスト整合のため旧値）。顔・声紋の特徴量プロファイルはリポジトリ外の `~/.config/tacopi/`（`chmod 600`）にのみ保存します。起動時の自動歩行はありません。
- 犬から見て左前 P2・P3、右前 P7・P8、左後 P0・P1、右後 P10・P11。足先の初期補正は実機の 12/31 校正後で `(0.0, 3.25, 3.25, 0.0)`。P9はしっぽ。首はP4が左右、P6が傾き、P5が上下（`pidog.py` 準拠で **`HEAD_PITCH_OFFSET = +45°`**、範囲 `0..+75°`）。首の物理修復に伴い、実機の `~/.config/pidog/pidog.conf` の `head_servo_offset_list` は **`[0, 0, 0]`** に更新済み（旧 `-20°`／`-41°` の二重適用に注意）。
- SH3001 の読み値は左右−4.31°、前後＋0.55°が目視でまっすぐだったときの基準。姿勢制御の許容幅は各±1.2°、通常の歩行開始は各±2.5°以内です。この個体の数値を別の機体にそのまま適用しないでください。
- [10周期の試行関数](experiments/ten_cycles.py) は当時の一時コードを記録用に整理したものです。通常の歩行は1〜2周期、自律歩行は最大3周期。実機で異なるディレクトリのコピーを同時使用すると、状態や排他制御を共有できません。

### 再開前の確認

実機の端末で次を実行すると、脚や首を動かさず姿勢と電圧を確認できます。接続先と鍵は利用者の環境で管理しています。

```sh
cd ~/pidog-lab
vcgencmd get_throttled
~/.venvs/pidog/bin/python tacopi_walk.py --check
```

電源の低下と再起動を経験しています。電圧は動作中にも確認し、前回の立位の記録を今の接地の証明にしないでください。脚の実角度は読み戻せません。`.posture.json` は最後の指令を記録します。再起動や中断後は、基準立位が実際に指令済みと確認できるまで前回の値を引き継ぎません。状態ファイルを手で書き換えて歩行を再開しないでください。

[首だけの確認と自律歩行の使い方](docs/lesson03.md) を参照してください。首だけの測定でも外付けカメラとケーブルが動きます。脚の運転時は人や段差がなく、いつでも停止できる環境で行います。ソフトの停止要求は電源を遮断せず、サーボの保持が続く場合があります。
