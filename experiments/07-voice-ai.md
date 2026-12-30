# 実験07　オフライン音声認識から3段AI音声会話へ（IPv6 DNS 5秒遅延の特定と解消）

2026年12月29日夜 · [コンパニオン実装](../tools/pi/tacopi_companion.py) · [タッチ＋LEDと`P8`切り分け](06-touch-led-and-trot.md)

脚の修理待ちのあいだ、脚サーボを一切動かさず、タッチ（`D2/D3`）・しっぽ（`P9`）・胸LED（`0x74`）・USBマイク・スピーカーだけで音声会話を構築しました。

## 1. 待機LEDの不具合修正

待機中に `monochromatic` を使うと、`RGBStrip.show()` が float を渡して `Third argument must be a list of at least one, but not more than 32 integers` で停止しました。待機モードを整数出力の `boom`（`cyan`, `bps=0.6, brightness=0.7`）へ変更し、安定点灯を確認しました。

## 2. オフライン Vosk（`vosk-model-small-ja-0.22`）で分かったこと

| 発話 | 認識された文字列 | 原因と対処 |
| --- | --- | --- |
| こんにちは | `今日 は` / `えーと 今日 は` / `日 は` | 同音漢字変換・フィラー混入・語頭欠け。フィラー除去と表記ゆれを追加して対応 |
| いぬ | `犬` | キーワード判定より先に `len < 2` で破棄していた。順序を入れ替えて対応 |
| わん | `は` / `は う` | 1音節で認識が不安定。`はう` 等を追加（`は` 単独は誤爆防止のため除外） |

タッチ＋LED＋発話の同時動作でも、発話中（および終了後 `0.9s`）のマイクミュートにより自分の声へのループ反応は起きませんでした。

## 3. 3段AI音声会話の構成（キーはディスク非保存）

1. **聞き取り（STT）**: ElevenLabs Scribe（`scribe_v3`, `language_code="jpn"`, 音量VAD＋`0.40s` 先読みバッファ＋無音 `0.65s` 確定）
2. **返事生成（LLM）**: Gemini API（直近6ターンの会話履歴、JSON `{"reply", "mood", "wag"}` で返答・LED色・しっぽを連動。失敗時はルール応答へフォールバック）
3. **読み上げ（TTS）**: ElevenLabs TTS（`eleven_flash_v2_5`, `mp3_44100_128` → `ffmpeg` → `aplay`、失敗時は OpenJTalk へフォールバック）

APIキーは **1Password CLI（`op read`）から SSH の標準入力経由でメモリにのみ渡し**（`--keys-stdin`）、ラズパイのディスクやログには一切残していません。

### Gemini モデルの確認結果（2026年12月29日実測）

- `gemini-2.5-flash`: 非推奨（自動ルーティング対象）
- `gemini-helium`（`thinkingLevel: minimal`）: 検証時は `503`（一時的な高負荷）
- `gemini-4-hydrogen`（`thinkingLevel: low`、`minimal` は非対応）: `4.20s`（別試行では15sタイムアウト）
- `gemini-3.5-flash-lite`（`thinkingLevel: minimal`）: **`0.95〜1.32s`**

以上を踏まえ、主系 `gemini-3.5-flash-lite` → 予備 `gemini-4-hydrogen` → ルール応答の構成にしました。

## 4. 50秒超 → 約2.6秒（約20倍高速化）の原因と対策

3段構成の初回実行では、話してから声が出るまで50秒以上かかり、待機中のなでなで発話が先に再生ロックを取って Gemini の返答が `say=False` で落ちる症状が出ました。

計測の結果、**CPU は 97.9% アイドル・メモリは 7.4GB 空き**で、犯人は **DNS の IPv6（`AAAA`）問い合わせタイムアウト（毎回約5.0秒）** でした。

| 宛先 | 通常（IPv4+IPv6） | IPv4のみ（`curl -4`） |
| --- | ---: | ---: |
| `api.elevenlabs.io` | `dns=5.072s`（全体 `5.386s`） | **`dns=0.004s`（全体 `0.273s`）** |
| `generativelanguage.googleapis.com` | `dns=5.015s`（全体 `5.179s`） | **`dns=0.004s`（全体 `0.113s`）** |

OS のネットワーク設定には触れず、アプリ側で次の対策を入れました。

1. `urllib3.util.connection.allowed_gai_family` を `socket.AF_INET` に固定（5秒待ちを解消）
2. `requests.Session()` で HTTP Keep-Alive（TLS再接続を削減）
3. 固定のなでなで／タッチセリフをメモリに TTS キャッシュ
4. `gemini-3.5-flash-lite` を主系へ変更

### 修正前後の実測比較

| 段階 | 修正前 | 修正後（初回 / 継続時） |
| --- | ---: | ---: |
| ① Scribe（聞き取り） | `5.93s` | **`0.56s`**（`0.53〜0.61s`） |
| ② Gemini（返事生成） | `25.78s`（15sタイムアウト含む） | **`0.95s`** |
| ③ ElevenLabs TTS（API＋`ffmpeg`変換） | 約 `22s`（再生含め `27.13s`） | **`1.13s`**（`api=0.74s→0.21〜0.31s` + `ff=0.37〜0.39s`） |
| **話し終えてから声が出るまで** | **約 50 秒超** | **初回 `2.64s` / 継続時 約 `2.1s`** |

※ `play` 時間（約 `1.3〜4.9s`）は音声そのものの長さです。環境音で短い空の `Scribe結果: 「」` が2回出たため、必要なら `--vad-min-rms`（既定 `450`）を上げます。

## 5. しりとり対応（LLM比較と専用エンジン化）

通常会話では `gemini-3.5-flash-lite`（`0.95s`）が快適でしたが、しりとりでは `ルビー → るびーのび`、`カバ → ばらのば` などかな末尾の判定ミスが目立ちました。`ぬいぐるみ` をお題にした横並び確認の結果は次のとおりです。

| モデル | 応答時間 | 結果 |
| --- | ---: | --- |
| `gemini-3.8-flash` | `6.09s` | タイムアウト |
| `gemini-3.6-flash` / `3.5-flash` / `helium` | `1.31〜1.92s` | `503`（一時混雑） |
| `gemini-3.1-flash-lite` | `1.12s` | `いか`（頭文字ミス） |
| `gemini-4-hydrogen`（`thinkingLevel: low`） | `3.71s` | `みかん`（頭文字は正解、末尾 `ん`） |

そこで [tacopi_companion.py](../tools/pi/tacopi_companion.py) に Python 製の **`ShiritoriGame`**（148語・行き止まりなし・`ん` 終わり除外）を組み込みました。

- かな入力は `0.00s` で厳密判定（長音 `ー` 除去、小文字正規化、既出・`ん` 判定）。
- 漢字は定番・同字異訓の辞書（`LOCAL_READINGS`: `子犬→こいぬ`、`薪→まき/たきぎ` など）で即解決し、未知の漢字は Gemini に最大3件の読み候補 JSON（`{"readings":[...]}`）を聞いて現在の頭文字に合う読みを優先。
- 記号のみ（`「。」`）は無言スキップ、空白混入（`しりと りし お`）でもしりとり発動。
- 通常会話の Gemini フォールバックは `gemini-4-hydrogen → 3.5-flash-lite → 3.1-flash-lite → helium`（各 `timeout=6s`）へ拡張。

実機ラリーでは `ねこ → 子犬 → ぬま → マッチ → ちーず → ズートピア → あり → リンゴ → ごま` の連続成立を確認しました。最後の `薪` / `子犬` 読み改善はローカル単体テスト済みで、次回起動時に実機確認予定です。

## 次にやること

- 電源オフ状態で「右前・下」サーボを点検・交換し、`P7` = 右前・上 / `P8` = 右前・下 の配線に戻す（[実験06](06-touch-led-and-trot.md)）。
- 改善版 `ShiritoriGame` の実機確認、`gemini-helium` の混雑解消後の速度・応答品質比較、部屋の騒音に合わせた `--vad-min-rms` 調整。
