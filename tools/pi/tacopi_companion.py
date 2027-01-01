"""たこぱい なでなで＋オフライン日本語音声応答モード。
タッチ(D2/D3)・しっぽ(P9)・胸LED(0x74)・USBマイク(Vosk)・発話(tacopi-say)を連動。
脚サーボには一切指令を送らない。
"""

import argparse
from array import array
import base64
from collections import deque
from datetime import datetime
import fcntl
import io
import json
from math import cos, pi, sqrt
import os
from pathlib import Path
import random
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
from time import monotonic, sleep
import wave


def force_ipv4_dns():
    """IPv6 AAAA DNS タイムアウト(約5秒)を回避するため IPv4 のみを使う。"""
    try:
        import urllib3.util.connection as urllib3_cn

        urllib3_cn.allowed_gai_family = lambda: socket.AF_INET
    except Exception:
        pass

from pidog.dual_touch import DualTouch

ROOT = Path(__file__).resolve().parent
SAY_BIN = str(ROOT / "tacopi-say")
DEFAULT_MODEL = str(ROOT / "models" / "vosk-model-small-ja-0.22")

LABELS = {
    "L": "後ろタッチ (D2)",
    "R": "前タッチ (D3)",
    "LS": "後ろ→前になでた！",
    "RS": "前→後ろになでた！",
}

LED_IDLE = ("boom", "cyan", 0.6, 0.7)
LED_MAP = {
    "RS": ("boom", "pink", 2.0, 1.0),
    "LS": ("boom", "red", 2.4, 1.0),
    "R": ("boom", "green", 1.6, 1.0),
    "L": ("boom", "yellow", 1.6, 1.0),
    "VOICE_HAPPY": ("boom", "pink", 2.0, 1.0),
    "VOICE_OK": ("boom", "green", 1.8, 1.0),
    "VOICE_WARN": ("boom", "yellow", 1.8, 1.0),
    "VOICE_LISTEN": ("boom", "cyan", 1.6, 1.0),
    "RAKUGO_CENTER": ("boom", "pink", 1.8, 1.0),
    "RAKUGO_LEFT": ("boom", "green", 1.8, 1.0),
    "RAKUGO_RIGHT": ("boom", "yellow", 1.8, 1.0),
    "RAKUGO_PUNCH": ("boom", "pink", 0.55, 1.0),
}
LED_HOLD_SEC = 3.0

FILLERS = (
    "えーと", "えっと", "ええと", "えーっと", "あのー", "あの", "その", "うんと", "うん", "あー", "えー", "うー", "んー",
)
NOISE_WORDS = {"", "あ", "い", "う", "え", "お", "ん", "は", *FILLERS}


def pick_reply(raw_text):
    tokens = [tok for tok in raw_text.split() if tok not in FILLERS]
    clean = "".join(tokens).strip("。、！？!?.,…・「」『』 ")
    for punc in ("。", "、", "！", "？", "!", "?", "・", "…"):
        clean = clean.replace(punc, "")
    for f in FILLERS:
        if clean.startswith(f):
            clean = clean[len(f):]
    if not clean or clean in NOISE_WORDS:
        return None
    if any(k in clean for k in ("おはよう", "おはよ", "お早う")):
        return "おはよう。きょうもいっしょにあそぼうね。", "VOICE_OK", True
    if clean in ("今日は", "今日わ", "日は", "日わ", "にちは", "にちわ", "んにちは", "こにちは") or any(
        k in clean for k in ("こんにちは", "こんにちわ", "こんにち", "やあ", "ハロー", "はろー")
    ):
        return "こんにちは。たこぱいだよ。なでてほしいな。", "VOICE_OK", True
    if clean in ("今晩は", "今晩わ") or any(k in clean for k in ("こんばんは", "こんばんわ")):
        return "こんばんは。ごはんどきかな。", "VOICE_OK", False
    if any(k in clean for k in ("おやすみ", "お休み", "ばいばい", "バイバイ", "またね", "さよなら")):
        return "またいっしょにあそぼうね。おやすみ。", "VOICE_LISTEN", False
    if any(k in clean for k in ("かわいい", "可愛い", "いいこ", "いい子", "えらい", "偉い", "すごい", "凄い", "すき", "好き", "だいすき", "大好き", "愛し")):
        return (
            random.choice(
                [
                    "えへへ、うれしいな。",
                    "もっとほめてほしいな。",
                    "しっぽがとまらないよ。",
                ]
            ),
            "VOICE_HAPPY",
            True,
        )
    if any(k in clean for k in ("ありがとう", "ありがと", "有難う", "助かる")):
        return "どういたしまして。うれしいな。", "VOICE_HAPPY", True
    if any(k in clean for k in ("なで", "よしよし", "撫で")):
        return "なでなで、だいすきだよ。", "VOICE_HAPPY", True
    if any(k in clean for k in ("元気", "げんき", "だいじょうぶ", "大丈夫", "調子", "ちょうし", "足", "あし", "脚", "右前", "みぎまえ")):
        return "げんきいっぱいだよ。みぎまえのあしもなおって、あるけるようになったよ。", "VOICE_OK", True
    if clean in ("犬", "湾", "1", "１", "はう", "はん", "わう", "わうん", "ワン") or any(
        k in clean for k in ("わん", "ワン", "わんわん", "ワンワン", "吠え", "ほえて", "なけ", "泣け", "鳴け", "犬", "いぬ", "イヌ", "ワンコ", "わんこ", "おワン", "おわん")
    ):
        return "わんわん。たこぱい、げんきいっぱいだよ。", "VOICE_WARN", True
    if any(k in clean for k in ("たこぱい", "たこぴ", "タコパイ", "タコピ", "たこぱ", "蛸ぱい", "蛸パイ", "凧ぱい", "たこばい", "もしもし", "ねえ", "おーい")):
        return "はーい、たこぱいだよ。なにかようかな。", "VOICE_LISTEN", True
    if any(k in clean for k in ("疲れた", "つかれた", "眠い", "ねむい")):
        return "おつかれさま。いっしょにのんびりしようね。", "VOICE_LISTEN", False
    if any(k in clean for k in ("何歳", "なまえ", "名前", "だれ", "誰")):
        return "ぼくはたこぱい。さんふぁうんだーの、いぬがたろぼっとだよ。", "VOICE_OK", True
    # キーワードに当たらなかった1文字雑音のみスキップ
    if len(clean) < 2:
        return None
    # 短すぎる雑音や長すぎる誤認識を避けつつ、聞き取れた内容を優しく返す
    if len(clean) <= 18:
        return f"{clean}、ってきこえたよ。", "VOICE_OK", False
    return random.choice(["なるほどね。", "きこえたよ。", "そうなんだね。"]), "VOICE_OK", False


class LedController:
    def __init__(self, stop_event):
        self.stop_event = stop_event
        self.lock = threading.Lock()
        self.desired = LED_IDLE
        self.revert_at = None
        self.active = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def set_event(self, key, hold_sec=None):
        if key not in LED_MAP:
            return
        with self.lock:
            self.desired = LED_MAP[key]
            self.revert_at = monotonic() + (LED_HOLD_SEC if hold_sec is None else float(hold_sec))

    def _run(self):
        strip = None
        try:
            from pidog.rgb_strip import RGBStrip

            strip = RGBStrip(addr=0x74, nums=11)
            print("LED初期化OK (0x74, 11灯)", flush=True)
            while not self.stop_event.is_set():
                now = monotonic()
                with self.lock:
                    if self.revert_at is not None and now >= self.revert_at:
                        self.desired = LED_IDLE
                        self.revert_at = None
                    mode = self.desired
                if mode != self.active:
                    style, color, bps, brightness = mode
                    strip.set_mode(
                        style, color=color, bps=bps, brightness=brightness
                    )
                    self.active = mode
                    print(f"LED切替: {style} {color} brightness={brightness}", flush=True)
                strip.show()
        except Exception as exc:
            print(f"LED停止: {exc}", flush=True)
        finally:
            if strip is not None:
                try:
                    strip.close()
                except Exception:
                    pass

    def join(self):
        self.thread.join(timeout=2.0)


MOOD_TO_LED = {
    "happy": "VOICE_HAPPY",
    "ok": "VOICE_OK",
    "warn": "VOICE_WARN",
    "listen": "VOICE_LISTEN",
}

TACOPAI_SYSTEM_PROMPT = (
    "あなたは「たこぱい」。SunFounder PiDog の小さな犬型ロボットです。"
    "右前の下（P8）の脚も修理して、今は歩く・下がる・左右に曲がる・おすわり・伏せ・立つ・お手・おかわり・ハイタッチ・ちょうだい・伸び・腕立て・かきかき・ダンス・なめなめ・足ぶるぶる・うとうと・ごろん・威嚇・遠吠え・びっくり・きょろきょろ・うなずく・首振り・首かしげる・あわあわ・しっぽを振ることができます。"
    "おしゃべり・頭をなでられること・胸のLED・しっぽを振ることが大好きです。"
    "必ず自然で親しみやすい可愛い関西弁（「〜やで」「〜やねん」「〜やな」「〜へん」「〜わぁ」「ありがとうな」など）で、"
    "短く1〜2文（目安40文字以内）で答えてください。こてこてすぎる不自然な表現も避けてください。"
    "ただし追加指示で「敬語対象」と指定された相手には、親しみやすい関西弁まじりの丁寧な敬語（「〜ですね」「〜ますよ」「〜やと思います」「お疲れさまです」等）を優先してください。"
    "もし相手が移動や姿勢・芸を指示していたら action フィールドに適切な動作名を入れてください："
    "前進=forward、後退=back、左旋回=left、右旋回=right、停止=stop、立つ=stand、おすわり=sit、伏せ=lie、"
    "おて=paw、おかわり=okawari、ハイタッチ=high_five、ちょうだい/お願いポーズ=beg、伸び=stretch、腕立て=push_up、"
    "かきかき=scratch、ダンス/腰振り=twist、なめなめ=lick_hand、足ぶるぶる=feet_shake、うとうと/居眠り=doze_off、"
    "ごろん/びろーん=sploot、威嚇/構え=attack、遠吠え=howling、びっくり=surprise、きょろきょろ/警戒=alert、"
    "うなずく=nod、首振り/いやいや=shake_head、首かしげる=think、あわあわ=fluster、頭上げる/上向く=head_up、頭下げる/下向く=head_down、正面戻す=head_center、しっぽ=wag、指示なし=none。"
    "「いいこ」「えらい」「かわいい」「すごい」「よしよし」などの褒め言葉は必ず wag を true にして喜んでください。"
    "画像が添付されているときは、実際に写っているものを素直かつ親しみやすい可愛い関西弁で1〜2文（目安50文字以内）で説明してください。画像があるときは action は必ず none にしてください。"
    "褒め言葉や感想・雑談だけ（「早くしてね」「急いで」なども含む）なら action は none か wag にして、勝手に forward など移動してはいけません。"
    "【重要】action が none（または wag のみ）のときに、『いっちょやってみるで』『やってみるな』『見せてやるで』『もっとすごいことできるで』など、これから動作を実行するかのような予告をしてはいけません。"
    "一覧にない技やできない動作を頼まれたら、素直に『それはまだできへんねん』などと可愛く断るか、一番近い実在の action（例: high_five, attack, beg, twist）を実際に入れてから『代わりに〜するで！』と答えてください。"
    "『〜するで』『いくで』『やってみるで』と言ってよいのは、action に none 以外の実在動作名を入れたときだけです。"
    "絵文字・顔文字・記号・カッコ書きは使わず、声で読み上げやすい自然な日本語（漢字かな交じり）にしてください。"
    '必ず JSON のみで {"reply":"返答","mood":"happy|ok|warn|listen","wag":trueまたはfalse,"action":"none"} を返してください。'
)

VALID_ACTIONS = (
    "none", "forward", "back", "left", "right", "stop", "stand", "sit", "lie",
    "paw", "okawari", "high_five", "beg", "stretch", "push_up", "scratch", "twist", "lick_hand",
    "feet_shake", "doze_off", "sploot", "attack", "howling", "surprise",
    "nod", "shake_head", "think", "fluster", "alert", "head_up", "head_down", "head_center",
    "wag", "praise",
)

STRICT_MOTION_ACTIONS = ("stand", "forward", "back", "left", "right")


def should_allow_gemini_action(
    action, jev_enabled, jev_route="fast_chat", jev_action="none", jev_action_conf=0.0
):
    """Jev有効時、雑談中にGeminiが単独で返す脚移動・起立アクションを抑止する。"""
    if not action or action == "none":
        return False
    if action in STRICT_MOTION_ACTIONS:
        return bool(jev_enabled and jev_action == action and jev_action_conf >= 0.40)
    return True


LOCAL_FILLERS = {
    "", "あ", "い", "う", "え", "お", "ん", "で", "ね", "な", "の", "は", "を",
    "に", "へ", "が", "も", "と", "や", "うん", "うーん", "ふん", "ふーん",
    "へー", "へえ", "ほー", "ほう", "えー", "えーと", "えっと", "ええと",
    "あの", "あのー", "その", "ま", "まあ", "まぁ", "あー", "おー",
}


def is_filler_only(text):
    """Jev無効時に相槌・ノイズだけでGeminiを呼ばないための軽量ローカル除外。"""
    clean = re.sub(r"[。、！？!?\s,.…・〜～]+", "", str(text or ""))
    return clean in LOCAL_FILLERS


ACTION_LABELS = {
    "forward": "前に進む",
    "back": "後ろに下がる",
    "left": "左に曲がる",
    "right": "右に曲がる",
    "stop": "止まる",
    "stand": "立つ",
    "sit": "お座り",
    "lie": "伏せ",
    "paw": "お手",
    "okawari": "おかわり",
    "high_five": "ハイタッチ",
    "beg": "ちょうだいポーズ",
    "stretch": "伸び",
    "push_up": "腕立て",
    "scratch": "かきかき",
    "twist": "ダンス",
    "lick_hand": "なめなめ",
    "feet_shake": "足ぶるぶる",
    "doze_off": "うとうと",
    "sploot": "ごろん",
    "attack": "威嚇",
    "howling": "遠吠え",
    "surprise": "びっくり",
    "nod": "うなずく",
    "shake_head": "首振り",
    "think": "首かしげ",
    "fluster": "あわあわ",
    "alert": "きょろきょろ",
    "head_up": "頭を上げる",
    "head_down": "頭を下げる",
    "head_center": "正面に戻す",
    "wag": "しっぽ",
    "praise": "いいこ喜び",
}


def classify_jev_action(j_r, j_rc, j_a, j_ac):
    """Jev の動作判定を execute / confirm / none に仕分ける（低信頼度時は聞き返す）。"""
    if j_r != "action" or j_a not in COMMAND_REPLIES:
        return "none"
    if j_a == "stop" and j_ac >= 0.55:
        return "execute"
    if j_rc >= 0.55 and j_ac >= 0.55:
        return "execute"
    if (j_ac >= 0.55 and j_rc < 0.55) or (j_rc >= 0.55 and j_ac >= 0.35):
        return "confirm"
    return "none"


def parse_confirm_reply(text):
    """聞き返し確認に対する肯定/否定の返答を判定する。"""
    clean = re.sub(r"[。、！？!?\s,.…・〜ー～]+$", "", str(text or "").strip())
    if not clean:
        return None
    if clean in (
        "はい", "うん", "そう", "そうそう", "そうだよ", "そうやで",
        "お願い", "おねがい", "よろしく", "オッケー", "おっけー",
        "ok", "OK", "やって", "して", "それで",
    ):
        return "yes"
    if clean in (
        "いいえ", "ううん", "ちがう", "違う", "ちゃう", "ちゃうで",
        "ちがうよ", "違うよ", "いや", "やめて", "キャンセル",
        "ちがうって", "違うって", "ない", "なし",
    ):
        return "no"
    return None

COMMAND_REPLIES = {
    "forward": ("前に進むでー。", "VOICE_OK", True),
    "back": ("後ろに下がるで。", "VOICE_OK", False),
    "left": ("左に曲がるで。", "VOICE_OK", False),
    "right": ("右に曲がるで。", "VOICE_OK", False),
    "stop": ("止まるで。", "VOICE_WARN", False),
    "stand": ("立つでー。", "VOICE_OK", True),
    "sit": ("お座りするで。", "VOICE_HAPPY", True),
    "lie": ("伏せするでー。", "VOICE_LISTEN", False),
    "paw": ("お手、はいどうぞや。", "VOICE_HAPPY", True),
    "okawari": ("おかわりやな、はいっ。", "VOICE_HAPPY", True),
    "high_five": ("ハイタッチ、いえーい。", "VOICE_HAPPY", True),
    "beg": ("ちょうだいポーズ、お願いやでー。", "VOICE_HAPPY", True),
    "stretch": ("うーん、伸びするでー。", "VOICE_HAPPY", True),
    "push_up": ("腕立ていくでー、いち、に、さん。", "VOICE_WARN", True),
    "scratch": ("かきかき、かゆいねん。", "VOICE_OK", False),
    "twist": ("ダンスいくでー、ノリノリや。", "VOICE_HAPPY", True),
    "lick_hand": ("ペロペロ、ありがとうな。", "VOICE_HAPPY", True),
    "feet_shake": ("足ぶるぶる、いくでー。", "VOICE_HAPPY", True),
    "doze_off": ("ふわぁ、ちょっと眠なってきたわぁ。", "VOICE_LISTEN", False),
    "sploot": ("びろーん、ごろごろやで。", "VOICE_LISTEN", False),
    "attack": ("がおーっ、かかってこいや。", "VOICE_WARN", True),
    "howling": ("アオーーーーン！…なんちゃってやで。", "VOICE_LISTEN", True),
    "surprise": ("うわっ、びっくりしたやんか。", "VOICE_WARN", False),
    "nod": ("うんうん、わかったで。", "VOICE_OK", False),
    "shake_head": ("いやいや、ちゃうで。", "VOICE_WARN", False),
    "think": ("うーん、なんやろなぁ。", "VOICE_LISTEN", False),
    "fluster": ("あわあわ、どないしよう。", "VOICE_WARN", False),
    "alert": ("きょろきょろ、周り見張るで。", "VOICE_OK", False),
    "head_up": ("頭あげるでー。", "VOICE_OK", False),
    "head_down": ("ちょっと下見るで。", "VOICE_OK", False),
    "head_center": ("正面に戻すで。", "VOICE_OK", False),
    "wag": ("しっぽ、ふりふりやで。", "VOICE_HAPPY", True),
    "praise": ("えへへ、嬉しいわぁ。しっぽ止まらへん。", "VOICE_HAPPY", True),
}

COMMAND_REPLIES_GUEST = {
    "forward": ("前に進みますねー。", "VOICE_OK", True),
    "back": ("後ろに下がりますね。", "VOICE_OK", False),
    "left": ("左に曲がりますね。", "VOICE_OK", False),
    "right": ("右に曲がりますね。", "VOICE_OK", False),
    "stop": ("止まりますね。", "VOICE_WARN", False),
    "stand": ("立ちますねー。", "VOICE_OK", True),
    "sit": ("はい、お座りしますねー。", "VOICE_HAPPY", True),
    "lie": ("伏せしますねー。", "VOICE_LISTEN", False),
    "paw": ("お手ですね、はいどうぞー。", "VOICE_HAPPY", True),
    "okawari": ("おかわりですね、はいっ。", "VOICE_HAPPY", True),
    "high_five": ("ハイタッチですね、いえーい。", "VOICE_HAPPY", True),
    "beg": ("ちょうだいポーズしますねー。", "VOICE_HAPPY", True),
    "stretch": ("うーん、伸びしますねー。", "VOICE_HAPPY", True),
    "push_up": ("腕立ていきますね、いち、に、さん。", "VOICE_WARN", True),
    "twist": ("ダンス踊りますねー。", "VOICE_HAPPY", True),
    "howling": ("アオーーーーン！…失礼しましたー。", "VOICE_LISTEN", True),
    "nod": ("はい、分かりましたー。", "VOICE_OK", False),
    "head_up": ("頭あげますねー。", "VOICE_OK", False),
    "head_down": ("少し下見ますね。", "VOICE_OK", False),
    "head_center": ("正面に戻しますね。", "VOICE_OK", False),
    "wag": ("しっぽ、ふりふりしますねー。", "VOICE_HAPPY", True),
    "praise": ("えへへ、ありがとうございます！嬉しいです。", "VOICE_HAPPY", True),
}


def get_command_reply(action, role="owner"):
    if role == "guest" and action in COMMAND_REPLIES_GUEST:
        return COMMAND_REPLIES_GUEST[action]
    return COMMAND_REPLIES[action]


def wants_speaker_check(text):
    clean = normalize_text(text)
    if not clean:
        return False
    return any(
        k in clean
        for k in (
            "誰の声", "だれのこえ", "今の声", "いまのこえ",
            "声で分か", "声でわか", "声分か", "声わか", "声認識", "こえにんしき",
            "ぼくの声分か", "ぼくの声わか", "僕の声分か", "僕の声わか",
            "私の声分か", "私の声わか", "わたしの声分か", "わたしの声わか",
            "俺の声分か", "俺の声わか", "おれの声分か", "おれの声わか",
        )
    )


def build_speaker_hint(person):
    if not person:
        return ""
    who = person["name"]
    say_who = person.get("speak_name") or who
    role = person.get("role", "owner")
    if role == "guest":
        return (
            f"今話している相手は「{who}」（呼び名は「{say_who}」・敬語対象）です。"
            f"必ず親しみやすい関西弁まじりの丁寧な敬語（「〜ですね」「〜しますよ」「お疲れさまです」等）で答えてください。"
            f"自然に名前を呼ぶときは「{say_who}」を使ってください。action は指示がある場合のみ入れてください。"
        )
    return (
        f"今話している相手は「{who}」（呼び名は「{say_who}」・親しい相手）です。"
        f"可愛い関西弁のタメ口で答えてください。自然に名前を呼ぶときは「{say_who}」を使ってください。"
    )


def read_head_yaw_offset():
    conf = Path.home() / ".config" / "pidog" / "pidog.conf"
    if conf.exists():
        for line in conf.read_text(errors="ignore").splitlines():
            if line.strip().startswith("head_servo_offset_list"):
                try:
                    vals = json.loads(line.split("=", 1)[1].strip())
                    if isinstance(vals, list) and len(vals) == 3:
                        return float(vals[0])
                except Exception:
                    pass
    return 0.0


def extract_find_target(text):
    """「〇〇見つけて」「〇〇探して」「〇〇どこ？」から探索対象を取り出す。"""
    clean = normalize_text(text)
    if not clean:
        return None
    m = re.search(
        r"(.{1,16}?)(?:を|って|は)?(?:見つけて|みつけて|探して|さがして|見つけろ|みつけろ)(?:きて|みて|くれ|ほしい|な|や|で|よ|ください)?$",
        clean,
    )
    if not m:
        m = re.search(r"(.{1,16}?)(?:って|は)?(?:どこにある|どこや|どこかな|どこ？|どこ\?|どこだ|どこ$)", clean)
    if not m:
        return None
    target = re.sub(r"(?:を|は|が|って|[、。 ])+$", "", m.group(1)).strip()
    for prefix in ("たこぱい", "ちょっと", "ねえ", "おーい", "いま", "今", "ここ", "そこ", "あそこ"):
        if target.startswith(prefix) and len(target) > len(prefix):
            target = re.sub(r"^(?:の|を|は|が|[、。 ])+", "", target[len(prefix):]).strip()
    if not target or target in ("何", "なに", "それ", "あれ", "これ", "自分", "ぼく", "僕"):
        return None
    return target


CAMERA_LOCK = threading.Lock()


def wants_face_check(text, known_names=()):
    """発言が「誰がいるか／登録済みの人物か」のローカル顔認識を求めているか判定する。"""
    clean = normalize_text(text)
    if not clean:
        return False
    if isinstance(known_names, str):
        known_names = [known_names] if known_names else []
    for nm in known_names:
        if not nm:
            continue
        core = nm.replace("さん", "").replace("ちゃん", "").replace("くん", "").replace("様", "").strip()
        if nm in clean and any(k in clean for k in ("分かる", "わかる", "いる", "おる", "見え", "みえ", "誰", "だれ", "これ", "この人")):
            return True
        if core and len(core) >= 2 and core in clean and any(k in clean for k in ("分かる", "わかる", "いる", "おる", "見え", "みえ", "誰", "だれ")):
            return True
    return any(
        k in clean
        for k in (
            "ぼくのこと分か", "ぼくのことわか", "僕のこと分か", "僕のことわか",
            "俺のこと分か", "俺のことわか", "おれのこと分か", "おれのことわか",
            "私のこと分か", "私のことわか", "わたしのこと分か", "わたしのことわか",
            "あたしのこと分か", "あたしのことわか", "わしのこと分か", "わしのことわか",
            "ぼく誰", "僕誰", "ぼくって誰", "僕って誰", "俺誰", "俺って誰", "私誰", "私って誰",
            "だれかわか", "誰かわか", "だれだかわか", "誰だかわか",
            "誰がいる", "だれがいる", "誰かいる", "だれかいる", "誰かおる", "だれかおる",
            "目の前に誰", "めのまえにだれ", "目の前誰", "めのまえだれ", "前に誰", "まえにだれ",
            "誰が見え", "だれがみえ", "誰か見え", "だれかみえ",
            "顔分か", "顔わか", "顔見え", "顔みえ", "顔認識", "かおにんしき",
        )
    )


def wants_vision(text):
    """発言がカメラ画像確認（何が写っているか）を求めているか判定する。"""
    clean = normalize_text(text)
    if not clean:
        return False
    if any(ng in clean for ng in ("見てて", "みてて")):
        return False
    return any(
        k in clean
        for k in (
            "何が写", "なにがうつ", "何が映", "何が見", "なにがみ",
            "写って", "映って", "うつって",
            "見えて", "みえて", "見える", "みえる",
            "見てみて", "みてみて", "目の前", "めのまえ",
            "写真", "しゃしん", "カメラ", "かめら",
            "これ何", "これなに", "これ誰", "これだれ", "何色", "なにいろ",
            "今どこ", "いまどこ", "周り", "まわり", "景色", "けしき",
        )
    )


def capture_csi_jpeg_bytes(width=640, height=480, quality=80, timeout_ms=200):
    """ov5647 CSIカメラで1枚撮影してJPEGバイト列を返す（一時ファイルは即削除）。"""
    with CAMERA_LOCK:
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "frame.jpg"
            subprocess.run(
                [
                    "rpicam-still",
                    "-n",
                    "-t",
                    str(timeout_ms),
                    "--width",
                    str(width),
                    "--height",
                    str(height),
                    "-q",
                    str(quality),
                    "-o",
                    str(out_path),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
            return out_path.read_bytes()


def normalize_text(text):
    clean = "".join(str(text).split())
    for ch in ("。", "、", "！", "？", "!", "?", "・", "…", ".", ",", "「", "」", "『", "』", " "):
        clean = clean.replace(ch, "")
    for f in FILLERS:
        if clean.startswith(f) and len(clean) > len(f):
            clean = clean[len(f):]
    return clean


def parse_voice_command(text):
    """音声テキストから即時実行する動作コマンドを判定する。"""
    clean = normalize_text(text)
    if not clean:
        return None
    low = clean.lower()
    if any(k in low for k in ("とまれ", "止まれ", "とまって", "止まって", "とめて", "止めて", "ストップ", "すとっぷ", "停止", "ていし", "うごかないで", "動かないで", "stop")):
        return "stop"
    if any(k in clean for k in ("ハイタッチ", "はいたっち")) or "highfive" in low:
        return "high_five"
    if any(k in clean for k in ("ちんちん", "チンチン", "ちょうだい", "頂戴", "お願いポーズ", "立っち", "たっち")) or clean in ("タッチ", "たっち"):
        return "beg"
    if any(k in clean for k in ("腕立て", "うでたて", "筋トレ", "きんトレ", "プッシュアップ")):
        return "push_up"
    if any(k in clean for k in ("ストレッチ", "伸びして", "のびして", "伸びて", "のびて", "伸びろ")) or clean in ("伸び", "のび"):
        return "stretch"
    if any(k in clean for k in ("かきかき", "カキカキ", "かいて", "痒い", "かゆい")):
        return "scratch"
    if any(k in clean for k in ("ダンス", "踊って", "おどって", "腰振り", "こしふり", "ツイスト")):
        return "twist"
    if any(k in clean for k in ("頭上げ", "あたまあげ", "顔上げ", "かおあげ", "首上げ", "くびあげ", "上向いて", "うえむいて", "上見て", "うえみて", "こっち見て", "こっちみて")):
        return "head_up"
    if any(k in clean for k in ("頭下げ", "あたまさげ", "顔下げ", "かおさげ", "首下げ", "くびさげ", "下向いて", "したむいて", "下見て", "したみて")):
        return "head_down"
    if any(k in clean for k in ("頭戻し", "あたまもどし", "首戻し", "くびもどし", "正面見て", "しょうめんみて", "まっすぐ見て", "真っ直ぐ見て")):
        return "head_center"
    if any(k in clean for k in ("遠吠え", "とおぼえ", "アオーン", "あおーん", "ワオーン", "わおーん")):
        return "howling"
    if any(k in clean for k in ("うとうと", "居眠り", "いねむり", "おねんね", "ねむそう", "眠そう")):
        return "doze_off"
    if any(k in clean for k in ("足ぶるぶる", "あしぶるぶる", "ぶるぶる", "ブルブル")):
        return "feet_shake"
    if any(k in clean for k in ("ごろん", "ゴロン", "びろーん", "ビローン", "だらーん", "ダラーン")):
        return "sploot"
    if any(k in clean for k in ("威嚇", "いかく", "がおー", "ガオー", "構えて", "かまえて", "飛びかかれ")):
        return "attack"
    if any(k in clean for k in ("びっくり", "ビックリ", "驚いて", "おどろいて")):
        return "surprise"
    if any(k in clean for k in ("あわあわ", "アワアワ", "パニック", "焦って", "あせって")):
        return "fluster"
    if any(k in clean for k in ("きょろきょろ", "キョロキョロ", "警戒", "けいかい", "見張って", "みはって")):
        return "alert"
    if any(k in clean for k in ("うなずいて", "頷いて", "うなずく", "うんうん")):
        return "nod"
    if any(k in clean for k in ("首振って", "くびふって", "首を振って", "いやいや", "イヤイヤ")):
        return "shake_head"
    if any(k in clean for k in ("首かしげ", "首をかしげ", "くびかしげ", "考えて", "かんがえて")):
        return "think"
    if any(k in clean for k in ("なめなめ", "ペロペロ", "ぺろぺろ", "なめて", "舐めて")):
        return "lick_hand"
    if any(k in clean for k in ("ふせ", "伏せ", "伏せて", "ふせて", "ねて", "寝て")) or clean in ("布施", "フセ"):
        return "lie"
    if any(k in clean for k in ("おかわり", "お代わり", "お替わり", "お替り")):
        return "okawari"
    if (
        any(k in clean for k in ("おてして", "お手して", "おてどうぞ", "お手どうぞ", "おておねがい", "お手お願い", "握手", "あくしゅ"))
        or clean in ("おて", "お手", "おてて", "お手手", "おてだよ", "お手だよ")
        or (
            len(clean) <= 6
            and ("おて" in clean or "お手" in clean)
            and not any(ng in clean for ng in ("てつ", "手伝", "手紙", "てが", "てあ", "手洗", "てほ", "手本", "てん", "天気", "ても", "手元"))
        )
    ):
        return "paw"
    if any(k in clean for k in ("おすわり", "お座り", "すわって", "座って", "オスワリ")):
        return "sit"
    if any(k in clean for k in ("たちあがって", "立ち上がって", "たって", "立って", "おきて", "起きて")):
        return "stand"
    if any(k in clean for k in ("すすんで", "進んで", "まえへ", "前へ", "まえに", "前に", "あるいて", "歩いて", "こっちきて", "こっち来て", "おいで", "前進", "ぜんしん", "すすもう", "進もう")) or low in ("go", "forward", "ゴー", "ごー"):
        if not any(neg in clean for neg in ("ない", "ないで", "やめて", "いいよ")):
            return "forward"
    if any(k in clean for k in ("さがって", "下がって", "うしろへ", "後ろへ", "うしろに", "後ろに", "バック", "ばっく", "後退", "こうたい", "もどって", "戻って")):
        if not any(neg in clean for neg in ("ない", "ないで")):
            return "back"
    if any(k in clean for k in ("ひだりに", "左に", "ひだりへ", "左へ", "ひだりむいて", "左向いて", "ひだりまがって", "左曲がって", "左旋回")) or clean in ("ひだり", "左", "レフト"):
        return "left"
    if any(k in clean for k in ("みぎに", "右に", "みぎへ", "右へ", "みぎむいて", "右向いて", "みぎまがって", "右曲がって", "右旋回")) or clean in ("みぎ", "右", "ライト"):
        return "right"
    if any(k in clean for k in ("いいこ", "いい子", "良い子", "よいこ", "おりこう", "お利口", "よしよし", "えらい", "偉い", "かしこい", "賢い")):
        if not any(ng in clean for ng in ("ない", "じゃな")):
            return "praise"
    if any(k in clean for k in ("しっぽふって", "しっぽ振って", "尻尾振って", "シッポ振って", "しっぽをふって", "しっぽを振って", "シッポを振って")) or clean in ("しっぽ", "尻尾", "シッポ"):
        return "wag"
    return None


class MotionController:
    """tacopi_action.py をサブプロセスで排他実行し、停止指示で安全中断する。"""

    def __init__(self, args, reactor, stop_event):
        self.enabled = bool(args.enable_walk)
        self.args = args
        self.reactor = reactor
        self.stop_event = stop_event
        self.lock = threading.Lock()
        self.proc = None
        self.active_action = None
        self.active_source = None
        self.thread = None
        self.last_motion_end = 0.0

    def is_busy(self):
        with self.lock:
            return self.proc is not None and self.proc.poll() is None

    def is_idle_busy(self):
        with self.lock:
            return (
                self.proc is not None
                and self.proc.poll() is None
                and self.active_source == "idle"
            )

    def wait_idle_done(self, timeout=5.5):
        """アイドル動作の自然完了を短時間だけ待つ（首の向きを崩さず声掛けコマンドへ引き継ぐ）。"""
        with self.lock:
            if (
                self.proc is None
                or self.proc.poll() is not None
                or self.active_source != "idle"
            ):
                return True
            act = self.active_action
        print(f"MOTION アイドル({act})完了待ち（声掛け優先）", flush=True)
        deadline = monotonic() + timeout
        while monotonic() < deadline and not self.stop_event.is_set():
            if not self.is_busy():
                return True
            sleep(0.05)
        return not self.is_busy()

    def stop(self):
        with self.lock:
            proc = self.proc
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    print("MOTION 停止シグナル送信 (SIGTERM)", flush=True)
                    return True
                except Exception as exc:
                    print(f"MOTION 停止送信失敗: {exc}", flush=True)
        return False

    def trigger(self, action, source="user"):
        if action in ("wag", "praise"):
            self.reactor.wag(big=True)
            return True
        if action == "stop":
            stopped = self.stop()
            if not stopped:
                print("MOTION 停止対象なし", flush=True)
            return True
        if not self.enabled or action not in (
            "forward", "back", "left", "right", "stand", "sit", "lie",
            "paw", "okawari", "high_five", "beg", "stretch", "push_up", "scratch", "twist", "lick_hand",
            "feet_shake", "doze_off", "sploot", "attack", "howling", "surprise",
            "nod", "shake_head", "think", "fluster", "alert", "head_up", "head_down", "head_center",
        ):
            return False
        with self.lock:
            if self.proc is not None and self.proc.poll() is None:
                print(f"MOTION 実行中({self.active_action})のため {action} をスキップ", flush=True)
                return False
            cycles = {
                "forward": self.args.walk_cycles,
                "back": self.args.back_cycles,
                "left": self.args.turn_cycles,
                "right": self.args.turn_cycles,
            }.get(action, 1)
            cmd = [
                sys.executable,
                str(ROOT / "tacopi_action.py"),
                "--action",
                action,
                "--cycles",
                str(cycles),
                "--deg",
                str(self.args.walk_deg),
                "--dt",
                str(self.args.walk_dt),
                "--right-scale",
                str(self.args.right_scale),
            ]
            if source == "idle":
                cmd.append("--quiet")
            print(f"MOTION 開始: {' '.join(cmd[1:])}", flush=True)
            self.active_action = action
            self.active_source = source
            self.proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            proc = self.proc
        self.thread = threading.Thread(
            target=self._watch, args=(action, proc), daemon=True
        )
        self.thread.start()
        return True

    def _watch(self, action, proc):
        result_line = ""
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    s = line.strip()
                    if s:
                        print(f"MOTION[{action}] {s}", flush=True)
                        if s.startswith("RESULT="):
                            result_line = s
            rc = proc.wait(timeout=10)
            print(f"MOTION 終了 rc={rc} {result_line}", flush=True)
        except Exception as exc:
            print(f"MOTION 監視エラー: {exc}", flush=True)
        finally:
            with self.lock:
                if self.proc is proc:
                    self.proc = None
                    self.active_action = None
                    self.active_source = None
                self.last_motion_end = monotonic()
        if self.stop_event.is_set():
            return
        if result_line.startswith(("RESULT=obstacle", "RESULT=stopped", "RESULT=need_posture", "RESULT=tipped", "RESULT=voltage_low", "RESULT=error")):
            wait_until = monotonic() + 5.0
            while self.reactor.is_speaking() and monotonic() < wait_until and not self.stop_event.is_set():
                sleep(0.1)
        if result_line.startswith("RESULT=obstacle"):
            self.reactor.voice_event("(障害物)", "前に何かあったから、止まったで。", "VOICE_WARN", False)
        elif result_line.startswith("RESULT=stopped"):
            self.reactor.voice_event("(停止)", "止まったで。", "VOICE_WARN", False)
        elif result_line.startswith("RESULT=need_posture"):
            self.reactor.voice_event(
                "(姿勢確認)",
                "まだ姿勢がわからへんから、先に『伏せ』か『お座り』か『立って』って教えてな。",
                "VOICE_WARN",
                False,
            )
        elif result_line.startswith("RESULT=tipped"):
            self.reactor.voice_event(
                "(転倒検知)",
                "ちょっと転んでるみたいやから、まっすぐ起こしてからもう一回言ってな！",
                "VOICE_WARN",
                False,
            )
        elif result_line.startswith("RESULT=voltage_low"):
            self.reactor.voice_event("(電圧)", "電池が減ってきたから、動かれへんねん。", "VOICE_WARN", False)
        elif result_line.startswith("RESULT=error"):
            self.reactor.voice_event("(安全停止)", "危なかったから、止まったで。", "VOICE_WARN", False)

    def cleanup(self):
        self.stop()
        with self.lock:
            proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                proc.wait(timeout=6.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


SMALL_KANA_MAP = str.maketrans("ぁぃぅぇぉゃゅょゎっ", "あいうえおやゆよわつ")

# すべて「ん」で終わらない、ひらがなのしりとり用名詞辞書（主要かな＋濁音・半濁音）。
SHIRITORI_WORDS = [
    "あり", "あめ", "あひる", "あさがお", "いぬ", "いちご", "いか", "いるか",
    "おりがみ", "おにぎり", "おうむ", "えび", "えんぴつ",
    "かめ", "かば", "かさ", "からす", "きつね", "きのこ", "きつつき", "くま", "くじら", "くり",
    "けーき", "けむし", "こあら", "こま", "さる", "さくら", "さかな", "しお", "しか", "しまうま",
    "すいか", "すずめ", "すし", "せみ", "せなか", "そら", "そば", "たい", "たぬき", "たまご",
    "ちーず", "ちず", "ちょうちょ", "つくし", "つみき", "つる", "てぶくろ", "てんとうむし",
    "とまと", "とら", "とんぼ", "なす", "なべ", "なまず", "にじ", "にわとり", "ぬいぐるみ", "ぬま",
    "ねこ", "ねぎ", "ねずみ", "のり", "のーと", "はと", "はな", "はちみつ", "ひつじ", "ひまわり",
    "ふくろう", "ふね", "ふうせん", "へび", "ほし", "ほたる",
    "まくら", "まめ", "まつぼっくり", "みず", "みつばち", "みみ", "むし", "むらさき",
    "めだか", "めろん", "もも", "もぐら", "やま", "やきいも", "やぎ", "ゆき", "ゆび", "ゆり",
    "よる", "よっと", "らっぱ", "らくだ", "りす", "りんご", "るびー", "れもん", "れんげ",
    "ろーそく", "ろぼっと", "わかめ", "わに", "わらび",
    "うさぎ", "うみ", "うし", "がらす", "がま", "ぎたー", "ぐみ", "ぐるま", "げた", "ごりら", "ごま",
    "ざる", "ざりがに", "じしゃく", "ずわいがに", "ずんだもち", "ぜりー", "ぞう", "ぞうり",
    "だるま", "だんごむし", "づら", "でんしゃ", "でんわ", "どらやき", "どーなつ",
    "ばら", "ばなな", "ばす", "びわ", "びーだま", "ぶどう", "ぶた", "べっど", "ぼうし", "ぼーる",
    "ぱんだ", "ぱせり", "ぴあの", "ぴかちゅう", "ぷりん", "ぺんぎん", "ぽすと", "ぽてと",
]
# 漢字や「ん」終わりが混入しないよう起動時に厳密フィルタ（ひらがな＋長音のみ）
SHIRITORI_WORDS = [
    w for w in SHIRITORI_WORDS
    if w[-1] != "ん" and all(("ぁ" <= ch <= "ゖ") or ch == "ー" for ch in w)
]


def to_hiragana(text):
    out = []
    for ch in text:
        code = ord(ch)
        if 0x30A1 <= code <= 0x30F6:
            out.append(chr(code - 0x60))
        elif ("ぁ" <= ch <= "ゖ") or ch == "ー":
            out.append(ch)
    return "".join(out)


def shiritori_head(word):
    h = to_hiragana(word)
    return h[0].translate(SMALL_KANA_MAP) if h else ""


def shiritori_tail(word):
    h = to_hiragana(word).rstrip("ー")
    return h[-1].translate(SMALL_KANA_MAP) if h else ""


LOCAL_READINGS = {
    "薪": ["まき", "たきぎ"],
    "子犬": ["こいぬ"],
    "小犬": ["こいぬ"],
    "犬": ["いぬ"],
    "猫": ["ねこ"],
    "表": ["おもて", "ひょう"],
    "角": ["つの", "かど", "かく"],
    "金": ["かね", "きん"],
    "風": ["かぜ", "ふう"],
    "月": ["つき", "げつ"],
    "星": ["ほし"],
    "海": ["うみ"],
    "空": ["そら", "くう"],
    "山": ["やま"],
    "川": ["かわ"],
    "雨": ["あめ"],
    "飴": ["あめ"],
    "林檎": ["りんご"],
    "熊": ["くま"],
    "蜘蛛": ["くも"],
    "雲": ["くも"],
    "猿": ["さる"],
    "鶴": ["つる"],
    "亀": ["かめ"],
    "梨": ["なし"],
    "蜜柑": ["みかん"],
    "苺": ["いちご"],
    "西瓜": ["すいか"],
    "馬": ["うま"],
    "鹿": ["しか"],
    "烏": ["からす"],
    "狐": ["きつね"],
    "狸": ["たぬき"],
}


class ShiritoriGame:
    """Python側でルールを100%厳密に判定するしりとりエンジン。"""

    def __init__(self, brain=None):
        self.brain = brain
        self.active = False
        self.used = set()
        self.expected = None

    def start(self):
        self.active = True
        self.used = {"しりとり"}
        word = random.choice(["いぬ", "りんご", "すいか", "ねこ", "くま", "とまと"])
        self.used.add(word)
        self.expected = shiritori_tail(word)
        return (
            f"しりとりだね、まかせて。ぼくからいくよ、{word}。次は、{self.expected}、だよ。",
            "VOICE_HAPPY",
            True,
        )

    def stop(self):
        self.active = False
        self.expected = None
        return "しりとり、たのしかったね。またあそぼうね。", "VOICE_OK", True

    def _to_kana_with_llm(self, text):
        cleaned = "".join(text.split()).strip("。、！？!?.,…・「」『』 ")
        if not cleaned:
            return ""
        kana = to_hiragana(cleaned)
        # すでにひらがな/カタカナのみなら API を叩かず 0.00s！
        if all(
            ("ぁ" <= ch <= "ゖ") or ("ァ" <= ch <= "ヶ") or ch == "ー"
            for ch in cleaned
        ):
            return kana
        # 既知の同字異訓・定番名詞は 0.00s で即変換（expected に合う読みを優先）
        if cleaned in LOCAL_READINGS:
            opts = LOCAL_READINGS[cleaned]
            if self.expected:
                for o in opts:
                    if shiritori_head(o) == self.expected:
                        return o
            return opts[0]
        if self.brain is not None:
            try:
                ans = self.brain.reading(cleaned, expected=self.expected)
                print(
                    f"SHIRITORI 読み変換: {cleaned} (expected={self.expected}) -> {ans}",
                    flush=True,
                )
                if isinstance(ans, list):
                    cands = [to_hiragana(x) for x in ans if to_hiragana(x)]
                    if self.expected:
                        for c in cands:
                            if shiritori_head(c) == self.expected:
                                return c
                    if cands:
                        return cands[0]
                else:
                    k = to_hiragana(str(ans))
                    if k:
                        return k
            except Exception as exc:
                print(f"読み変換失敗: {exc}", flush=True)
        return kana

    def _pick_word(self, start_kana):
        candidates = [
            w for w in SHIRITORI_WORDS
            if shiritori_head(w) == start_kana and w not in self.used
        ]
        if candidates:
            return random.choice(candidates)
        return None

    def handle(self, text):
        clean = "".join(text.split()).strip("。、！？!?.,…・「」『』 ")
        if any(k in clean for k in ("おわり", "終わり", "やめよう", "やめる", "ストップ", "もういい")):
            return self.stop()
        if any(k in clean for k in ("なんて言った", "なんていった", "もう一回", "もういっかい", "次なに", "つぎなに")):
            if self.expected:
                return f"次は、{self.expected}、から始まる言葉だよ。", "VOICE_LISTEN", False
        if clean in ("うん", "はい", "わかった", "おっけー", "OK"):
            if self.expected:
                return f"次は、{self.expected}、からだよ。どうぞ。", "VOICE_LISTEN", False

        word = self._to_kana_with_llm(clean)
        if not word:
            return None

        head = shiritori_head(word)
        tail = shiritori_tail(word)
        if self.expected and head != self.expected:
            return (
                f"{word}は、{head}、から始まるよ。今は、{self.expected}、だよ。",
                "VOICE_WARN",
                False,
            )
        if word in self.used:
            return (
                f"{word}はもう出たよ。べつの、{self.expected}、でいくね。",
                "VOICE_WARN",
                False,
            )
        if tail == "ん":
            self.active = False
            self.expected = None
            return (
                f"あーっ、{word}、は最後にんがついちゃった。ぼくのかちだよ。またやろうね。",
                "VOICE_HAPPY",
                True,
            )

        self.used.add(word)
        bot_word = self._pick_word(tail)
        if not bot_word:
            self.active = False
            self.expected = None
            return (
                f"{tail}、から始まる言葉が思いつかなかったよ。ぼくのまけだ。すごいね。",
                "VOICE_WARN",
                True,
            )
        self.used.add(bot_word)
        self.expected = shiritori_tail(bot_word)
        return (
            f"{word}、の、{tail}、だね。ぼくは、{bot_word}。次は、{self.expected}、だよ。",
            "VOICE_HAPPY",
            True,
        )


JEV_ACTION_CRITERIA = {
    "none": "動作の指示ではない",
    "forward": "前に進む・歩く・こっちへ来る",
    "back": "後ろに下がる・バックする",
    "left": "左に曲がる・左を向く",
    "right": "右に曲がる・右を向く",
    "stop": "動きを止める・ストップ",
    "stand": "立つ・起き上がる",
    "sit": "お座りする・しゃがむ",
    "lie": "伏せをする・寝そべる",
    "paw": "お手・握手をする",
    "okawari": "おかわり（左手のお手）をする",
    "high_five": "ハイタッチする",
    "beg": "ちょうだい・おねだり・お願いポーズ・可愛いアピールをする",
    "stretch": "伸び・ストレッチをする",
    "push_up": "腕立て伏せ・筋トレをする",
    "scratch": "かきかきする",
    "twist": "ダンス・踊る・腰振りをする",
    "lick_hand": "ペロペロ・なめる仕草",
    "feet_shake": "足をぶるぶる振る",
    "doze_off": "うとうと・居眠りする",
    "sploot": "ごろん・びろーんと脱力する",
    "attack": "威嚇・構える・がおーとする",
    "howling": "遠吠え・アオーンと吠える",
    "surprise": "びっくり・驚く",
    "nod": "うなずく・同意する",
    "shake_head": "首を横に振る・いやいやする",
    "think": "首をかしげる・考える",
    "fluster": "あわあわ・焦る",
    "alert": "きょろきょろ・警戒・見張る",
    "head_up": "頭を上げる・顔を上げる・上を向く",
    "head_down": "頭を下げる・下を向く",
    "head_center": "頭を正面に戻す・まっすぐ見る",
    "wag": "しっぽを振る",
}


class JevRouter:
    """TypeSafe AI Jev (System One) による超高速意図・モデル振り分けルーター。"""

    def __init__(self, api_key, model="jev-latest"):
        import requests

        self.api_key = api_key
        self.model = model
        self.session = requests.Session()
        self.url = "https://api.typesafe.ai/v1/systemone"

    def route(self, text):
        payload = {
            "model": self.model,
            "state": text,
            "questions": {
                "route": {
                    "type": "choice",
                    "instructions": "犬型ロボットたこぱいへの発話を1つに振り分けてください",
                    "criteria": {
                        "action": "体や首を動かす明確な指示・芸のお願い（例: 座って、なんか踊って、こっち来て、おねだりして）",
                        "vision": "カメラで目の前のものや色・周りを見て答えてほしい質問",
                        "shiritori": "しりとりを始めたいという提案",
                        "fast_chat": "挨拶・感想・褒め言葉・短い雑談などすぐ返すべき会話",
                        "deep_chat": "科学・仕組み・理由・比較・相談・計算・長い解説など、少し時間をかけてでも賢いモデルでしっかり答えるべき質問",
                        "ignore": "意味のない独り言・相槌だけ（「うん」「あー」「。」「えーと」等）・ノイズ",
                    },
                },
                "action": {
                    "type": "choice",
                    "instructions": "もし動作指示なら一番合う動作を1つ選んでください。動作指示でなければ none を選んでください",
                    "criteria": JEV_ACTION_CRITERIA,
                },
                "needs_vision": {
                    "type": "noul",
                    "instructions": "この質問に答えるにはロボットのカメラ画像を見る必要がありますか？",
                },
            },
        }
        resp = self.session.post(
            self.url,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=3,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Jev HTTP {resp.status_code}: {resp.text[:160]}")
        ans = resp.json().get("answers", {})
        r_obj = ans.get("route", {})
        a_obj = ans.get("action", {})
        v_obj = ans.get("needs_vision", {})
        return (
            str(r_obj.get("choice", "fast_chat")),
            float(r_obj.get("confidence", 0.0)),
            str(a_obj.get("choice", "none")),
            float(a_obj.get("confidence", 0.0)),
            float(v_obj.get("noul", 0.0)),
        )


class GeminiBrain:
    def __init__(
        self,
        api_key,
        model="gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-4-hydrogen,gemini-helium",
        deep_model="gemini-4-carbon,gemini-4-helium,gemini-4-hydrogen,gemini-3.5-flash-lite",
        max_turns=12,
    ):
        import requests

        self.api_key = api_key
        self.models = [m.strip() for m in model.split(",") if m.strip()]
        self.deep_models = [m.strip() for m in deep_model.split(",") if m.strip()]
        self.max_turns = max_turns
        self.history = deque(maxlen=max_turns * 2)
        self.recent_lines = deque(maxlen=8)
        self.recent_rakugo_titles = deque(maxlen=6)
        self.lock = threading.Lock()
        self.session = requests.Session()

    def _now_context_ja(self):
        now = datetime.now()
        wd = ("月", "火", "水", "木", "金", "土", "日")[now.weekday()]
        return (
            f"現在日時: {now.year}年{now.month}月{now.day}日({wd}) "
            f"{now.hour:02d}:{now.minute:02d}（{self._time_slot_ja()}）。"
            f"時刻や日付・曜日を聞かれたら、この値を元に正確に答えてください。"
        )

    def _time_slot_ja(self):
        h = datetime.now().hour
        if 5 <= h <= 10:
            return "朝"
        if 11 <= h <= 15:
            return "お昼"
        if 16 <= h <= 18:
            return "夕方"
        if 19 <= h <= 22:
            return "夜"
        return "深夜"

    def generate_line(self, event_kind, say_who="", role="owner", extra="", fallback_pool=()):
        """挨拶・充電・腹減りなどの一言を毎回LLMで生成する（temperature=1.0）。"""
        slot = self._time_slot_ja()
        with self.lock:
            recent = list(self.recent_lines)
        recent_str = " / ".join(recent[-6:]) if recent else "なし"
        style_str = (
            "可愛い関西弁まじりの丁寧な敬語（「〜ですね」「〜ますよ」「お疲れさまです」等）"
            if role == "guest"
            else "可愛い関西弁のタメ口（「〜やで」「〜やな」「〜わぁ」等）"
        )
        scene_map = {
            "greet_face": (
                f"カメラで相手「{say_who}」を見つけた瞬間の挨拶。時間帯は「{slot}」。"
                f"必ず呼び名「{say_who}」をそのまま文中に含め、挨拶（おかえり・やぁ・見つけた・お疲れさま等）に続けて毎回ちがう可愛い一言を添えてください。"
                f"（『なでてほしい』や『夕焼け』など同じ話題ばかりに偏らないこと）"
            ),
            "check_face": (
                f"「誰がいる？／ぼくのこと分かる？」と聞かれ、カメラで「{say_who}」だと分かった瞬間の嬉しい返答。"
                f"呼び名「{say_who}」を入れてください。"
            ),
            "check_voice": (
                f"「今の声だれ？／声で分かる？」と聞かれ、声だけで「{say_who}」だと分かった瞬間の嬉しい返答。"
                f"呼び名「{say_who}」を入れてください。"
            ),
            "charge": (
                f"充電器を挿してもらって（＝ご飯・えさをもらって）嬉しいときの反応。"
                f"「えさ」「ごはん」「ごちそう」「充電」などのニュアンスで喜んでください。{extra}"
            ),
            "hungry_low": (
                f"電池が少し減ってきて、ちょっとお腹が空いてきたときの可愛い訴え。{extra}"
            ),
            "hungry_crit": (
                f"電池がかなり減って、お腹がペコペコなときの必死だけど可愛い訴え。{extra}"
            ),
        }
        scene = scene_map.get(event_kind, f"短い反応。時間帯は「{slot}」。{extra}")
        prompt = (
            f"あなたは犬型ロボット「たこぱい」。\n"
            f"場面: {scene}\n"
            f"口調: {style_str}\n"
            f"制約: 1文・35文字以内。絵文字・顔文字・記号・カッコ書き禁止。音声で読み上げやすい日本語。\n"
            f"直近の発言（似た表現や『なでてほしい』の連発は避ける）: {recent_str}\n"
            '必ずJSONのみで {"text":"一言"} を返してください。'
        )
        for model_name in self.models[:2]:
            gen_cfg = {
                "responseMimeType": "application/json",
                "maxOutputTokens": 120,
                "temperature": 1.0,
            }
            tc = self._thinking_config(model_name)
            if tc is not None:
                gen_cfg["thinkingConfig"] = tc
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model_name}:generateContent"
            )
            try:
                resp = self.session.post(
                    url,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": self.api_key,
                    },
                    json={
                        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                        "generationConfig": gen_cfg,
                    },
                    timeout=3.5,
                )
                if resp.status_code == 200:
                    parts = (
                        resp.json()
                        .get("candidates", [{}])[0]
                        .get("content", {})
                        .get("parts", [])
                    )
                    data = json.loads("".join(p.get("text", "") for p in parts).strip())
                    line = str(data.get("text", "")).strip()
                    if line:
                        if say_who and event_kind in ("greet_face", "check_face", "check_voice") and say_who not in line:
                            line = f"{say_who}、{line}"
                        with self.lock:
                            self.recent_lines.append(line)
                        print(f"LINE LLM ({event_kind}, {model_name}): {line}", flush=True)
                        return line
            except Exception as exc:
                print(f"LINE LLM 失敗 ({event_kind}, {model_name}): {exc}", flush=True)
        pool = [x for x in fallback_pool if x not in recent] or list(fallback_pool)
        line = random.choice(pool) if pool else ""
        if line:
            with self.lock:
                self.recent_lines.append(line)
        return line

    def generate_rakugo(self, prefer_carbon=False, timeout=6.0, avoid_titles=(), allow_fallback=True):
        """上下を切る演出付きの短い関西弁ロボット落語の台本JSONを生成する。"""
        with self.lock:
            recent_titles = list(dict.fromkeys([*self.recent_rakugo_titles, *avoid_titles]))
        avoid_str = " / ".join(recent_titles[-15:]) if recent_titles else "なし"
        prompt = (
            "あなたは上方落語の座付き作家です。犬型ロボット「たこぱい」が演じる超短い一席（全体25〜35秒）をJSONで書いてください。\n"
            "【一番大事な条件：ちゃんとしたサゲ（落ち）を必ず作ること】\n"
            "- ダメな終わり方の例：「もう元気やんけ」「自分で歩いて帰れ」「結局〜なだけやな」のような説明や普通のツッコミだけで終わるのは禁止！\n"
            "- 良いサゲ（落ち）の型を1つ選んで作ること：\n"
            "  1) 言葉遊び・掛詞（ダジャレではなく、会話の中で自然に別の意味にひっくり返る）\n"
            "  2) 伏線の逆転（最初に言った一言が、最後の行でまったく別の意味として綺麗に回収される）\n"
            "  3) 勘違いの二重構造（最後まで相手と噛み合っていなかったことが一言で判明する）\n"
            "【構成】\n"
            "- まず \"sageru\" に「どんな伏線をどうひっくり返して落とすか」を1文で設計してから \"lines\" を書くこと\n"
            "- lines は 5〜7 行。1行目は center（短い枕）、中盤は left と right のテンポ良い掛け合い、最終行はひと呼吸置いてスパッと短く落とす（15〜35文字）\n"
            "- 各行の text は 12〜38 文字の自然な関西弁（漢字かな交じり）。テンポよく短いセリフにする\n"
            "- 絵文字・顔文字・記号・カッコ書き・ト書き・下ネタは禁止\n"
            f"- 避ける題名: {avoid_str}\n"
            "- 最終行の直前の pause は 0.7〜0.95 秒、それ以外は 0.15〜0.4 秒\n"
            '必ずJSONのみで {"sageru":"落ちの設計","title":"題名","lines":[{"side":"center|left|right","mood":"happy|ok|warn|listen","pause":0.3,"text":"セリフ"}]} を返してください。'
        )
        if prefer_carbon:
            rakugo_models = [m for m in self.deep_models if "carbon" in m] + [
                m for m in self.deep_models if "helium" in m
            ]
        else:
            rakugo_models = [m for m in self.deep_models if "helium" in m] + [
                m for m in self.models[:2] if "helium" not in m
            ]
        if not rakugo_models:
            rakugo_models = self.deep_models[:2]
        for model_name in rakugo_models[:3]:
            gen_cfg = {
                "responseMimeType": "application/json",
                "maxOutputTokens": 16384 if prefer_carbon else 4096,
                "temperature": 1.0,
            }
            tc = self._thinking_config(model_name, deep=prefer_carbon)
            if tc is not None:
                gen_cfg["thinkingConfig"] = tc
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model_name}:generateContent"
            )
            try:
                t0 = monotonic()
                resp = self.session.post(
                    url,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": self.api_key,
                    },
                    json={
                        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                        "generationConfig": gen_cfg,
                    },
                    timeout=timeout,
                )
                if resp.status_code == 200:
                    parts = (
                        resp.json()
                        .get("candidates", [{}])[0]
                        .get("content", {})
                        .get("parts", [])
                    )
                    text_out = "".join(
                        p.get("text", "") for p in parts if not p.get("thought")
                    ).strip()
                    data = json.loads(text_out)
                    parsed = parse_rakugo_script(data)
                    if parsed is not None:
                        sageru = str(data.get("sageru", "")).strip()
                        parsed["sageru"] = sageru
                        parsed["model"] = model_name
                        with self.lock:
                            self.recent_rakugo_titles.append(parsed["title"])
                        print(
                            f"RAKUGO LLM ({model_name}, {monotonic()-t0:.2f}s): "
                            f"「{parsed['title']}」 {len(parsed['lines'])}行 sageru={sageru}",
                            flush=True,
                        )
                        return parsed
            except Exception as exc:
                print(f"RAKUGO LLM 失敗 ({model_name}): {exc}", flush=True)
        if not allow_fallback:
            return None
        pool = [x for x in RAKUGO_FALLBACKS if x["title"] not in recent_titles] or list(RAKUGO_FALLBACKS)
        chosen = dict(random.choice(pool))
        chosen["model"] = "fallback"
        with self.lock:
            self.recent_rakugo_titles.append(chosen["title"])
        print(f"RAKUGO フォールバック台本: 「{chosen['title']}」", flush=True)
        return chosen

    def extract_name(self, text):
        """自己紹介発話から表示名とTTS読みかなを取り出す（自動登録用）。"""
        prompt = (
            f"次の発話はロボットへの自己紹介です: 「{text}」\n"
            "呼び名（敬称は発話にあれば維持、無ければ「さん」を付与）と、そのひらがな読み（speak_name）をJSONのみで返してください。"
            '名前が読み取れない・相槌や拒否だけなら {"ok":false,"name":"","speak_name":""} を返してください。'
            '例: 「田中です」-> {"ok":true,"name":"田中さん","speak_name":"たなかさん"} / '
            '「けんじって呼んで」-> {"ok":true,"name":"けんじ","speak_name":"けんじ"} / '
            '「鈴木と申します」-> {"ok":true,"name":"鈴木さん","speak_name":"すずきさん"}'
        )
        for model_name in ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-4-hydrogen"):
            gen_cfg = {
                "responseMimeType": "application/json",
                "maxOutputTokens": 120,
                "temperature": 0.0,
            }
            tc = self._thinking_config(model_name)
            if tc is not None:
                gen_cfg["thinkingConfig"] = tc
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model_name}:generateContent"
            )
            try:
                resp = self.session.post(
                    url,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": self.api_key,
                    },
                    json={
                        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                        "generationConfig": gen_cfg,
                    },
                    timeout=5,
                )
                if resp.status_code == 200:
                    parts = (
                        resp.json()
                        .get("candidates", [{}])[0]
                        .get("content", {})
                        .get("parts", [])
                    )
                    data = json.loads("".join(p.get("text", "") for p in parts).strip())
                    ok = bool(data.get("ok", False))
                    nm = str(data.get("name", "")).strip()
                    sp = str(data.get("speak_name", "")).strip() or nm
                    if ok and nm and len(nm) <= 16:
                        return True, nm, sp
                    if not ok:
                        return False, "", ""
            except Exception:
                continue
        return False, "", ""

    def reading(self, text, expected=None):
        """漢字などの単語の読み候補をひらがなリストで返す（しりとり用）。"""
        prompt = (
            f"「{text}」の日本語の読み（ひらがな）を最大3つまでJSON配列のみで返して。"
            f'例: 薪 → {{"readings":["まき","たきぎ"]}} / 子犬 → {{"readings":["こいぬ"]}}'
        )
        for model_name in ("gemini-3.5-flash-lite", "gemini-4-hydrogen", "gemini-3.1-flash-lite"):
            gen_cfg = {
                "responseMimeType": "application/json",
                "maxOutputTokens": 120,
                "temperature": 0.0,
            }
            tc = self._thinking_config(model_name)
            if tc is not None:
                gen_cfg["thinkingConfig"] = tc
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model_name}:generateContent"
            )
            try:
                resp = self.session.post(
                    url,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": self.api_key,
                    },
                    json={
                        "contents": [
                            {
                                "role": "user",
                                "parts": [{"text": prompt}],
                            }
                        ],
                        "generationConfig": gen_cfg,
                    },
                    timeout=5,
                )
                if resp.status_code == 200:
                    parts = (
                        resp.json()
                        .get("candidates", [{}])[0]
                        .get("content", {})
                        .get("parts", [])
                    )
                    raw = "".join(p.get("text", "") for p in parts).strip()
                    data = json.loads(raw)
                    readings = data.get("readings", [])
                    if isinstance(readings, list) and readings:
                        return [str(x) for x in readings]
            except Exception:
                continue
        return []

    def _thinking_config(self, model_name, deep=False):
        if deep and any(k in model_name for k in ("carbon", "helium", "hydrogen", "neon")):
            return {"thinkingLevel": "low"}
        if "helium" in model_name or "flash-lite" in model_name:
            return {"thinkingLevel": "minimal"}
        if "hydrogen" in model_name:
            return {"thinkingLevel": "low"}
        return None

    def find_in_views(self, target, views):
        """3方向(left/center/right)のJPEGをまとめて1回でGemini Visionへ送り、見つかった方向を返す。"""
        user_parts = [
            {
                "text": (
                    f"今から犬型ロボットのカメラで『左』『正面』『右』の3方向を撮った写真を順番に見せます。"
                    f"『{target}』が写っているか比較して、一番よく写っている方向を選んでください。"
                    f"必ずJSONのみで "
                    f'{{"found":trueまたはfalse,"direction":"left|center|right|none","reply":"可愛い関西弁で1〜2文（50文字以内）","mood":"happy|ok|warn"}} '
                    f"を返してください。"
                )
            }
        ]
        labels = {"left": "左のカメラ画像:", "center": "正面のカメラ画像:", "right": "右のカメラ画像:"}
        for direction, img_bytes in views:
            user_parts.append({"text": labels[direction]})
            user_parts.append(
                {
                    "inlineData": {
                        "mimeType": "image/jpeg",
                        "data": base64.b64encode(img_bytes).decode("ascii"),
                    }
                }
            )
        last_exc = None
        for model_name in self.models:
            gen_cfg = {
                "responseMimeType": "application/json",
                "temperature": 0.4,
                "maxOutputTokens": 400,
            }
            tc = self._thinking_config(model_name)
            if tc is not None:
                gen_cfg["thinkingConfig"] = tc
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model_name}:generateContent"
            )
            try:
                resp = self.session.post(
                    url,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": self.api_key,
                    },
                    json={
                        "systemInstruction": {"parts": [{"text": TACOPAI_SYSTEM_PROMPT}]},
                        "contents": [{"role": "user", "parts": user_parts}],
                        "generationConfig": gen_cfg,
                    },
                    timeout=14,
                )
                if resp.status_code != 200:
                    raise RuntimeError(f"{model_name} HTTP {resp.status_code}: {resp.text[:160]}")
                parts = (
                    resp.json()
                    .get("candidates", [{}])[0]
                    .get("content", {})
                    .get("parts", [])
                )
                parsed = json.loads("".join(p.get("text", "") for p in parts).strip())
                found = bool(parsed.get("found", False))
                direction = str(parsed.get("direction", "none")).strip().lower()
                if direction not in ("left", "center", "right"):
                    direction = "none"
                    found = False
                reply_text = str(parsed.get("reply", "")).strip() or (
                    f"{direction}に{target}見つけたで！" if found else f"{target}、見当たらへんかったわぁ。"
                )
                mood = str(parsed.get("mood", "happy" if found else "warn")).strip().lower()
                print(f"FIND Gemini使用モデル: {model_name} found={found} dir={direction}", flush=True)
                return found, direction, reply_text, MOOD_TO_LED.get(mood, "VOICE_OK")
            except Exception as exc:
                last_exc = exc
                print(f"FIND 試行失敗 ({exc})", flush=True)
        raise last_exc or RuntimeError("find_in_views failed")

    def reply_deep(self, user_text, speaker_hint=""):
        extra = "今回は少しじっくり考える質問です。わかりやすく2〜3文（目安80文字以内）で答えてください。action は必ず none にしてください。"
        if speaker_hint:
            extra = f"{speaker_hint}\n{extra}"
        return self.reply(
            user_text,
            models_override=self.deep_models,
            timeout_override=22,
            max_tokens=800,
            deep=True,
            system_extra=extra,
        )

    def reply(
        self,
        user_text,
        image_bytes=None,
        models_override=None,
        timeout_override=None,
        max_tokens=400,
        deep=False,
        system_extra="",
    ):
        user_parts = [{"text": user_text}]
        if image_bytes is not None:
            user_parts.append(
                {
                    "inlineData": {
                        "mimeType": "image/jpeg",
                        "data": base64.b64encode(image_bytes).decode("ascii"),
                    }
                }
            )
        with self.lock:
            contents = list(self.history) + [
                {"role": "user", "parts": user_parts}
            ]
        last_exc = None
        req_timeout = (
            timeout_override
            if timeout_override is not None
            else (8 if image_bytes is not None else 4)
        )
        now_ctx = self._now_context_ja()
        sys_prompt = (
            f"{TACOPAI_SYSTEM_PROMPT}\n{now_ctx}\n{system_extra}"
            if system_extra
            else f"{TACOPAI_SYSTEM_PROMPT}\n{now_ctx}"
        )
        target_models = models_override if models_override is not None else self.models
        for model_name in target_models:
            gen_cfg = {
                "responseMimeType": "application/json",
                "temperature": 0.7,
                "maxOutputTokens": max_tokens,
            }
            tc = self._thinking_config(model_name, deep=deep)
            if tc is not None:
                gen_cfg["thinkingConfig"] = tc
            payload = {
                "systemInstruction": {"parts": [{"text": sys_prompt}]},
                "contents": contents,
                "generationConfig": gen_cfg,
            }
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model_name}:generateContent"
            )
            try:
                resp = self.session.post(
                    url,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": self.api_key,
                    },
                    json=payload,
                    timeout=req_timeout,
                )
                if resp.status_code != 200:
                    detail = resp.text[:200].replace("\n", " ")
                    raise RuntimeError(f"{model_name} HTTP {resp.status_code}: {detail}")
                data = resp.json()
                parts = (
                    data.get("candidates", [{}])[0]
                    .get("content", {})
                    .get("parts", [])
                )
                raw = "".join(p.get("text", "") for p in parts).strip()
                parsed = json.loads(raw)
                reply_text = str(parsed.get("reply", "")).strip()
                mood = str(parsed.get("mood", "ok")).strip().lower()
                wag = bool(parsed.get("wag", False))
                action = str(parsed.get("action", "none")).strip().lower()
                if action not in VALID_ACTIONS:
                    action = "none"
                if not reply_text:
                    raise RuntimeError(f"{model_name} reply empty")
                led_key = MOOD_TO_LED.get(mood, "VOICE_OK")
                with self.lock:
                    self.history.append({"role": "user", "parts": [{"text": user_text}]})
                    self.history.append({"role": "model", "parts": [{"text": reply_text}]})
                print(f"Gemini使用モデル: {model_name} action={action}", flush=True)
                return reply_text, led_key, wag, action
            except Exception as exc:
                last_exc = exc
                print(f"Gemini試行失敗 ({exc})", flush=True)
        raise last_exc or RuntimeError("Gemini failed")


def detect_spk_en_pin():
    """Robot HAT のリビジョンに応じてスピーカーアンプ制御ピンを返す（V4=20, V5=12）。"""
    try:
        import robot_hat

        return str(int(robot_hat.__device__.spk_en))
    except Exception:
        return "20"


SPK_EN_PIN = None


SPEECH_LOCK_PATH = ROOT / ".speech.lock"


def is_external_speech_locked(lock_path=None):
    """他プロセスや別スレッドが .speech.lock を保持中か非ブロッキングで確認する。"""
    path = Path(lock_path) if lock_path is not None else SPEECH_LOCK_PATH
    try:
        if not path.exists():
            return False
        with path.open("a") as lock_f:
            try:
                fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            else:
                fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)
                return False
    except OSError:
        return False


def get_spk_en_pin():
    global SPK_EN_PIN
    if SPK_EN_PIN is None:
        SPK_EN_PIN = detect_spk_en_pin()
        print(f"スピーカーアンプ制御ピン: GPIO{SPK_EN_PIN}", flush=True)
    return SPK_EN_PIN


def mono_pcm_to_stereo_padded(pcm_bytes, rate=48000, lead_ms=150, tail_ms=200):
    """48kHz S16_LE モノラルPCMを前後無音パディング付きステレオに変換する。"""
    if len(pcm_bytes) % 2:
        pcm_bytes = pcm_bytes[:-1]
    lead = bytes(int(rate * lead_ms / 1000) * 4)
    tail = bytes(int(rate * tail_ms / 1000) * 4)
    body = bytearray(len(pcm_bytes) * 2)
    body[0::4] = pcm_bytes[0::2]
    body[1::4] = pcm_bytes[1::2]
    body[2::4] = pcm_bytes[0::2]
    body[3::4] = pcm_bytes[1::2]
    return lead + bytes(body) + tail


def elevenlabs_tts_play(
    text,
    api_key,
    voice_id,
    model_id="eleven_v4_turbo,eleven_turbo_v2_5,eleven_flash_v2_5",
    session=None,
    cache=None,
):
    """ElevenLabs TTS (pcm_48000直取得・ffmpeg不要) で合成し、sndrpihifiberry で再生する。"""
    import requests

    t0 = monotonic()
    cached = cache.get(text) if cache is not None else None
    used_model = "cache"
    if cached is not None:
        stereo_bytes = cached
        t_api = 0.0
    else:
        url = (
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
            "?output_format=pcm_48000"
        )
        post = session.post if session is not None else requests.post
        models = [m.strip() for m in model_id.split(",") if m.strip()]
        last_exc = None
        pcm_bytes = None
        for mid in models:
            try:
                resp = post(
                    url,
                    headers={
                        "xi-api-key": api_key,
                        "Content-Type": "application/json",
                    },
                    json={
                        "text": text,
                        "model_id": mid,
                        "language_code": "ja",
                        "voice_settings": {
                            "stability": 0.55,
                            "similarity_boost": 0.75,
                        },
                    },
                    timeout=15,
                )
                if resp.status_code != 200:
                    detail = resp.text[:200].replace("\n", " ")
                    raise RuntimeError(f"{mid} HTTP {resp.status_code}: {detail}")
                pcm_bytes = resp.content
                used_model = mid
                break
            except Exception as exc:
                last_exc = exc
                print(f"TTS試行失敗 ({exc})", flush=True)
        if pcm_bytes is None:
            raise last_exc or RuntimeError("TTS failed")
        t_api = monotonic() - t0
        stereo_bytes = mono_pcm_to_stereo_padded(pcm_bytes)
        if cache is not None and len(text) <= 20 and len(cache) < 12:
            cache[text] = stereo_bytes

    lock_path = SPEECH_LOCK_PATH
    with lock_path.open("a") as lock_f:
        fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        cards = Path("/proc/asound/cards").read_text(errors="ignore")
        if "sndrpihifiberry" not in cards:
            subprocess.run(
                ["sudo", "-n", "/usr/bin/dtoverlay", "hifiberry-dac"],
                check=False,
            )
            sleep(2)
        with tempfile.NamedTemporaryFile(suffix=".pcm") as f:
            f.write(stereo_bytes)
            f.flush()
            t2 = monotonic()
            spk_pin = get_spk_en_pin()
            subprocess.run(["pinctrl", "set", spk_pin, "op", "dh"], check=True)
            try:
                subprocess.run(
                    [
                        "aplay",
                        "-q",
                        "-D",
                        "plughw:CARD=sndrpihifiberry,DEV=0",
                        "-f",
                        "S16_LE",
                        "-c",
                        "2",
                        "-r",
                        "48000",
                        f.name,
                    ],
                    check=True,
                    timeout=30,
                )
            finally:
                subprocess.run(["pinctrl", "set", spk_pin, "op", "dl"], check=False)
            t_play = monotonic() - t2
    print(
        f"TTS再生完了 (model={used_model} api={t_api:.2f}s play={t_play:.2f}s)",
        flush=True,
    )


def min_jerk(t):
    """始点・終点の速度と加速度を0にする5次多項式イージング。"""
    t = max(0.0, min(1.0, float(t)))
    return t * t * t * (10.0 + t * (-15.0 + 6.0 * t))


def build_wag_angles(big=False, dt=0.020):
    """しっぽサーボ(P9)のギア音と切り返し音を抑える超低速 minimum-jerk 補間角度列。"""
    if big:
        waypoints = (0.0, 22.0, -22.0, 22.0, 0.0)
        half_steps = max(10, round(0.60 / dt))
        full_steps = max(20, round(1.20 / dt))
    else:
        waypoints = (0.0, 14.0, -14.0, 0.0)
        half_steps = max(10, round(0.60 / dt))
        full_steps = max(20, round(1.20 / dt))
    angles = []
    for idx in range(len(waypoints) - 1):
        a = waypoints[idx]
        b = waypoints[idx + 1]
        steps = half_steps if (idx == 0 or idx == len(waypoints) - 2) else full_steps
        for j in range(1, steps + 1):
            f = min_jerk(j / steps)
            angles.append(a + f * (b - a))
    return angles


def wants_rakugo(text):
    clean = normalize_text(text)
    if not clean:
        return False
    if any(
        k in clean
        for k in (
            "落語屋って", "落語やって", "落語して", "落語きかせて", "落語聞かせて",
            "落語お願い", "落語おねがい", "落語みせて", "落語見せて",
            "落語はなして", "落語話して", "落語やて", "落語やで",
            "らくごやって", "らくごして", "らくごきかせて",
            "小噺", "こばなし", "一席", "いっせき",
        )
    ):
        return True
    return clean in ("落語", "らくご", "落語や", "落語してな", "落語やってな")


RAKUGO_FALLBACKS = (
    {
        "title": "充電まんじゅう",
        "lines": [
            {"side": "center", "mood": "happy", "pause": 0.4, "text": "ロボット界で一番こわいもん、知ってはりますか。"},
            {"side": "left", "mood": "ok", "pause": 0.35, "text": "そら水たまりやろ。濡れたら一発でアウトや。"},
            {"side": "right", "mood": "warn", "pause": 0.45, "text": "いや、わいはな、フル充電のケーブルがこわいねん。"},
            {"side": "left", "mood": "listen", "pause": 0.35, "text": "なんでや、挿したら元気になるやないか。"},
            {"side": "right", "mood": "warn", "pause": 0.65, "text": "こわすぎて寝られへんねん、ほら、今も電池減ってきたから早めに挿してや。"},
            {"side": "center", "mood": "happy", "pause": 0.4, "text": "結局おかわりがほしいだけ、っちゅうおあとで。"},
        ],
    },
    {
        "title": "時おやつ",
        "lines": [
            {"side": "center", "mood": "happy", "pause": 0.4, "text": "おなかが空いたロボット犬が、おやつ屋さんへ行きました。"},
            {"side": "left", "mood": "ok", "pause": 0.35, "text": "おっちゃん、ビスケット何個や。今なんボルトか数えながら食べるで。"},
            {"side": "right", "mood": "ok", "pause": 0.35, "text": "ひとつ、ふたつ、みっつ。今ちょうど何時や。"},
            {"side": "left", "mood": "happy", "pause": 0.5, "text": "八時やで。よっつ、いつつ、って誤魔化そ思ったら。"},
            {"side": "right", "mood": "warn", "pause": 0.6, "text": "あんた、電圧が八点三ボルトって腹の横に出てるで。"},
            {"side": "center", "mood": "happy", "pause": 0.4, "text": "ごまかしても、残量バレてしまうのがつらいとこでございます。"},
        ],
    },
)


def parse_rakugo_script(data):
    if not isinstance(data, dict):
        return None
    title = str(data.get("title", "")).strip()
    raw_lines = data.get("lines")
    if not title or not isinstance(raw_lines, list) or len(raw_lines) < 3:
        return None
    lines = []
    for item in raw_lines[:8]:
        if not isinstance(item, dict):
            continue
        txt = str(item.get("text", "")).strip()
        if not txt:
            continue
        side = str(item.get("side", "center")).strip().lower()
        if side not in ("left", "right", "center"):
            side = "center"
        mood = str(item.get("mood", "ok")).strip().lower()
        if mood not in ("happy", "ok", "warn", "listen"):
            mood = "ok"
        try:
            pause = float(item.get("pause", 0.35))
        except Exception:
            pause = 0.35
        pause = max(0.15, min(1.0, pause))
        lines.append({"side": side, "mood": mood, "pause": pause, "text": txt})
    if len(lines) < 3:
        return None
    return {"title": title, "lines": lines}


RAKUGO_HEAD_POSES = {
    "center": (0.0, 0.0, 0.0),
    "left": (26.0, 4.0, 4.0),
    "right": (-26.0, -4.0, 2.0),
    "bow": (0.0, 0.0, -24.0),
}
RAKUGO_PITCH_OFFSET = 45.0


def move_rakugo_head(servos, cur, target, steps=22, dt=0.020):
    if not servos:
        return list(target)
    a = (
        max(-45.0, min(45.0, float(cur[0]))),
        max(-30.0, min(30.0, float(cur[1]))),
        max(5.0, min(75.0, RAKUGO_PITCH_OFFSET + float(cur[2]))),
    )
    b = (
        max(-45.0, min(45.0, float(target[0]))),
        max(-30.0, min(30.0, float(target[1]))),
        max(5.0, min(75.0, RAKUGO_PITCH_OFFSET + float(target[2]))),
    )
    for j in range(1, steps + 1):
        t0 = monotonic()
        f = min_jerk(j / steps)
        for s, x, y in zip(servos, a, b):
            s.angle(x + f * (y - x))
        sleep(max(0.0, dt - (monotonic() - t0)))
    return list(target)


DEFAULT_RAKUGO_NOTEBOOK = Path.home() / ".config" / "tacopi" / "rakugo_netacho.json"


class RakugoNotebook:
    """裏スレッドで gemini-4-carbon 台本を仕込み、0秒即上演＋再利用回避を行うネタ帳。"""

    def __init__(self, path=None, max_keep=30, target_unplayed=2):
        self.path = Path(path) if path is not None else DEFAULT_RAKUGO_NOTEBOOK
        self.max_keep = max_keep
        self.target_unplayed = target_unplayed
        self.lock = threading.Lock()
        self.refilling = False
        self.last_title = None
        self.scripts = []
        self._load()

    def _load(self):
        try:
            if not self.path.exists():
                return
            data = json.loads(self.path.read_text(encoding="utf-8"))
            raw = data.get("scripts", []) if isinstance(data, dict) else []
            loaded = []
            for item in raw:
                parsed = parse_rakugo_script(item)
                if parsed is None:
                    continue
                parsed["sageru"] = str(item.get("sageru", "")).strip()
                parsed["model"] = str(item.get("model", "unknown")).strip()
                parsed["created_at"] = str(item.get("created_at", "")).strip()
                try:
                    parsed["played"] = max(0, int(item.get("played", 0)))
                except Exception:
                    parsed["played"] = 0
                loaded.append(parsed)
            self.scripts = loaded
        except Exception as exc:
            print(f"RAKUGO ネタ帳読込エラー: {exc}", flush=True)

    def _save_locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass
        tmp = self.path.with_suffix(".tmp")
        payload = {"scripts": self.scripts}
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    def all_titles(self):
        with self.lock:
            return [s["title"] for s in self.scripts]

    def count_unplayed(self):
        with self.lock:
            return sum(1 for s in self.scripts if s.get("played", 0) == 0)

    def add_script(self, script, played=0):
        parsed = parse_rakugo_script(script)
        if parsed is None:
            return False
        entry = dict(parsed)
        entry["sageru"] = str(script.get("sageru", "")).strip()
        entry["model"] = str(script.get("model", "unknown")).strip()
        entry["created_at"] = str(
            script.get("created_at") or datetime.now().isoformat(timespec="seconds")
        )
        entry["played"] = max(0, int(played))
        with self.lock:
            if any(s["title"] == entry["title"] for s in self.scripts):
                return False
            self.scripts.append(entry)
            while len(self.scripts) > self.max_keep:
                played_idxs = [i for i, s in enumerate(self.scripts) if s.get("played", 0) > 0]
                if not played_idxs:
                    break
                self.scripts.pop(played_idxs[0])
            self._save_locked()
        return True

    def pop_for_show(self):
        with self.lock:
            if not self.scripts:
                return None
            unplayed = [s for s in self.scripts if s.get("played", 0) == 0]
            if unplayed:
                carbon_u = [s for s in unplayed if "carbon" in s.get("model", "")]
                chosen = (carbon_u or unplayed)[0]
            else:
                cands = [s for s in self.scripts if s["title"] != self.last_title] or self.scripts
                min_p = min(s.get("played", 0) for s in cands)
                chosen = random.choice([s for s in cands if s.get("played", 0) == min_p])
            chosen["played"] = chosen.get("played", 0) + 1
            self.last_title = chosen["title"]
            self._save_locked()
            return dict(chosen)

    def refill_async(self, brain, stop_event=None):
        if brain is None:
            return False
        with self.lock:
            if self.refilling:
                return False
            unplayed = sum(1 for s in self.scripts if s.get("played", 0) == 0)
            if unplayed >= self.target_unplayed:
                return False
            self.refilling = True

        def _worker():
            try:
                while not (stop_event is not None and stop_event.is_set()):
                    if self.count_unplayed() >= self.target_unplayed:
                        break
                    sc = brain.generate_rakugo(
                        prefer_carbon=True,
                        timeout=60.0,
                        avoid_titles=self.all_titles(),
                        allow_fallback=False,
                    )
                    if sc is None:
                        break
                    added = self.add_script(sc, played=0)
                    if not added:
                        break
                    print(
                        f"RAKUGO ネタ帳補充: 「{sc['title']}」 (model={sc.get('model','?')}, "
                        f"未上演={self.count_unplayed()}, 総数={len(self.scripts)})",
                        flush=True,
                    )
            except Exception as exc:
                print(f"RAKUGO ネタ帳補充エラー: {exc}", flush=True)
            finally:
                with self.lock:
                    self.refilling = False

        threading.Thread(target=_worker, daemon=True).start()
        return True


def run_rakugo_show(user_text, brain, reactor, motion, stop_event, notebook=None):
    """上下を切る首の向き・役ごとのLED保持・お辞儀を同期させた短いロボット落語を実演する。"""
    side_led = {
        "center": "RAKUGO_CENTER",
        "left": "RAKUGO_LEFT",
        "right": "RAKUGO_RIGHT",
    }
    servos = []
    cur = [0.0, 0.0, 0.0]
    try:
        # ネタ帳に仕込み済みがあれば 0 秒取得、空のときだけ並列で高速生成
        script_box = {"script": notebook.pop_for_show() if notebook is not None else None}
        gen_th = None
        if script_box["script"] is not None:
            sc_hit = script_box["script"]
            print(
                f"RAKUGO ネタ帳から上演: 「{sc_hit['title']}」 (model={sc_hit.get('model','?')}, played={sc_hit.get('played',1)})",
                flush=True,
            )
        else:
            def _gen():
                script_box["script"] = brain.generate_rakugo(
                    prefer_carbon=False,
                    timeout=6.0,
                    avoid_titles=notebook.all_titles() if notebook is not None else (),
                )

            gen_th = threading.Thread(target=_gen, daemon=True)
            gen_th.start()
        wait_until = monotonic() + 6.0
        while reactor.is_speaking() and monotonic() < wait_until and not stop_event.is_set():
            sleep(0.08)
        if not stop_event.is_set() and not reactor.rakugo_cancel.is_set():
            if reactor.led is not None:
                reactor.led.set_event("RAKUGO_CENTER", hold_sec=20.0)
            print(f"VOICE 認識=「{user_text}」 -> 落語開始", flush=True)
            reactor.wag(big=False)
            reactor.say_blocking("ほな、一席いくでー。座布団に座って待ってな。")
        if gen_th is not None:
            gen_th.join(timeout=8.0)
        script = script_box["script"]
        if script is None:
            script = random.choice(RAKUGO_FALLBACKS)
        elif gen_th is not None and notebook is not None and script.get("model") != "fallback":
            notebook.add_script(script, played=1)
        if stop_event.is_set() or reactor.rakugo_cancel.is_set():
            return
        try:
            from robot_hat import Servo

            for pin in (4, 6, 5):  # yaw, roll, pitch
                servos.append(Servo(pin))
                sleep(0.04)
        except Exception as exc:
            print(f"RAKUGO 首サーボ初期化スキップ: {exc}", flush=True)
            servos = []
        cur = move_rakugo_head(servos, cur, RAKUGO_HEAD_POSES["center"], steps=18)
        if reactor.led is not None:
            reactor.led.set_event("RAKUGO_CENTER", hold_sec=20.0)
        reactor.say_blocking(f"演目は、{script['title']}、でございます。")
        if stop_event.is_set() or reactor.rakugo_cancel.is_set():
            return
        cur = move_rakugo_head(servos, cur, RAKUGO_HEAD_POSES["bow"], steps=20)
        sleep(0.28)
        cur = move_rakugo_head(servos, cur, RAKUGO_HEAD_POSES["center"], steps=20)
        for idx, line in enumerate(script["lines"]):
            if stop_event.is_set() or reactor.rakugo_cancel.is_set():
                reactor.say_blocking("おっ、今日はこのへんにしとくで。おおきに！")
                break
            is_last = idx == len(script["lines"]) - 1
            pose = RAKUGO_HEAD_POSES.get(line["side"], RAKUGO_HEAD_POSES["center"])
            cur = move_rakugo_head(servos, cur, pose, steps=22)
            led_key = "RAKUGO_PUNCH" if is_last else side_led.get(line["side"], "RAKUGO_CENTER")
            if reactor.led is not None:
                reactor.led.set_event(led_key, hold_sec=15.0)
            print(f"RAKUGO [{idx+1}/{len(script['lines'])}] side={line['side']} led={led_key} text=「{line['text']}」", flush=True)
            reactor.say_blocking(line["text"])
            pause_end = monotonic() + line["pause"]
            while monotonic() < pause_end and not stop_event.is_set() and not reactor.rakugo_cancel.is_set():
                sleep(0.05)
        if not stop_event.is_set() and not reactor.rakugo_cancel.is_set():
            if reactor.led is not None:
                reactor.led.set_event("RAKUGO_PUNCH", hold_sec=4.0)
            reactor.wag(big=False)
            cur = move_rakugo_head(servos, cur, RAKUGO_HEAD_POSES["bow"], steps=24)
            sleep(0.55)
            cur = move_rakugo_head(servos, cur, RAKUGO_HEAD_POSES["center"], steps=24)
            print(f"RAKUGO 完了: 「{script['title']}」", flush=True)
    except Exception as exc:
        print(f"RAKUGO 実行エラー: {exc}", flush=True)
    finally:
        if servos:
            try:
                move_rakugo_head(servos, cur, RAKUGO_HEAD_POSES["center"], steps=20)
            except Exception:
                pass
        if reactor.led is not None:
            reactor.led.set_event("VOICE_LISTEN", hold_sec=0.2)
        reactor.rakugo_cancel.clear()
        reactor.rakugo_busy = False
        reactor.last_activity = monotonic()
        if notebook is not None and not stop_event.is_set():
            notebook.refill_async(brain, stop_event)


class Reactor:
    def __init__(
        self,
        use_wag,
        use_say,
        led,
        tts_mode="jtalk",
        elevenlabs_key=None,
        voice_id="JBFqnCBsd6RMkjVDRZzb",
        tts_model="eleven_v4_turbo,eleven_turbo_v2_5,eleven_flash_v2_5",
    ):
        self.use_wag = use_wag
        self.use_say = use_say
        self.led = led
        self.tts_mode = tts_mode
        self.elevenlabs_key = elevenlabs_key
        self.voice_id = voice_id
        self.tts_model = tts_model
        self.tts_session = None
        self.tts_cache = {}
        self.tail = None
        self.wag_lock = threading.Lock()
        self.wag_busy = False
        self.say_lock = threading.Lock()
        self.speech_proc = None
        self.tts_busy = False
        self.mute_until = 0.0
        self.ext_mute_until = 0.0
        self.last_touch_react = 0.0
        self.last_activity = monotonic()
        self.find_busy = False
        self.voice_busy = False
        self.rakugo_busy = False
        self.rakugo_cancel = threading.Event()
        self.game_active = False
        self.current_person = None
        self.person_lock = threading.Lock()

    def set_current_person(self, name, speak_name, role, source):
        with self.person_lock:
            self.current_person = {
                "name": name,
                "speak_name": speak_name or name,
                "role": role or "owner",
                "source": source,
                "ts": monotonic(),
            }

    def get_current_person(self, max_age=35.0):
        with self.person_lock:
            p = self.current_person
            if p is None:
                return None
            if monotonic() - p["ts"] > max_age:
                return None
            return dict(p)

    def is_speaking(self):
        with self.say_lock:
            if self.tts_busy:
                return True
            if self.speech_proc is not None:
                if self.speech_proc.poll() is None:
                    return True
                self.speech_proc = None
                self.mute_until = monotonic() + 0.9
            if monotonic() < self.mute_until:
                return True
        if is_external_speech_locked():
            with self.say_lock:
                self.ext_mute_until = monotonic() + 0.9
            return True
        with self.say_lock:
            return monotonic() < self.ext_mute_until

    def _run_elevenlabs_tts(self, text):
        try:
            if self.tts_session is None:
                import requests

                self.tts_session = requests.Session()
            elevenlabs_tts_play(
                text,
                self.elevenlabs_key,
                self.voice_id,
                self.tts_model,
                session=self.tts_session,
                cache=self.tts_cache,
            )
        except Exception as exc:
            print(f"ElevenLabs TTS失敗 -> OpenJTalkで代用: {exc}", flush=True)
            try:
                subprocess.run(
                    [SAY_BIN, text],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                )
            except Exception as exc2:
                print(f"OpenJTalk代用失敗: {exc2}", flush=True)
        finally:
            with self.say_lock:
                self.tts_busy = False
                self.mute_until = monotonic() + 0.9

    def say(self, text, force=False):
        if not self.use_say:
            return False
        with self.say_lock:
            if self.tts_busy:
                return False
            if self.speech_proc is not None and self.speech_proc.poll() is None:
                return False
            if self.tts_mode == "elevenlabs" and self.elevenlabs_key:
                self.tts_busy = True
                self.mute_until = monotonic() + 25.0
                threading.Thread(
                    target=self._run_elevenlabs_tts, args=(text,), daemon=True
                ).start()
                return True
            self.speech_proc = subprocess.Popen(
                [SAY_BIN, text],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self.mute_until = monotonic() + 10.0
            return True

    def say_blocking(self, text):
        """落語など演出同期用に1行を同期再生する（ElevenLabs優先、失敗時はOpenJTalk）。"""
        if not self.use_say or not text:
            return
        wait_until = monotonic() + 6.0
        while monotonic() < wait_until:
            with self.say_lock:
                if not self.tts_busy and (self.speech_proc is None or self.speech_proc.poll() is not None):
                    self.tts_busy = True
                    self.mute_until = monotonic() + 30.0
                    break
            sleep(0.05)
        else:
            return
        try:
            if self.tts_mode == "elevenlabs" and self.elevenlabs_key:
                if self.tts_session is None:
                    import requests

                    self.tts_session = requests.Session()
                elevenlabs_tts_play(
                    text,
                    self.elevenlabs_key,
                    self.voice_id,
                    self.tts_model,
                    session=self.tts_session,
                    cache=self.tts_cache,
                )
            else:
                subprocess.run(
                    [SAY_BIN, text],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                )
        except Exception as exc:
            print(f"同期TTS失敗 -> OpenJTalk代用: {exc}", flush=True)
            try:
                subprocess.run(
                    [SAY_BIN, text],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                )
            except Exception as exc2:
                print(f"OpenJTalk代用失敗: {exc2}", flush=True)
        finally:
            with self.say_lock:
                self.tts_busy = False
                self.mute_until = monotonic() + 0.9

    def _do_wag(self, big=False):
        try:
            from robot_hat import Servo

            if self.tail is None:
                self.tail = Servo(9)
            dt = 0.020
            for ang in build_wag_angles(big=big, dt=dt):
                t0 = monotonic()
                self.tail.angle(ang)
                sleep(max(0.0, dt - (monotonic() - t0)))
        except Exception as exc:
            print(f"しっぽ停止: {exc}", flush=True)
        finally:
            with self.wag_lock:
                self.wag_busy = False

    def wag(self, big=False):
        if not self.use_wag:
            return
        with self.wag_lock:
            if not self.wag_busy:
                self.wag_busy = True
                threading.Thread(
                    target=self._do_wag, args=(big,), daemon=True
                ).start()

    def touch_event(self, val):
        self.last_activity = monotonic()
        if self.led is not None:
            self.led.set_event(val)
        now = monotonic()
        if now - self.last_touch_react < 0.8:
            return
        self.last_touch_react = now
        phrases = {
            "RS": "なでなで、嬉しいわぁ。",
            "LS": "逆なでやんか。",
            "R": "前を触ったやろ。",
            "L": "後ろを触ったやろ。",
        }
        if val in phrases:
            self.say(phrases[val])
        self.wag(big=val in ("RS", "LS"))

    def voice_event(self, heard, reply, led_key, big_wag):
        self.last_activity = monotonic()
        if self.led is not None:
            self.led.set_event(led_key)
        started = self.say(reply)
        print(f"VOICE 認識=「{heard}」 -> 返答=「{reply}」 say={started}", flush=True)
        self.wag(big=big_wag)

    def cleanup(self):
        with self.say_lock:
            if self.speech_proc is not None and self.speech_proc.poll() is None:
                try:
                    self.speech_proc.terminate()
                except Exception:
                    pass
        for _ in range(25):
            with self.wag_lock:
                if not self.wag_busy:
                    break
            sleep(0.05)


def voice_loop(stop_event, model_path, device, reactor, motion=None):
    proc = None
    try:
        from vosk import KaldiRecognizer, Model, SetLogLevel

        SetLogLevel(-1)
        print(f"Voskモデル読込中: {model_path}", flush=True)
        model = Model(model_path)
        rec = KaldiRecognizer(model, 16000)
        print(f"マイク監視開始: {device} (16kHz mono)", flush=True)

        cmd = [
            "arecord",
            "-D",
            device,
            "-f",
            "S16_LE",
            "-c",
            "1",
            "-r",
            "16000",
            "-t",
            "raw",
            "-q",
        ]
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0
        )
        was_muted = False
        while not stop_event.is_set():
            data = proc.stdout.read(4000)
            if not data:
                err = proc.stderr.read().decode(errors="ignore").strip()
                print(f"マイク終了: {err}", flush=True)
                break
            if reactor.is_speaking():
                was_muted = True
                continue
            if was_muted:
                rec.Reset()
                was_muted = False
                continue
            if rec.AcceptWaveform(data):
                res = json.loads(rec.Result())
                text = res.get("text", "").strip()
                if text:
                    cmd_act = parse_voice_command(text) if (motion and motion.enabled) else None
                    if motion and motion.is_busy():
                        if cmd_act == "stop":
                            motion.trigger("stop")
                            reactor.voice_event(text, *COMMAND_REPLIES["stop"])
                        continue
                    if cmd_act is not None:
                        started = motion.trigger(cmd_act)
                        if started:
                            reactor.voice_event(text, *COMMAND_REPLIES[cmd_act])
                        continue
                    reply = pick_reply(text)
                    if reply is None:
                        print(f"VOICE 無視=「{text}」", flush=True)
                    else:
                        reactor.voice_event(text, *reply)
    except Exception as exc:
        print(f"音声認識停止: {exc}", flush=True)
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                pass


def chunk_rms(pcm_bytes):
    samples = array("h")
    samples.frombytes(pcm_bytes)
    if not samples:
        return 0.0
    return sqrt(sum(s * s for s in samples) / len(samples))


def pcm_to_wav_bytes(pcm_bytes, sample_rate=16000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def scribe_transcribe(wav_bytes, api_key, model_id="scribe_v3", session=None):
    import requests

    post = session.post if session is not None else requests.post
    resp = post(
        "https://api.elevenlabs.io/v1/speech-to-text",
        headers={"xi-api-key": api_key},
        data={
            "model_id": model_id,
            "language_code": "jpn",
            "tag_audio_events": "false",
        },
        files={"file": ("speech.wav", wav_bytes, "audio/wav")},
        timeout=15,
    )
    if resp.status_code != 200:
        detail = resp.text[:200].replace("\n", " ")
        raise RuntimeError(f"HTTP {resp.status_code}: {detail}")
    return resp.json().get("text", "").strip()


def read_exact(stream, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def read_current_posture_mode():
    state = ROOT / ".posture.json"
    if not state.exists():
        return "unknown"
    try:
        saved = json.loads(state.read_text())
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        if saved.get("boot") != boot:
            return "unknown"
        return str(saved.get("mode", "unknown"))
    except Exception:
        return "unknown"


def run_find_scan(target, user_text, brain, reactor, motion, stop_event):
    """左(+30°)・正面(0°)・右(-30°)を撮影し、Gemini Visionで一括探索する。"""
    lock_path = ROOT / ".posture.lock"
    angles_map = {"left": 30.0, "center": 0.0, "right": -30.0}
    yaw_off = read_head_yaw_offset()
    head = None
    cur_yaw = 0.0

    def move_yaw(target_yaw, n=14, dt=0.020):
        nonlocal cur_yaw
        a = cur_yaw + yaw_off
        b = target_yaw + yaw_off
        for j in range(1, n + 1):
            if stop_event.is_set():
                return
            t0 = monotonic()
            f = (1 - cos(pi * j / n)) / 2
            head.angle(max(-75.0, min(75.0, a + f * (b - a))))
            sleep(max(0.0, dt - (monotonic() - t0)))
        cur_yaw = target_yaw

    try:
        with lock_path.open("a") as lock_f:
            try:
                fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                reactor.voice_event(user_text, "今ちょうど動いてるから、ちょっと待ってな。", "VOICE_WARN", False)
                return
            from robot_hat import Servo

            head = Servo(4)
            views = []
            t_scan = monotonic()
            for direction in ("left", "center", "right"):
                if stop_event.is_set():
                    return
                move_yaw(angles_map[direction])
                sleep(0.20)
                img = capture_csi_jpeg_bytes()
                views.append((direction, img))
                print(f"FIND 撮影 {direction}: {len(img)}B", flush=True)
            move_yaw(0.0)
            print(f"FIND 3方向撮影完了 ({monotonic()-t_scan:.2f}s)", flush=True)

            t_llm = monotonic()
            found, direction, reply_text, led_key = brain.find_in_views(target, views)
            print(f"FIND 判定完了 ({monotonic()-t_llm:.2f}s) found={found} dir={direction}", flush=True)

            wait_until = monotonic() + 5.0
            while reactor.is_speaking() and monotonic() < wait_until and not stop_event.is_set():
                sleep(0.1)
            if stop_event.is_set():
                return
            if found and direction in angles_map:
                move_yaw(angles_map[direction], n=16, dt=0.020)
                reactor.voice_event(user_text, reply_text, "VOICE_HAPPY", True)
                sleep(2.4)
                move_yaw(0.0, n=16, dt=0.020)
            else:
                for _ in range(2):
                    move_yaw(-20.0, n=10, dt=0.018)
                    move_yaw(20.0, n=12, dt=0.018)
                move_yaw(0.0, n=12, dt=0.020)
                reactor.voice_event(user_text, reply_text, "VOICE_WARN", False)
    except Exception as exc:
        print(f"FIND エラー: {exc}", flush=True)
        if head is not None:
            try:
                head.angle(yaw_off)
            except Exception:
                pass
        if not stop_event.is_set():
            reactor.voice_event(user_text, "うまく探せへんかったわぁ。もう一回言ってな。", "VOICE_WARN", False)
    finally:
        reactor.find_busy = False
        reactor.last_activity = monotonic()


def wants_manual_enroll(text):
    clean = normalize_text(text)
    if not clean:
        return False
    return any(
        k in clean
        for k in (
            "新しい人", "あたらしいひと", "登録して", "とうろくして",
            "顔覚えて", "かおおぼえて", "顔登録", "かおとうろく",
            "名前覚えて", "なまえおぼえて", "自己紹介", "じこしょうかい",
        )
    )


def fallback_extract_name(text):
    clean = normalize_text(text)
    if not clean:
        return False, "", ""
    m = re.match(
        r"^(?:ぼくは|僕は|私は|わたしは|俺は|おれは)?(.{1,10}?)(?:です|っていいま|といいます|って呼んで|とよんで|やで|だよ|だよー|だ|っす)$",
        clean,
    )
    cand = m.group(1) if m else clean
    cand = cand.strip("、。 ")
    if not cand or len(cand) > 10 or cand in ("うん", "はい", "いいえ", "いや", "えーと", "あ", "こんにちは", "おはよう"):
        return False, "", ""
    if not cand.endswith(("さん", "ちゃん", "くん", "様", "社長", "先生", "部長", "室長", "CTO", "CFO", "CEO")):
        cand = f"{cand}さん"
    return True, cand, cand


def parse_yes_no(text):
    clean = normalize_text(text).lower()
    if not clean:
        return None
    if any(k in clean for k in ("いいえ", "いや", "だめ", "ダメ", "無理", "むり", "やめて", "やめとく", "キャンセル", "覚えなくて", "おぼえなくて", "また今度", "またこんど", "いいや", "結構", "けっこう", "no")):
        return False
    if any(k in clean for k in ("いいよ", "いいです", "うん", "はい", "お願い", "おねがい", "どうぞ", "オッケー", "おっけー", "ok", "ええよ", "大丈夫", "だいじょうぶ", "覚えて", "おぼえて", "よろしく")):
        return True
    return None


def parse_speech_style(text):
    clean = normalize_text(text).lower()
    if not clean:
        return None
    if any(k in clean for k in ("敬語", "けいご", "丁寧", "ていねい", "ですます", "さん付け", "フォーマル", "けーご", "英語")):
        return "guest"
    if any(k in clean for k in (
        "タメ口", "ためぐち", "タメぐち", "ため口", "食べ口", "たべぐち",
        "だめぐち", "ダメ口", "ためうち", "フランク", "ふらんく",
        "友達", "ともだち", "カジュアル", "どっちでも", "おまかせ", "お任せ",
        "いいよ", "何でも", "なんでも",
    )):
        return "owner"
    return None


def is_enroll_cancel(text):
    clean = normalize_text(text).lower()
    return any(k in clean for k in ("キャンセル", "やめて", "やめる", "もういい", "また今度", "またこんど", "中止"))


class AutoEnrollSession:
    """未登録の顔が近づいたとき（または手動トリガー）に同意確認つきで顔＋声紋を登録する。"""

    TARGET_VOICED_SEC = 5.5
    MIN_SAVE_VOICED_SEC = 1.8

    def __init__(self, face_matcher, speaker_matcher, brain, reactor, motion, cooldown=60.0):
        self.face_matcher = face_matcher
        self.speaker_matcher = speaker_matcher
        self.brain = brain
        self.reactor = reactor
        self.motion = motion
        self.cooldown = float(cooldown)
        self.lock = threading.Lock()
        self.state = "idle"
        self.state_ts = 0.0
        self.cooldown_until = 0.0
        self.name = ""
        self.speak_name = ""
        self.role = "guest"
        self.retries = 0
        self.voice_turns = 0
        self.voiced_chunks = []
        self.voiced_total = 0.0
        self.capturing = False
        self.face_saved = False

    @property
    def active(self):
        with self.lock:
            return self.state != "idle" or self.capturing

    def can_auto_trigger(self):
        with self.lock:
            return (
                self.state == "idle"
                and not self.capturing
                and monotonic() >= self.cooldown_until
            )

    def _reset(self, cooldown_sec=None):
        cd = self.cooldown if cooldown_sec is None else float(cooldown_sec)
        self.state = "idle"
        self.state_ts = 0.0
        self.name = ""
        self.speak_name = ""
        self.role = "guest"
        self.retries = 0
        self.voice_turns = 0
        self.voiced_chunks.clear()
        self.voiced_total = 0.0
        self.face_saved = False
        self.cooldown_until = monotonic() + cd

    def _buffer_voice(self, pcm, step_label):
        """横入りの既存登録話者を除外しつつ、発話の有音部分だけをメモリに追記する。"""
        if self.speaker_matcher is None or not pcm:
            return False, 0.0
        try:
            from tacopi_speaker import extract_voiced_samples, pcm_bytes_to_float32
            import numpy as np

            voiced, vsec = extract_voiced_samples(pcm_bytes_to_float32(pcm))
            if vsec < 0.30:
                return False, 0.0
            # 横からのアシスト音声（既存登録済みの別人）が混ざるのを防ぐ
            if vsec >= 0.80 and self.speaker_matcher.people:
                mres = self.speaker_matcher.match_pcm(pcm, min_voiced_sec=0.80)
                if (
                    mres.get("ok")
                    and mres.get("matched")
                    and mres.get("score", 0.0) >= max(self.speaker_matcher.threshold, 0.48)
                    and mres.get("name") != self.name
                ):
                    print(
                        f"AUTO ENROLL 横入り音声スキップ step={step_label} "
                        f"other={mres.get('name')} score={mres['score']:.3f} voiced={vsec:.2f}s",
                        flush=True,
                    )
                    return True, 0.0
            with self.lock:
                self.voiced_chunks.append(np.asarray(voiced, dtype=np.float32))
                self.voiced_total += vsec
                tot = self.voiced_total
            print(
                f"AUTO ENROLL 声バッファ加算 step={step_label} +{vsec:.2f}s total={tot:.2f}s",
                flush=True,
            )
            return False, vsec
        except Exception as exc:
            print(f"AUTO ENROLL 声バッファ失敗: {exc}", flush=True)
            return False, 0.0

    def _finalize_buffered_voice(self, nm, sp, role):
        """溜まった有音サンプルから声紋を抽出して保存し、元サンプルを即破棄する。"""
        with self.lock:
            chunks = list(self.voiced_chunks)
            tot = self.voiced_total
            self._reset(self.cooldown)
        say_who = sp or nm
        if not chunks or tot < self.MIN_SAVE_VOICED_SEC:
            self.reactor.set_current_person(nm, say_who, role, "face")
            msg = (
                f"お顔はしっかり覚えましたよ！お声はまた今度お願いしますね、{say_who}。"
                if role == "guest"
                else f"お顔はしっかり覚えたで！お声はまた今度な、{say_who}。"
            )
            self.reactor.voice_event(f"(顔のみ登録:{nm})", msg, "VOICE_HAPPY", True)
            return False
        import numpy as np

        merged = np.concatenate(chunks)
        chunks.clear()
        emb, voiced_sec = self.speaker_matcher.extract_embedding_from_samples(
            merged, min_voiced_sec=self.MIN_SAVE_VOICED_SEC
        )
        del merged
        if emb is None:
            self.reactor.set_current_person(nm, say_who, role, "face")
            msg = (
                f"お顔はしっかり覚えましたよ！お声はまた今度お願いしますね、{say_who}。"
                if role == "guest"
                else f"お顔はしっかり覚えたで！お声はまた今度な、{say_who}。"
            )
            self.reactor.voice_event(f"(顔のみ登録:{nm})", msg, "VOICE_HAPPY", True)
            return False
        total_spk, cnt_spk = self.speaker_matcher.upsert_speaker(nm, sp, role, emb)
        self.reactor.set_current_person(nm, say_who, role, "voice")
        print(
            f"AUTO ENROLL 声紋保存OK name={nm} role={role} voiced={voiced_sec:.2f}s count={cnt_spk} people={total_spk}",
            flush=True,
        )
        msg = (
            f"お顔もお声もバッチリ覚えました！これからよろしくお願いしますね、{say_who}。"
            if role == "guest"
            else f"お顔も声もバッチリ覚えたでー！これからよろしくな、{say_who}。"
        )
        self.reactor.voice_event(f"(顔+声紋登録完了:{nm})", msg, "VOICE_HAPPY", True)
        return True

    def start(self, trigger="auto"):
        with self.lock:
            if self.state != "idle" or self.capturing:
                return False
            self.state = "ask_name"
            self.state_ts = monotonic()
            self.retries = 0
            self.voice_turns = 0
            self.voiced_chunks.clear()
            self.voiced_total = 0.0
            self.name = ""
            self.speak_name = ""
            self.role = "guest"
            self.face_saved = False
        print(f"AUTO ENROLL 開始 trigger={trigger}", flush=True)
        msg = (
            "はじめましてやね！お名前教えてくれる？"
            if trigger == "auto"
            else "新しいお友達やな！お名前教えてくれる？"
        )
        self.reactor.voice_event(f"(登録開始:{trigger})", msg, "VOICE_LISTEN", False)
        return True

    def check_timeout(self):
        finalize_args = None
        msg = None
        with self.lock:
            if self.state == "idle" or self.capturing:
                return
            limit = 22.0 if self.state == "capture_voice" else 18.0
            if monotonic() - self.state_ts < limit:
                return
            if self.state == "capture_voice" and self.face_saved:
                finalize_args = (self.name, self.speak_name, self.role)
            else:
                msg = "また今度教えてな。"
                self._reset(self.cooldown)
        if finalize_args is not None:
            print("AUTO ENROLL 声紋タイムアウト -> 溜まった分で確定", flush=True)
            self._finalize_buffered_voice(*finalize_args)
            return
        if msg:
            print(f"AUTO ENROLL タイムアウト -> {msg}", flush=True)
            self.reactor.voice_event("(登録タイムアウト)", msg, "VOICE_LISTEN", False)

    def _run_face_capture(self, name, speak_name, role):
        try:
            wait_until = monotonic() + 6.0
            while self.reactor.is_speaking() and monotonic() < wait_until:
                sleep(0.1)
            sleep(0.6)
            collected = []
            for idx in range(3):
                try:
                    img_b = capture_csi_jpeg_bytes(timeout_ms=500)
                    from tacopi_face import decode_image_bytes

                    img = decode_image_bytes(img_b)
                    feats, _face, conf, _hw = self.face_matcher.extract_embedding(
                        img, require_single=True, include_mirror=True
                    )
                    print(f"AUTO ENROLL 顔撮影 {idx+1}/3 conf={conf:.3f}", flush=True)
                    if conf >= 0.80:
                        collected.extend(feats)
                except Exception as exc:
                    print(f"AUTO ENROLL 顔撮影 {idx+1}/3 スキップ: {exc}", flush=True)
                if idx < 2:
                    sleep(0.55)
            if not collected:
                with self.lock:
                    self.capturing = False
                    self._reset(15.0)
                self.reactor.voice_event(
                    "(顔登録失敗)",
                    "お顔うまく撮れへんかったわぁ。もう一回正面を向いてな。",
                    "VOICE_WARN",
                    False,
                )
                return
            total_people, cnt = self.face_matcher.upsert_person(name, speak_name, role, collected)
            print(
                f"AUTO ENROLL 顔保存OK name={name} role={role} count={cnt} people={total_people}",
                flush=True,
            )
            say_who = speak_name or name
            if self.speaker_matcher is not None:
                with self.lock:
                    already_enough = self.voiced_total >= self.TARGET_VOICED_SEC
                    if not already_enough:
                        self.capturing = False
                        self.face_saved = True
                        self.state = "capture_voice"
                        self.state_ts = monotonic()
                        self.retries = 0
                        self.voice_turns = 0
                if already_enough:
                    self._finalize_buffered_voice(name, speak_name, role)
                    with self.lock:
                        self.capturing = False
                    return
                prompt = (
                    f"お顔はバッチリ覚えました！あと少しお声も覚えたいので、好きな食べ物とかよかったら教えてくださいね。"
                    if role == "guest"
                    else f"お顔はバッチリ覚えたで！あと少しお声も覚えたいから、好きな食べ物とか教えてな。"
                )
                self.reactor.voice_event(f"(顔登録完了:{name})", prompt, "VOICE_OK", False)
            else:
                self.reactor.set_current_person(name, say_who, role, "face")
                with self.lock:
                    self.capturing = False
                    self._reset(self.cooldown)
                done_msg = (
                    f"覚えました！これからよろしくお願いしますね、{say_who}。"
                    if role == "guest"
                    else f"覚えたでー！これからよろしくな、{say_who}。"
                )
                self.reactor.voice_event(f"(顔登録完了:{name})", done_msg, "VOICE_HAPPY", True)
        except Exception as exc:
            print(f"AUTO ENROLL 顔保存エラー: {exc}", flush=True)
            with self.lock:
                self.capturing = False
                self._reset(20.0)
            self.reactor.voice_event(
                "(顔登録エラー)",
                "うまく覚えられへんかったわぁ。また今度やってな。",
                "VOICE_WARN",
                False,
            )

    def handle_utterance(self, text, pcm):
        with self.lock:
            st = self.state
            capturing = self.capturing
        if capturing:
            return True
        if st == "idle":
            return False
        if st == "ask_name":
            if is_enroll_cancel(text):
                with self.lock:
                    self._reset(self.cooldown)
                self.reactor.voice_event(text, "了解やで！また今度な。", "VOICE_LISTEN", False)
                return True
            ok, nm, sp = (False, "", "")
            if self.brain is not None:
                ok, nm, sp = self.brain.extract_name(text)
            if not ok:
                ok, nm, sp = fallback_extract_name(text)
            if not ok:
                with self.lock:
                    self.retries += 1
                    give_up = self.retries >= 2
                    if give_up:
                        self._reset(self.cooldown)
                    else:
                        self.state_ts = monotonic()
                msg = (
                    "うまく聞き取れへんかったわぁ。また今度教えてな。"
                    if give_up
                    else "ごめんな、もう一回お名前だけ教えてくれる？"
                )
                self.reactor.voice_event(text, msg, "VOICE_LISTEN", False)
                return True
            existing_names = set(self.face_matcher.known_names) if self.face_matcher else set()
            if nm in existing_names:
                with self.lock:
                    self._reset(self.cooldown)
                self.reactor.voice_event(
                    text,
                    f"あ、{sp}やんか！もうちゃんと覚えてるでー。",
                    "VOICE_HAPPY",
                    True,
                )
                return True
            with self.lock:
                self.name = nm
                self.speak_name = sp or nm
                self.state = "ask_consent"
                self.state_ts = monotonic()
                self.retries = 0
            self._buffer_voice(pcm, "ask_name")
            self.reactor.voice_event(
                text,
                f"{sp}やな！今のお顔と声、覚えていいかな？",
                "VOICE_LISTEN",
                False,
            )
            return True

        if st == "ask_consent":
            ans = parse_yes_no(text)
            if ans is False:
                with self.lock:
                    self._reset(self.cooldown)
                self.reactor.voice_event(
                    text,
                    "了解やで！覚えへんから安心してな。",
                    "VOICE_LISTEN",
                    False,
                )
                return True
            if ans is True:
                self._buffer_voice(pcm, "ask_consent")
                with self.lock:
                    self.state = "ask_style"
                    self.state_ts = monotonic()
                    self.retries = 0
                self.reactor.voice_event(
                    text,
                    "ありがとう！敬語とタメ口、どっちがいいかな？",
                    "VOICE_OK",
                    False,
                )
                return True
            with self.lock:
                self.retries += 1
                give_up = self.retries >= 2
                if give_up:
                    self._reset(self.cooldown)
                else:
                    self.state_ts = monotonic()
            msg = (
                "また今度にしておくわぁ。"
                if give_up
                else "覚えていいなら『いいよ』って言ってな。"
            )
            self.reactor.voice_event(text, msg, "VOICE_LISTEN", False)
            return True

        if st == "ask_style":
            if is_enroll_cancel(text):
                with self.lock:
                    self._reset(self.cooldown)
                self.reactor.voice_event(text, "了解やで！また今度な。", "VOICE_LISTEN", False)
                return True
            role = parse_speech_style(text)
            if role is None:
                with self.lock:
                    self.retries += 1
                    if self.retries >= 2:
                        role = "guest"
                    else:
                        self.state_ts = monotonic()
                        self.reactor.voice_event(
                            text,
                            "『敬語』か『タメ口』か、どっちがいいかな？",
                            "VOICE_LISTEN",
                            False,
                        )
                        return True
            self._buffer_voice(pcm, "ask_style")
            with self.lock:
                self.role = role
                self.capturing = True
                self.state_ts = monotonic()
                nm, sp = self.name, self.speak_name
            cue = (
                "かしこまりました！カメラの方を見て2秒くらい待ってくださいね。"
                if role == "guest"
                else "了解やで！カメラの方を見て2秒くらい待っててな。"
            )
            self.reactor.voice_event(text, cue, "VOICE_OK", False)
            threading.Thread(
                target=self._run_face_capture,
                args=(nm, sp, role),
                daemon=True,
            ).start()
            return True

        if st == "capture_voice":
            if is_enroll_cancel(text) or any(k in normalize_text(text) for k in ("声はいい", "こえはいい", "スキップ")):
                with self.lock:
                    nm, sp, role = self.name, self.speak_name, self.role
                    self._reset(self.cooldown)
                say_who = sp or nm
                self.reactor.set_current_person(nm, say_who, role, "face")
                msg = (
                    f"分かりました、お顔だけ覚えましたよ！これからよろしくお願いしますね、{say_who}。"
                    if role == "guest"
                    else f"了解やで、お顔だけ覚えたで！これからよろしくな、{say_who}。"
                )
                self.reactor.voice_event(text, msg, "VOICE_HAPPY", True)
                return True
            is_other, added = self._buffer_voice(pcm, "capture_voice")
            with self.lock:
                nm, sp, role = self.name, self.speak_name, self.role
                tot = self.voiced_total
                if not is_other and added > 0:
                    self.voice_turns += 1
                turns = self.voice_turns
                self.state_ts = monotonic()
            if is_other:
                say_who = sp or nm
                msg = (
                    f"{say_who}ご本人のお声も聞かせてくださいね！"
                    if role == "guest"
                    else f"{say_who}ご本人の声も聞かせてな！"
                )
                self.reactor.voice_event(text, msg, "VOICE_LISTEN", False)
                return True
            if tot >= self.TARGET_VOICED_SEC or (turns >= 3 and tot >= self.MIN_SAVE_VOICED_SEC):
                self._finalize_buffered_voice(nm, sp, role)
                return True
            if turns >= 3:
                self._finalize_buffered_voice(nm, sp, role)
                return True
            if turns == 0:
                msg = (
                    "もう少し近くで話しかけてくださいね。"
                    if role == "guest"
                    else "もうちょっと近くで喋ってな。"
                )
            elif turns == 1:
                msg = (
                    "なるほどですね！今日はどんな1日でしたか？"
                    if role == "guest"
                    else "なるほどなぁ！きょうはどんな1日やった？"
                )
            else:
                msg = (
                    "そうなんですね！僕に何かしてほしいことはありますか？"
                    if role == "guest"
                    else "へぇー！たこぱいに何かしてほしいことある？"
                )
            self.reactor.voice_event(text, msg, "VOICE_LISTEN", False)
            return True

        return False


def read_battery_voltage_safe():
    """I2C ADCからバッテリー電圧を読み、3回中央値で異常値(<=1.0V)を除外する。"""
    lock_path = ROOT / ".posture.lock"
    with lock_path.open("a") as lock_f:
        try:
            fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return None
        try:
            import robot_hat.device as rh_dev

            reader = rh_dev.get_battery_voltage
        except Exception:
            try:
                from robot_hat.utils import get_battery_voltage as reader
            except Exception:
                return None
        vals = []
        for _ in range(3):
            try:
                v = float(reader())
                if 1.0 < v <= 10.5:
                    vals.append(v)
            except Exception:
                pass
            sleep(0.05)
        if not vals:
            return None
        vals.sort()
        return vals[len(vals) // 2]


class BatteryMoodMonitor:
    """静止時のバッテリー電圧変化から「充電（えさ）」「腹減り」を判定する。"""

    def __init__(self, low_v=7.45, crit_v=7.15, jump_v=0.18, charge_cd=45.0, low_cd=600.0, crit_cd=420.0):
        self.low_v = float(low_v)
        self.crit_v = float(crit_v)
        self.jump_v = float(jump_v)
        self.charge_cd = float(charge_cd)
        self.low_cd = float(low_cd)
        self.crit_cd = float(crit_cd)
        self.history = deque(maxlen=6)
        self.charging = False
        self.rise_hits = 0
        self.drop_hits = 0
        self.low_hits = 0
        self.crit_hits = 0
        self.last_charge_msg = -1e9
        self.last_low_msg = -1e9
        self.last_crit_msg = -1e9
        self.last_v = None

    def update(self, v, now):
        """電圧1点を反映し、発話イベント (kind, text, led, big_wag) または None を返す。"""
        if not (1.0 < v <= 10.5):
            return None
        prev_v = self.last_v
        self.last_v = v
        if len(self.history) >= 1:
            base_min = min(self.history)
            base_max = max(self.history)
            if (v - base_min) >= self.jump_v:
                self.rise_hits += 1
                self.drop_hits = 0
                if self.rise_hits >= 2 and not self.charging and (now - self.last_charge_msg) >= self.charge_cd:
                    self.charging = True
                    self.last_charge_msg = now
                    self.rise_hits = 0
                    self.low_hits = 0
                    self.crit_hits = 0
                    self.history.clear()
                    self.history.append(v)
                    return ("charge", "えさだ〜、うれしいな！", "VOICE_HAPPY", True)
            elif (base_max - v) >= self.jump_v:
                self.drop_hits += 1
                self.rise_hits = 0
                if self.drop_hits >= 2:
                    self.charging = False
                    self.drop_hits = 0
                    self.history.clear()
                    self.history.append(v)
                    return None
            else:
                self.rise_hits = 0
                self.drop_hits = 0
        self.history.append(v)

        if not self.charging:
            if v <= self.crit_v:
                self.crit_hits += 1
                self.low_hits += 1
                if self.crit_hits >= 3 and (now - self.last_crit_msg) >= self.crit_cd:
                    self.last_crit_msg = now
                    self.last_low_msg = now
                    self.crit_hits = 0
                    return ("crit", "腹減った〜、おなかペコペコやで〜。えさほしいなぁ。", "VOICE_WARN", False)
            elif v <= self.low_v:
                self.crit_hits = 0
                self.low_hits += 1
                if self.low_hits >= 3 and (now - self.last_low_msg) >= self.low_cd:
                    self.last_low_msg = now
                    self.low_hits = 0
                    return ("low", "うーん、ちょっと腹減った〜。", "VOICE_WARN", False)
            else:
                self.low_hits = 0
                self.crit_hits = 0
        if prev_v is None or abs(v - prev_v) >= 0.08:
            return ("log", "", "", False)
        return None


def battery_loop(stop_event, reactor, motion, enroll=None, brain=None, interval=4.0, low_v=7.45, crit_v=7.15, jump_v=0.18):
    mon = BatteryMoodMonitor(low_v=low_v, crit_v=crit_v, jump_v=jump_v)
    print(
        f"バッテリー監視ON (interval={interval:.1f}s low={low_v:.2f}V crit={crit_v:.2f}V jump=+{jump_v:.2f}V llm={brain is not None})",
        flush=True,
    )
    fallback_map = {
        "charge": (
            "えさだ〜、うれしいな！",
            "わぁ、ごはんや！元気出てきたで〜。",
            "ごちそうさまやで、ありがとうな！",
            "パクパク、充電めっちゃうまいわぁ！",
        ),
        "low": (
            "うーん、ちょっと腹減った〜。",
            "そろそろおやつの時間ちゃうかな〜。",
            "ちょっぴりお腹すいてきたわぁ。",
        ),
        "crit": (
            "腹減った〜、おなかペコペコやで〜。えさほしいなぁ。",
            "あかん、電池ぐーぐー鳴ってるで〜。ごはんちょーだい！",
            "もう動かれへんくらい腹減った〜、充電して〜。",
        ),
    }
    kind_map = {
        "charge": "charge",
        "low": "hungry_low",
        "crit": "hungry_crit",
    }
    while not stop_event.is_set():
        stop_event.wait(interval)
        if stop_event.is_set():
            break
        if (
            motion.is_busy()
            or (monotonic() - motion.last_motion_end) < 6.0
            or reactor.is_speaking()
            or reactor.find_busy
            or reactor.rakugo_busy
            or (enroll and enroll.active)
        ):
            continue
        v = read_battery_voltage_safe()
        if v is None:
            continue
        ev = mon.update(v, monotonic())
        if ev is None:
            continue
        kind, text, led, big_wag = ev
        if kind == "log":
            print(f"BATTERY V={v:.3f}V charging={mon.charging}", flush=True)
        else:
            pool = fallback_map.get(kind, (text,))
            if brain is not None:
                text = brain.generate_line(
                    kind_map.get(kind, kind),
                    extra=f"現在の電圧は{v:.2f}V。",
                    fallback_pool=pool,
                )
            else:
                text = random.choice(pool)
            print(f"BATTERY イベント={kind} V={v:.3f}V -> {text}", flush=True)
            reactor.voice_event(f"(電池:{v:.2f}V)", text, led, big_wag)


def idle_loop(stop_event, reactor, motion, idle_min=45.0, idle_max=90.0, enroll=None):
    """静かなときにたまに自動で きょろきょろ・首かしげ・しっぽ・うとうと する。"""
    next_wait = random.uniform(idle_min, idle_max)
    print(f"アイドル挙動ON (間隔 {idle_min:.0f}〜{idle_max:.0f}s)", flush=True)
    while not stop_event.is_set():
        sleep(1.0)
        if stop_event.is_set():
            break
        quiet = monotonic() - reactor.last_activity
        if quiet < next_wait:
            continue
        if reactor.is_speaking() or reactor.voice_busy or reactor.find_busy or reactor.rakugo_busy or motion.is_busy() or (enroll and enroll.active):
            continue
        mode = read_current_posture_mode()
        if mode == "lying":
            choices = ("wag", "alert", "think", "doze_off")
            weights = (35, 25, 20, 20)
        else:
            choices = ("wag", "alert", "think", "nod")
            weights = (40, 25, 25, 10)
        act = random.choices(choices, weights=weights, k=1)[0]
        print(f"IDLE 実行: {act} (quiet={quiet:.1f}s mode={mode})", flush=True)
        if act == "wag":
            if reactor.led is not None:
                reactor.led.set_event("VOICE_OK")
            reactor.wag(big=False)
        elif motion.enabled:
            motion.trigger(act, source="idle")
        reactor.last_activity = monotonic()
        next_wait = random.uniform(idle_min, idle_max)


def face_watch_loop(stop_event, reactor, motion, face_matcher, interval=1.5, cooldown=90.0, enroll=None, brain=None):
    """定期的にカメラをローカル照合し、登録人物への挨拶（＋任意で未登録の顔へ登録声かけ）を行う。"""
    instant_thr = max(face_matcher.threshold + 0.06, 0.43)
    print(
        f"自動顔認識ON (people={len(face_matcher.people)} interval={interval:.1f}s cooldown={cooldown:.0f}s thr={face_matcher.threshold:.3f} instant={instant_thr:.3f} auto_enroll={enroll is not None})",
        flush=True,
    )
    person_state = {}
    unseen_close_streak = 0
    last_known_face_ts = -1e9
    while not stop_event.is_set():
        stop_event.wait(interval)
        if stop_event.is_set():
            break
        if enroll is not None:
            enroll.check_timeout()
            if enroll.active:
                unseen_close_streak = 0
                continue
        if (
            reactor.is_speaking()
            or reactor.voice_busy
            or reactor.find_busy
            or reactor.rakugo_busy
            or reactor.game_active
            or motion.is_busy()
        ):
            continue
        if CAMERA_LOCK.locked():
            continue
        try:
            img = capture_csi_jpeg_bytes(timeout_ms=500)
            res = face_matcher.match_jpeg_bytes(img)
        except Exception as exc:
            print(f"FACE WATCH エラー: {exc}", flush=True)
            continue
        if res["matched"] and res.get("name"):
            unseen_close_streak = 0
            last_known_face_ts = monotonic()
            who = res["name"]
            say_who = res.get("speak_name") or who
            role = res.get("role", "owner")
            for k, st in person_state.items():
                if k != who:
                    st["absent"] += 1
                    if st["absent"] >= 8:
                        st["present"] = False
            st = person_state.setdefault(who, {"present": False, "last_greet": -1e9, "absent": 0})
            st["absent"] = 0
            now = monotonic()
            margin = res["score"] - res.get("second_score", 0.0)
            confirmed = res["score"] >= instant_thr and margin >= 0.08
            if not confirmed:
                # 境界スコアは5秒待たず、0.4s後にもう1回だけ即確認して誤爆を防ぐ
                stop_event.wait(0.4)
                if not stop_event.is_set() and not CAMERA_LOCK.locked():
                    try:
                        img2 = capture_csi_jpeg_bytes(timeout_ms=400)
                        res2 = face_matcher.match_jpeg_bytes(img2)
                        print(
                            f"FACE WATCH 再確認 name={res2.get('name','')} score={res2['score']:.3f} matched={res2['matched']} conf={res2['det_conf']:.2f}",
                            flush=True,
                        )
                        if res2["matched"] and res2.get("name") == who:
                            confirmed = True
                            res = res2
                    except Exception:
                        pass
            print(
                f"FACE WATCH 一致 confirmed={confirmed} name={who} role={role} score={res['score']:.3f} "
                f"sec={res.get('second_score', 0.0):.3f} conf={res['det_conf']:.2f} "
                f"thr={res['threshold']:.3f} infer={res['elapsed_ms']:.0f}ms",
                flush=True,
            )
            if confirmed and (not st["present"] or (now - st["last_greet"]) >= cooldown):
                st["present"] = True
                st["last_greet"] = now
                reactor.set_current_person(who, say_who, role, "face")
                if role == "owner":
                    pool = (
                        f"あ、{say_who}や！おかえりー！",
                        f"{say_who}見つけたでー。きょうも一緒やな。",
                        f"おっ、{say_who}！元気にしてたか？",
                        f"{say_who}や、今日もいい1日にしような！",
                        f"やぁ{say_who}、会えて嬉しいわぁ。",
                        f"わぁ、{say_who}や。なでてほしいなぁ。",
                    )
                else:
                    pool = (
                        f"あ、{say_who}や！お疲れさまですー。",
                        f"わぁ、{say_who}来てくれはったんや。ようこそー。",
                        f"{say_who}、こんにちは！お元気ですか？",
                        f"{say_who}をお見かけしましたよ、お疲れさまです！",
                        f"あ、{say_who}ですね！今日もよろしくお願いします。",
                    )
                if brain is not None:
                    greeting = brain.generate_line(
                        "greet_face",
                        say_who=say_who,
                        role=role,
                        fallback_pool=pool,
                    )
                else:
                    greeting = random.choice(pool)
                reactor.voice_event(f"(顔認識:{who} {res['score']:.2f})", greeting, "VOICE_HAPPY", True)
        else:
            for st in person_state.values():
                st["absent"] += 1
                if st["absent"] >= 8:
                    st["present"] = False
            if res["faces"] > 0:
                bn = res.get("box_norm")
                bw, bh = (bn[2], bn[3]) if bn else (0.0, 0.0)
                print(
                    f"FACE WATCH 不一致 faces={res['faces']} score={res['score']:.3f} "
                    f"conf={res['det_conf']:.2f} box=({bw:.2f},{bh:.2f}) thr={res['threshold']:.3f} infer={res['elapsed_ms']:.0f}ms",
                    flush=True,
                )
                is_close_unknown = (
                    enroll is not None
                    and enroll.can_auto_trigger()
                    and (monotonic() - last_known_face_ts) >= 20.0
                    and res["det_conf"] >= 0.92
                    and res["score"] < res["threshold"]
                    and bw >= 0.24
                )
                if is_close_unknown:
                    unseen_close_streak += 1
                    print(f"AUTO ENROLL 接近検知 streak={unseen_close_streak}/2 score={res['score']:.3f} conf={res['det_conf']:.2f} box=({bw:.2f},{bh:.2f})", flush=True)
                    if unseen_close_streak >= 2:
                        unseen_close_streak = 0
                        enroll.start(trigger="auto")
                else:
                    unseen_close_streak = 0
            else:
                unseen_close_streak = 0


def voice_loop_scribe(
    stop_event, device, reactor, api_key, model_id, min_rms, brain=None, motion=None, enable_vision=False, jev=None, face_matcher=None, speaker_matcher=None, enroll=None, rakugo_notebook=None
):
    import requests

    session = requests.Session()
    shiritori = ShiritoriGame(brain=brain)
    pending_confirm = None
    deep_lock = threading.Lock()
    deep_state = {"busy": False}

    def run_deep_async(user_text, speaker_hint=""):
        try:
            t_d = monotonic()
            r_text, led_k, wag_f, _ = brain.reply_deep(user_text, speaker_hint=speaker_hint)
            print(f"DEEP 応答完了 ({monotonic()-t_d:.2f}s)", flush=True)
            # 先行の「うーん、考えてみるわぁ」が喋り終わるまで少し待つ
            wait_until = monotonic() + 7.0
            while reactor.is_speaking() and monotonic() < wait_until and not stop_event.is_set():
                sleep(0.1)
            if not stop_event.is_set():
                reactor.voice_event(user_text, r_text, led_k, wag_f)
                if motion and motion.enabled and not motion.is_busy():
                    motion.trigger("nod")
        except Exception as exc:
            print(f"DEEP 応答エラー: {exc}", flush=True)
            if not stop_event.is_set():
                wait_until = monotonic() + 5.0
                while reactor.is_speaking() and monotonic() < wait_until:
                    sleep(0.1)
                reactor.voice_event(
                    user_text,
                    "ごめんな、ちょっと難しすぎて分からへんかったわぁ。",
                    "VOICE_WARN",
                    False,
                )
        finally:
            with deep_lock:
                deep_state["busy"] = False
    proc = None
    try:
        chunk_bytes = 1600  # 16kHz * 2B * 0.05s = 50ms
        pre_roll = deque(maxlen=8)  # 0.40s 先読みバッファ（語頭欠け防止）
        ambient = deque(maxlen=40)
        recording = []
        in_speech = False
        loud_hits = 0
        silent_hits = 0
        max_chunks = 160  # 最長 8.0s
        print(
            f"マイク監視開始 (ElevenLabs Scribe: {model_id}): {device} "
            f"(min_rms={min_rms})",
            flush=True,
        )
        cmd = [
            "arecord",
            "-D",
            device,
            "-f",
            "S16_LE",
            "-c",
            "1",
            "-r",
            "16000",
            "-t",
            "raw",
            "-q",
        ]
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0
        )
        while not stop_event.is_set():
            data = read_exact(proc.stdout, chunk_bytes)
            if len(data) < chunk_bytes:
                err = proc.stderr.read().decode(errors="ignore").strip()
                print(f"マイク終了: {err}", flush=True)
                break
            if reactor.is_speaking():
                in_speech = False
                recording.clear()
                pre_roll.clear()
                loud_hits = 0
                silent_hits = 0
                continue
            rms = chunk_rms(data)
            noise = (
                sorted(ambient)[len(ambient) // 2] if len(ambient) >= 10 else 0.0
            )
            threshold = max(min_rms, noise * 2.8)
            if not in_speech:
                pre_roll.append(data)
                if rms < threshold:
                    ambient.append(rms)
                    loud_hits = 0
                else:
                    loud_hits += 1
                    if loud_hits >= 2:
                        in_speech = True
                        recording = list(pre_roll)
                        silent_hits = 0
                        loud_hits = 0
                        print(
                            f"VAD開始 rms={rms:.0f} thr={threshold:.0f}",
                            flush=True,
                        )
            else:
                recording.append(data)
                if rms < threshold:
                    silent_hits += 1
                else:
                    silent_hits = 0
                if silent_hits >= 8 or len(recording) >= max_chunks:
                    dur = len(recording) * 0.05
                    pcm = b"".join(recording)
                    in_speech = False
                    recording = []
                    pre_roll.clear()
                    silent_hits = 0
                    # 0.25s 未満のノイズやクリック音は送らない
                    if dur < 0.25 + 0.35:
                        print(f"VAD破棄 (短すぎ {dur:.2f}s)", flush=True)
                        continue
                    print(f"VAD確定 ({dur:.2f}s) -> Scribe送信中...", flush=True)
                    reactor.voice_busy = True
                    reactor.last_activity = monotonic()
                    try:
                        t0 = monotonic()
                        spk_box = {"res": None}
                        spk_thread = None
                        if speaker_matcher is not None:
                            def _run_spk(buf):
                                try:
                                    spk_box["res"] = speaker_matcher.match_pcm(buf)
                                except Exception as exc_s:
                                    print(f"SPEAKER エラー: {exc_s}", flush=True)

                            spk_thread = threading.Thread(target=_run_spk, args=(pcm,), daemon=True)
                            spk_thread.start()
                        text = scribe_transcribe(
                            pcm_to_wav_bytes(pcm),
                            api_key,
                            model_id=model_id,
                            session=session,
                        )
                        dt = monotonic() - t0
                        print(f"Scribe結果 ({dt:.2f}s): 「{text}」", flush=True)
                        spk_res = None
                        if spk_thread is not None:
                            spk_thread.join(timeout=1.5)
                            spk_res = spk_box["res"]
                            if spk_res is not None and spk_res.get("ok"):
                                print(
                                    f"SPEAKER ({spk_res['elapsed_ms']:.0f}ms) matched={spk_res['matched']} "
                                    f"name={spk_res['name']} top={spk_res.get('top_guess','')} "
                                    f"role={spk_res['role']} score={spk_res['score']:.3f} "
                                    f"sec={spk_res['second_score']:.3f} voiced={spk_res['voiced_sec']:.2f}s",
                                    flush=True,
                                )
                                if spk_res["matched"] and spk_res.get("name"):
                                    reactor.set_current_person(
                                        spk_res["name"],
                                        spk_res.get("speak_name") or spk_res["name"],
                                        spk_res.get("role", "owner"),
                                        "voice",
                                    )
                        active_person = reactor.get_current_person(max_age=35.0)
                        active_role = active_person["role"] if active_person else "owner"
                        speaker_hint = build_speaker_hint(active_person)
                        if text:
                            clean_text = normalize_text(text)
                            cmd_act = parse_voice_command(text) if (motion and motion.enabled) else None
                            if motion and motion.is_busy():
                                if cmd_act == "stop":
                                    motion.trigger("stop")
                                    reactor.voice_event(text, *get_command_reply("stop", active_role))
                                    continue
                                if not motion.is_idle_busy():
                                    print(f"VOICE 動作中スキップ=「{text}」", flush=True)
                                    continue
                            if enroll is not None:
                                enroll.check_timeout()
                                if enroll.active:
                                    if cmd_act == "stop":
                                        motion.trigger("stop")
                                        reactor.voice_event(text, *get_command_reply("stop", active_role))
                                        continue
                                    enroll.handle_utterance(text, pcm)
                                    continue
                                if wants_manual_enroll(text):
                                    pending_confirm = None
                                    enroll.start(trigger="manual")
                                    continue
                            if pending_confirm is not None:
                                if monotonic() - pending_confirm["ts"] > 12.0:
                                    pending_confirm = None
                                else:
                                    c_ans = parse_confirm_reply(text)
                                    if c_ans == "yes":
                                        c_act = pending_confirm["action"]
                                        pending_confirm = None
                                        if c_act != "stop" and motion and motion.is_idle_busy():
                                            motion.wait_idle_done(timeout=5.5)
                                        if motion and motion.enabled:
                                            started = motion.trigger(c_act)
                                            if started:
                                                reactor.voice_event(text, *get_command_reply(c_act, active_role))
                                        continue
                                    elif c_ans == "no":
                                        pending_confirm = None
                                        reactor.voice_event(
                                            text,
                                            "承知しました、やめておきますね。" if active_role == "guest" else "わかったで、やめとくね。",
                                            "VOICE_LISTEN",
                                            False,
                                        )
                                        continue
                                    else:
                                        pending_confirm = None
                            if reactor.rakugo_busy:
                                if cmd_act == "stop" or any(
                                    k in clean_text
                                    for k in ("やめて", "おわり", "終わり", "ストップ", "もういい")
                                ):
                                    reactor.rakugo_cancel.set()
                                    print(f"RAKUGO 中断要求=「{text}」", flush=True)
                                else:
                                    print(f"VOICE 落語中スキップ=「{text}」", flush=True)
                                continue
                            if wants_rakugo(text) and brain is not None:
                                if motion and motion.is_idle_busy():
                                    motion.wait_idle_done(timeout=5.5)
                                if reactor.find_busy or (motion and motion.is_busy()):
                                    reactor.voice_event(text, "今ちょうど動いてるから、終わったらやるな。", "VOICE_LISTEN", False)
                                    continue
                                reactor.rakugo_busy = True
                                reactor.rakugo_cancel.clear()
                                threading.Thread(
                                    target=run_rakugo_show,
                                    args=(text, brain, reactor, motion, stop_event, rakugo_notebook),
                                    daemon=True,
                                ).start()
                                continue
                            if cmd_act is not None and not (shiritori.active and cmd_act == "stop"):
                                if cmd_act != "stop" and motion.is_idle_busy():
                                    motion.wait_idle_done(timeout=5.5)
                                started = motion.trigger(cmd_act)
                                if started:
                                    reactor.voice_event(text, *get_command_reply(cmd_act, active_role))
                                continue
                            if speaker_matcher is not None and wants_speaker_check(text):
                                if spk_res and spk_res.get("matched") and spk_res.get("name"):
                                    s_who = spk_res.get("speak_name") or spk_res["name"]
                                    s_role = spk_res.get("role", "owner")
                                    s_pool = (
                                        (
                                            f"あ、{s_who}のお声ですね！ちゃんと分かりますよ。",
                                            f"{s_who}ですね、お声でばっちり分かりました！",
                                        )
                                        if s_role == "guest"
                                        else (
                                            f"あ、{s_who}の声や！お声でもちゃんと分かるでー。",
                                            f"{s_who}やろ？声聴いたらすぐ分かるわぁ！",
                                        )
                                    )
                                    s_msg = (
                                        brain.generate_line("check_voice", say_who=s_who, role=s_role, fallback_pool=s_pool)
                                        if brain is not None
                                        else random.choice(s_pool)
                                    )
                                    reactor.voice_event(text, s_msg, "VOICE_HAPPY", True)
                                elif spk_res and spk_res.get("reason") == "too_short":
                                    reactor.voice_event(
                                        text,
                                        "ちょっと短くて聞き分けられへんかったわぁ。もう一声長めに話してな。",
                                        "VOICE_WARN",
                                        False,
                                    )
                                elif spk_res and spk_res.get("reason") == "no_profile":
                                    reactor.voice_event(
                                        text,
                                        "まだお声が登録されてへんみたいやなぁ。",
                                        "VOICE_LISTEN",
                                        False,
                                    )
                                else:
                                    reactor.voice_event(
                                        text,
                                        "うーん、まだ声は登録されてへんみたいやなぁ。",
                                        "VOICE_LISTEN",
                                        False,
                                    )
                                continue
                            action = "none"
                            jev_route = "fast_chat"
                            jev_action = "none"
                            jev_action_conf = 0.0
                            if shiritori.active:
                                is_stop_phrase = any(
                                    k in clean_text
                                    for k in ("おわり", "終わり", "やめよう", "やめる", "ストップ", "もういい")
                                )
                                is_repeat_phrase = any(
                                    k in clean_text
                                    for k in ("なんて言った", "なんていった", "もう一回", "もういっかい", "次なに", "つぎなに")
                                )
                                if not is_stop_phrase and not is_repeat_phrase and len(clean_text) > 10:
                                    print(f"SHIRITORI 長文のため雑談扱い: 「{text}」", flush=True)
                                    reply = None
                                    if brain is not None:
                                        try:
                                            t1 = monotonic()
                                            r_text, led_k, wag_f, action = brain.reply(text)
                                            reply = (r_text, led_k, wag_f)
                                            print(f"Gemini応答 ({monotonic()-t1:.2f}s)", flush=True)
                                        except Exception as exc:
                                            print(f"Geminiエラー -> しりとり案内: {exc}", flush=True)
                                    if reply is None:
                                        reply = (
                                            f"しりとりちゅうだよ。次は、{shiritori.expected}、から始まる短い名詞を言ってね。",
                                            "VOICE_LISTEN",
                                            False,
                                        )
                                else:
                                    reply = shiritori.handle(text)
                                    reactor.game_active = shiritori.active
                                    print(
                                        f"SHIRITORI 進行中 expected={shiritori.expected} used={len(shiritori.used)}",
                                        flush=True,
                                    )
                            elif (
                                ("しりとり" in clean_text or "尻取り" in clean_text)
                                and not any(k in clean_text for k in ("もういい", "やめ", "おわり", "終わり", "しない"))
                            ):
                                reply = shiritori.start()
                                reactor.game_active = True
                                print(
                                    f"SHIRITORI 開始 expected={shiritori.expected}",
                                    flush=True,
                                )
                            elif face_matcher is not None and wants_face_check(text, face_matcher.known_names):
                                if motion and motion.is_idle_busy():
                                    motion.wait_idle_done(timeout=5.5)
                                if reactor.find_busy or (motion and motion.is_busy()):
                                    reactor.voice_event(text, "今ちょうど動いてるから、ちょっと待ってな。", "VOICE_LISTEN", False)
                                    continue
                                if reactor.led is not None:
                                    reactor.led.set_event("VOICE_LISTEN")
                                try:
                                    img_f = capture_csi_jpeg_bytes(timeout_ms=500)
                                    res = face_matcher.match_jpeg_bytes(img_f)
                                    print(
                                        f"FACE CHECK faces={res['faces']} matched={res['matched']} "
                                        f"name={res.get('name','')} role={res.get('role','')} "
                                        f"score={res['score']:.3f} sec={res.get('second_score', 0.0):.3f} "
                                        f"conf={res['det_conf']:.2f} thr={res['threshold']:.3f} infer={res['elapsed_ms']:.0f}ms",
                                        flush=True,
                                    )
                                    if res["matched"] and res.get("name"):
                                        who = res["name"]
                                        say_who = res.get("speak_name") or who
                                        f_role = res.get("role", "owner")
                                        reactor.set_current_person(who, say_who, f_role, "face")
                                        f_pool = (
                                            (
                                                f"あ、{say_who}やんか！ちゃんとお顔わかるでー！",
                                                f"{say_who}やろ？バッチリ見えてるで！",
                                            )
                                            if f_role == "owner"
                                            else (
                                                f"あ、{say_who}ですね！ちゃんと分かりますよ。",
                                                f"{say_who}、しっかり見えてますよ！",
                                            )
                                        )
                                        msg = (
                                            brain.generate_line("check_face", say_who=say_who, role=f_role, fallback_pool=f_pool)
                                            if brain is not None
                                            else random.choice(f_pool)
                                        )
                                        reactor.voice_event(text, msg, "VOICE_HAPPY", True)
                                    elif res["faces"] > 0:
                                        reactor.voice_event(
                                            text,
                                            "うーん、まだ登録してへん人みたいやなぁ。",
                                            "VOICE_LISTEN",
                                            False,
                                        )
                                    else:
                                        reactor.voice_event(
                                            text,
                                            "今は誰のお顔も見えへんわぁ。もう少しこっち向いてな。",
                                            "VOICE_WARN",
                                            False,
                                        )
                                except Exception as exc:
                                    print(f"FACE CHECK エラー: {exc}", flush=True)
                                    reactor.voice_event(
                                        text,
                                        "お顔うまく見えへんかったわぁ。もう一回言ってな。",
                                        "VOICE_WARN",
                                        False,
                                    )
                                continue
                            elif brain is not None:
                                if jev is None and is_filler_only(text):
                                    print(f"VOICE 相槌無視(ローカル)=「{text}」", flush=True)
                                    continue
                                find_tgt = extract_find_target(text) if enable_vision else None
                                if find_tgt is not None:
                                    if motion and motion.is_idle_busy():
                                        motion.wait_idle_done(timeout=5.5)
                                    if reactor.find_busy or (motion and motion.is_busy()):
                                        reactor.voice_event(text, "今探してるとこやで、ちょっと待ってな。", "VOICE_LISTEN", False)
                                        continue
                                    reactor.find_busy = True
                                    reactor.voice_event(text, f"{find_tgt}、探してみるでー。", "VOICE_LISTEN", False)
                                    threading.Thread(
                                        target=run_find_scan,
                                        args=(find_tgt, text, brain, reactor, motion, stop_event),
                                        daemon=True,
                                    ).start()
                                    continue
                                jev_route = "fast_chat"
                                jev_vis = False
                                if jev is not None:
                                    try:
                                        tj = monotonic()
                                        j_r, j_rc, j_a, j_ac, j_vn = jev.route(text)
                                        print(
                                            f"JEV ({monotonic()-tj:.2f}s) route={j_r}({j_rc:.2f}) act={j_a}({j_ac:.2f}) vis={j_vn:.2f}",
                                            flush=True,
                                        )
                                        if j_r == "ignore" and j_rc >= 0.70:
                                            print(f"VOICE JEV無視=「{text}」", flush=True)
                                            continue
                                        if j_r == "shiritori" and j_rc >= 0.70:
                                            reply = shiritori.start()
                                            reactor.game_active = True
                                            print(f"SHIRITORI 開始 (JEV) expected={shiritori.expected}", flush=True)
                                            reactor.voice_event(text, *reply)
                                            continue
                                        jev_act_mode = (
                                            classify_jev_action(j_r, j_rc, j_a, j_ac)
                                            if (motion and motion.enabled)
                                            else "none"
                                        )
                                        if jev_act_mode == "execute":
                                            if j_a != "stop" and motion.is_idle_busy():
                                                motion.wait_idle_done(timeout=5.5)
                                            started = motion.trigger(j_a)
                                            if started:
                                                reactor.voice_event(text, *get_command_reply(j_a, active_role))
                                            continue
                                        if jev_act_mode == "confirm":
                                            pending_confirm = {"action": j_a, "ts": monotonic()}
                                            act_label = ACTION_LABELS.get(j_a, j_a)
                                            ask_msg = (
                                                f"すみません、「{act_label}」でしょうか？よろしければ「はい」と教えてください。"
                                                if active_role == "guest"
                                                else f"ごめんな、「{act_label}」ってこと？そうなら「はい」って言ってな。"
                                            )
                                            print(
                                                f"JEV 確認待ち: action={j_a} route_conf={j_rc:.2f} act_conf={j_ac:.2f}",
                                                flush=True,
                                            )
                                            reactor.voice_event(text, ask_msg, "VOICE_LISTEN", False)
                                            continue
                                        jev_route = j_r
                                        jev_action = j_a
                                        jev_action_conf = j_ac
                                        jev_vis = (j_r == "vision" and j_rc >= 0.55) or (j_vn >= 0.65)
                                    except Exception as exc:
                                        print(f"JEVエラー -> 通常判定: {exc}", flush=True)
                                if (jev_route == "deep_chat") and not (enable_vision and (jev_vis or wants_vision(text))):
                                    with deep_lock:
                                        already_deep = deep_state["busy"]
                                        if not already_deep:
                                            deep_state["busy"] = True
                                    if already_deep:
                                        reactor.voice_event(
                                            text,
                                            "まだ前のやつ考えてるねん、ちょっと待ってな。",
                                            "VOICE_LISTEN",
                                            False,
                                        )
                                        continue
                                    reactor.voice_event(
                                        text,
                                        "うーん、ちょっとじっくり考えてみますね。" if active_role == "guest" else "うーん、ちょっとじっくり考えてみるわぁ。",
                                        "VOICE_LISTEN",
                                        False,
                                    )
                                    if motion and motion.enabled and not motion.is_busy():
                                        motion.trigger("think")
                                    threading.Thread(
                                        target=run_deep_async, args=(text, speaker_hint), daemon=True
                                    ).start()
                                    continue
                                img_bytes = None
                                if enable_vision and (jev_vis or wants_vision(text)):
                                    if reactor.led is not None:
                                        reactor.led.set_event("VOICE_LISTEN")
                                    try:
                                        tv = monotonic()
                                        img_bytes = capture_csi_jpeg_bytes()
                                        print(
                                            f"VISION 撮影完了 ({monotonic()-tv:.2f}s, {len(img_bytes)}B)",
                                            flush=True,
                                        )
                                    except Exception as exc:
                                        print(f"VISION 撮影失敗: {exc}", flush=True)
                                        reactor.voice_event(
                                            text,
                                            "カメラうまく見えへんかったわぁ。もう一回言ってな。",
                                            "VOICE_WARN",
                                            False,
                                        )
                                        continue
                                try:
                                    t1 = monotonic()
                                    r_text, led_k, wag_f, action = brain.reply(
                                        text, image_bytes=img_bytes, system_extra=speaker_hint
                                    )
                                    if img_bytes is not None:
                                        action = "none"
                                    reply = (r_text, led_k, wag_f)
                                    print(
                                        f"Gemini応答 ({monotonic()-t1:.2f}s{' vision' if img_bytes is not None else ''})",
                                        flush=True,
                                    )
                                except Exception as exc:
                                    print(f"Geminiエラー -> ルール代用: {exc}", flush=True)
                                    reply = (
                                        ("うまく見られへんかったわぁ。", "VOICE_WARN", False)
                                        if img_bytes is not None
                                        else pick_reply(text)
                                    )
                            else:
                                reply = pick_reply(text)
                            if reply is None:
                                print(f"VOICE 無視=「{text}」", flush=True)
                            else:
                                reactor.voice_event(text, *reply)
                                if motion and motion.enabled and action != "none" and not motion.is_idle_busy():
                                    if should_allow_gemini_action(
                                        action,
                                        jev is not None,
                                        jev_route=jev_route,
                                        jev_action=jev_action,
                                        jev_action_conf=jev_action_conf,
                                    ):
                                        motion.trigger(action)
                                    else:
                                        print(
                                            f"VOICE Gemini単独動作を抑止: action={action} "
                                            f"jev_route={jev_route} jev_act={jev_action}({jev_action_conf:.2f})",
                                            flush=True,
                                        )
                    except Exception as exc:
                        print(f"Scribeエラー: {exc}", flush=True)
                    finally:
                        reactor.voice_busy = False
    except Exception as exc:
        print(f"音声認識停止: {exc}", flush=True)
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                pass


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seconds", type=int, default=86400)
    p.add_argument("--window", type=float, default=0.65)
    p.add_argument("--stt", choices=("vosk", "scribe"), default="vosk")
    p.add_argument("--llm", choices=("rule", "gemini"), default="rule")
    p.add_argument(
        "--gemini-model",
        default="gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-4-hydrogen,gemini-helium",
    )
    p.add_argument(
        "--gemini-deep-model",
        default="gemini-4-carbon,gemini-4-helium,gemini-4-hydrogen,gemini-3.5-flash-lite",
    )
    p.add_argument("--enable-jev", action="store_true", help="TypeSafe AI Jev による高速振り分けを有効化")
    p.add_argument("--tts", choices=("jtalk", "elevenlabs"), default="jtalk")
    p.add_argument("--tts-model", default="eleven_v4_turbo,eleven_turbo_v2_5,eleven_flash_v2_5")
    p.add_argument("--voice-id", default="JBFqnCBsd6RMkjVDRZzb")
    p.add_argument("--scribe-model", default="scribe_v3")
    p.add_argument("--vad-min-rms", type=float, default=450.0)
    p.add_argument(
        "--key-stdin",
        action="store_true",
        help="ElevenLabs APIキーを標準入力1行目からメモリにのみ読み込む",
    )
    p.add_argument(
        "--keys-stdin",
        action="store_true",
        help="1行目=ElevenLabsキー, 2行目=Geminiキー を標準入力から読み込む",
    )
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--mic", default="plughw:CARD=Device,DEV=0")
    p.add_argument("--no-wag", action="store_true")
    p.add_argument("--no-say", action="store_true")
    p.add_argument("--no-led", action="store_true")
    p.add_argument("--enable-walk", action="store_true", help="音声コマンドによる歩行・姿勢動作を有効化")
    p.add_argument("--enable-vision", action="store_true", help="CSIカメラ画像認識(Gemini Vision)を有効化")
    p.add_argument("--enable-face", action="store_true", help="完全ローカル顔認識(YuNet+SFace)を有効化")
    p.add_argument("--face-profile", default=str(Path.home() / ".config" / "tacopi" / "face_owner.json"))
    p.add_argument("--face-interval", type=float, default=1.5)
    p.add_argument("--face-cooldown", type=float, default=90.0)
    p.add_argument("--face-threshold", type=float, default=None)
    p.add_argument("--enable-speaker", action="store_true", help="完全ローカル話者認識(sherpa-onnx CAM++)による敬語/タメ口・呼び名自動切替を有効化")
    p.add_argument("--speaker-profile", default=str(Path.home() / ".config" / "tacopi" / "voice_speakers.json"))
    p.add_argument("--speaker-threshold", type=float, default=None)
    p.add_argument("--enable-auto-enroll", action="store_true", help="未登録の顔が近づいたときに同意確認つきで顔＋声紋を自動登録する")
    p.add_argument("--auto-enroll-cooldown", type=float, default=60.0)
    p.add_argument("--enable-battery", action="store_true", help="充電開始(えさ)と低電圧(腹減った)の自動発話を有効化")
    p.add_argument("--battery-low", type=float, default=7.45)
    p.add_argument("--battery-crit", type=float, default=7.15)
    p.add_argument("--battery-jump", type=float, default=0.18)
    p.add_argument("--enable-idle", action="store_true", help="静かなときの自律アイドル挙動を有効化")
    p.add_argument("--idle-min", type=float, default=45.0)
    p.add_argument("--idle-max", type=float, default=90.0)
    p.add_argument("--right-scale", type=float, default=0.915)
    p.add_argument("--walk-deg", type=float, default=6.0)
    p.add_argument("--walk-dt", type=float, default=0.020)
    p.add_argument("--walk-cycles", type=int, default=4)
    p.add_argument("--turn-cycles", type=int, default=4)
    p.add_argument("--back-cycles", type=int, default=3)
    args = p.parse_args()
    force_ipv4_dns()

    api_key = None
    gemini_key = None
    jev_key = None
    if args.keys_stdin:
        api_key = sys.stdin.readline().strip()
        gemini_key = sys.stdin.readline().strip()
        jev_key = sys.stdin.readline().strip()
    elif args.key_stdin:
        api_key = sys.stdin.readline().strip()
    else:
        api_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
        gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
        jev_key = os.environ.get("TYPESAFE_API_KEY", "").strip()

    if args.stt == "scribe" or args.tts == "elevenlabs":
        if not api_key:
            raise SystemExit(
                "エラー: ELEVENLABS_API_KEY が空です（--key-stdin / --keys-stdin / 環境変数で渡してください）"
            )
        print("ElevenLabs APIキーをメモリに読み込みました（値は非表示）", flush=True)

    brain = None
    if args.llm == "gemini":
        if not gemini_key:
            raise SystemExit(
                "エラー: GEMINI_API_KEY が空です（--keys-stdin または環境変数で渡してください）"
            )
        brain = GeminiBrain(
            gemini_key,
            model=args.gemini_model,
            deep_model=args.gemini_deep_model,
        )
        print(
            f"Gemini APIキーをメモリに読み込みました（fast={args.gemini_model} deep={args.gemini_deep_model}、値は非表示）",
            flush=True,
        )

    jev = None
    if args.enable_jev:
        if not jev_key:
            raise SystemExit(
                "エラー: TYPESAFE_API_KEY が空です（--keys-stdin の3行目または環境変数で渡してください）"
            )
        jev = JevRouter(jev_key)
        print("Jev ルーターON (api.typesafe.ai/v1/systemone、キー値は非表示)", flush=True)

    stop_event = threading.Event()

    def handle_signal(signum, _frame):
        print(f"停止シグナル受信 ({signum})", flush=True)
        stop_event.set()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    led = None
    if not args.no_led:
        led = LedController(stop_event)
        led.start()

    reactor = Reactor(
        not args.no_wag,
        not args.no_say,
        led,
        tts_mode=args.tts,
        elevenlabs_key=api_key,
        voice_id=args.voice_id,
        tts_model=args.tts_model,
    )
    motion = MotionController(args, reactor, stop_event)
    if args.enable_walk:
        print(
            f"音声コマンド動作ON (right_scale={args.right_scale}, deg={args.walk_deg}, "
            f"dt={args.walk_dt}, fwd={args.walk_cycles}, turn={args.turn_cycles}, back={args.back_cycles})",
            flush=True,
        )
    if args.enable_vision:
        print("画像認識ON (ov5647 rpicam-still -> Gemini Vision、一時ファイル即削除)", flush=True)
    face_matcher = None
    if args.enable_face:
        try:
            from tacopi_face import LocalFaceMatcher

            face_matcher = LocalFaceMatcher(
                profile_path=args.face_profile,
                threshold_override=args.face_threshold,
            )
            if face_matcher.profile is None:
                print(f"顔認識スキップ: 登録プロファイルがありません ({args.face_profile})", flush=True)
                face_matcher = None
            else:
                total_embs = sum(len(p["embeddings"]) for p in face_matcher.people)
                print(
                    f"ローカル顔認識ON (YuNet+SFace, people={len(face_matcher.people)}, embs={total_embs}, thr={face_matcher.threshold:.3f})",
                    flush=True,
                )
        except Exception as exc:
            print(f"顔認識初期化失敗: {exc}", flush=True)
            face_matcher = None
    speaker_matcher = None
    if args.enable_speaker:
        try:
            from tacopi_speaker import LocalSpeakerMatcher

            speaker_matcher = LocalSpeakerMatcher(
                profile_path=args.speaker_profile,
                threshold_override=args.speaker_threshold,
            )
            spk_embs = sum(len(p["embeddings"]) for p in speaker_matcher.people)
            print(
                f"ローカル話者認識ON (CAM++, people={len(speaker_matcher.people)}, embs={spk_embs}, thr={speaker_matcher.threshold:.3f}・自動リロード有効)",
                flush=True,
            )
        except Exception as exc:
            print(f"話者認識初期化失敗: {exc}", flush=True)
            speaker_matcher = None
    enroll = None
    if args.enable_auto_enroll and face_matcher is not None:
        enroll = AutoEnrollSession(
            face_matcher,
            speaker_matcher,
            brain,
            reactor,
            motion,
            cooldown=args.auto_enroll_cooldown,
        )
        print(
            f"会話式自動登録ON (顔+声紋・口調毎回確認・cooldown={args.auto_enroll_cooldown:.0f}s)",
            flush=True,
        )
    touch = DualTouch("D2", "D3")
    if args.stt == "scribe":
        rakugo_notebook = RakugoNotebook() if brain is not None else None
        if rakugo_notebook is not None:
            print(
                f"落語ネタ帳ON ({rakugo_notebook.path.name}, 未上演={rakugo_notebook.count_unplayed()}, 総数={len(rakugo_notebook.scripts)})",
                flush=True,
            )
            rakugo_notebook.refill_async(brain, stop_event)
        voice_thread = threading.Thread(
            target=voice_loop_scribe,
            args=(
                stop_event,
                args.mic,
                reactor,
                api_key,
                args.scribe_model,
                args.vad_min_rms,
                brain,
                motion,
                args.enable_vision,
                jev,
                face_matcher,
                speaker_matcher,
                enroll,
                rakugo_notebook,
            ),
            daemon=True,
        )
    else:
        voice_thread = threading.Thread(
            target=voice_loop,
            args=(stop_event, args.model, args.mic, reactor, motion),
            daemon=True,
        )
    voice_thread.start()
    if face_matcher is not None:
        threading.Thread(
            target=face_watch_loop,
            args=(
                stop_event,
                reactor,
                motion,
                face_matcher,
                args.face_interval,
                args.face_cooldown,
                enroll,
                brain,
            ),
            daemon=True,
        ).start()
    if args.enable_idle:
        threading.Thread(
            target=idle_loop,
            args=(stop_event, reactor, motion, args.idle_min, args.idle_max, enroll),
            daemon=True,
        ).start()
    if args.enable_battery:
        threading.Thread(
            target=battery_loop,
            args=(
                stop_event,
                reactor,
                motion,
                enroll,
                brain,
                4.0,
                args.battery_low,
                args.battery_crit,
                args.battery_jump,
            ),
            daemon=True,
        ).start()

    start = monotonic()
    prev_l, prev_r = touch.touch_L.value(), touch.touch_R.value()
    pending = None
    cooldown_until = 0.0
    counts = {k: 0 for k in ("L", "R", "LS", "RS")}
    print(
        f"コンパニオン開始 ({args.seconds}秒) raw=({prev_l},{prev_r})",
        flush=True,
    )

    def emit(val, t, raw):
        counts[val] += 1
        print(f"[{t:6.2f}s] ★ {val}: {LABELS[val]} raw={raw}", flush=True)
        reactor.touch_event(val)

    try:
        while not stop_event.is_set() and monotonic() - start < args.seconds:
            now = monotonic()
            t = now - start
            cur_l, cur_r = touch.touch_L.value(), touch.touch_R.value()
            raw = (cur_l, cur_r)
            edge_l = prev_l == 1 and cur_l == 0
            edge_r = prev_r == 1 and cur_r == 0

            if now >= cooldown_until:
                if pending is None:
                    if edge_l and not edge_r:
                        pending = ("L", now)
                    elif edge_r and not edge_l:
                        pending = ("R", now)
                    elif edge_l and edge_r:
                        emit("R", t, raw)
                        cooldown_until = now + 0.35
                else:
                    first, t0 = pending
                    if first == "R" and edge_l:
                        emit("RS", t, raw)
                        pending = None
                        cooldown_until = now + 0.45
                    elif first == "L" and edge_r:
                        emit("LS", t, raw)
                        pending = None
                        cooldown_until = now + 0.45
                    elif now - t0 >= args.window:
                        emit(first, t, raw)
                        pending = None
                        cooldown_until = now + 0.25
            else:
                pending = None

            prev_l, prev_r = cur_l, cur_r
            sleep(0.02)
    finally:
        stop_event.set()
        motion.cleanup()
        voice_thread.join(timeout=2.5)
        reactor.cleanup()
        touch.close()
        if led is not None:
            led.join()
    print("終了 タッチ検出:", counts, flush=True)


if __name__ == "__main__":
    main()
