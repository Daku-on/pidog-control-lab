"""たこぱい 完全ローカル話者認識（声紋）モジュール（sherpa-onnx CAM++）。

録音音声および声紋ベクトルは外部APIへ一切送信しない。
登録時は無音除去後の音声から抽出した特徴量ベクトルのみをローカルJSON（chmod 600）へ保存し、元音声は保存しない。
"""

import argparse
from array import array
import json
import os
from pathlib import Path
import subprocess
import threading
from time import monotonic, sleep

import numpy as np

ROOT = Path(__file__).resolve().parent
DEFAULT_MODEL = (
    ROOT / "models" / "speaker" / "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
)
DEFAULT_PROFILE = Path.home() / ".config" / "tacopi" / "voice_speakers.json"
DEFAULT_FACE_PROFILE = Path.home() / ".config" / "tacopi" / "face_owner.json"
DEFAULT_MIC = "plughw:CARD=Device,DEV=0"
DEFAULT_THRESHOLD = 0.45
MAX_EMBEDDINGS_PER_PERSON = 8
SAMPLE_RATE = 16000


def _compute_centroid(embs):
    vecs = []
    for e in embs:
        v = np.asarray(e, dtype=np.float32).reshape(-1)
        n = float(np.linalg.norm(v))
        if n > 0:
            vecs.append(v / n)
    if not vecs:
        return None
    c = np.mean(vecs, axis=0).astype(np.float32)
    cn = float(np.linalg.norm(c))
    if cn > 0:
        c = c / cn
    return c


def _cosine(a, b):
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na <= 0 or nb <= 0:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def pcm_bytes_to_float32(pcm_bytes):
    if len(pcm_bytes) % 2:
        pcm_bytes = pcm_bytes[:-1]
    arr = np.frombuffer(pcm_bytes, dtype=np.int16)
    return (arr.astype(np.float32) / 32768.0).copy()


def extract_voiced_samples(samples, sample_rate=SAMPLE_RATE, frame_ms=30):
    """エネルギーベースで無音区間を除いた発話サンプル列だけを返す。"""
    frame_len = max(1, int(sample_rate * frame_ms / 1000))
    n_frames = len(samples) // frame_len
    if n_frames == 0:
        return np.zeros(0, dtype=np.float32), 0.0
    frames = samples[: n_frames * frame_len].reshape(n_frames, frame_len)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    noise_floor = float(np.percentile(rms, 15))
    peak = float(np.percentile(rms, 95))
    # 連続発話（無音区間が15%未満）で noise_floor が声レベルに達しても切られないよう上限を設ける
    noise_thr = min(noise_floor * 2.2, 0.035)
    thr = max(0.009, noise_thr, peak * 0.20)
    mask = rms >= thr
    # 前後1フレームずつ残して子音の立ち上がり・語尾欠けを防ぐ
    padded = mask.copy()
    if n_frames > 1:
        padded[1:] |= mask[:-1]
        padded[:-1] |= mask[1:]
    voiced = frames[padded].reshape(-1)
    return voiced.astype(np.float32), float(len(voiced)) / float(sample_rate)


def _detect_spk_en_pin():
    try:
        import robot_hat

        return str(int(robot_hat.__device__.spk_en))
    except Exception:
        return "12"


def play_beep_cue(kind="start", rate=48000):
    """GPIO spk_en を制御して分かりやすい開始・完了ビープ音を鳴らす。"""
    import math
    import struct
    import tempfile

    def tone(freq, dur, amp=0.50):
        n = int(rate * dur)
        out = bytearray()
        for i in range(n):
            env = min(1.0, i / 400.0, (n - i) / 400.0)
            s = int(amp * 32767 * env * math.sin(2.0 * math.pi * freq * i / rate))
            out += struct.pack("<hh", s, s)
        return bytes(out)

    gap = bytes(int(rate * 0.14) * 4)
    lead = bytes(int(rate * 0.22) * 4)
    tail = bytes(int(rate * 0.20) * 4)
    if kind == "start":
        pcm = lead + tone(660, 0.14) + gap + tone(660, 0.14) + gap + tone(1047, 0.26) + tail
    elif kind == "ok":
        pcm = lead + tone(880, 0.12) + gap + tone(1319, 0.24) + tail
    else:
        pcm = lead + tone(440, 0.18) + gap + tone(330, 0.26) + tail

    pin = _detect_spk_en_pin()
    subprocess.run(["pinctrl", "set", pin, "op", "dh"], check=True)
    try:
        with tempfile.NamedTemporaryFile(suffix=".pcm") as f:
            f.write(pcm)
            f.flush()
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
                    str(rate),
                    f.name,
                ],
                check=True,
                timeout=10,
            )
    finally:
        subprocess.run(["pinctrl", "set", pin, "op", "dl"], check=False)


def load_profile(profile_path=DEFAULT_PROFILE):
    p = Path(profile_path)
    if not p.exists():
        return None
    data = json.loads(p.read_text(encoding="utf-8"))
    thr = float(data.get("threshold", DEFAULT_THRESHOLD))
    people = []
    for item in data.get("people", []):
        embs = []
        for vec in item.get("embeddings", []):
            arr = np.asarray(vec, dtype=np.float32).reshape(-1)
            if arr.size >= 64:
                embs.append(arr)
        if not embs:
            continue
        people.append(
            {
                "name": str(item.get("name", "いつもの人")).strip() or "いつもの人",
                "speak_name": str(item.get("speak_name", "")).strip(),
                "role": str(item.get("role", "owner")).strip() or "owner",
                "embeddings": embs,
                "centroid": _compute_centroid(embs),
            }
        )
    if not people:
        return None
    return {
        "threshold": thr,
        "people": people,
        "model": str(data.get("model", "campplus_zh_en_16k_adv")),
    }


def save_profile(people, threshold=DEFAULT_THRESHOLD, profile_path=DEFAULT_PROFILE):
    p = Path(profile_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(p.parent, 0o700)
    payload = {
        "model": "campplus_zh_en_16k_adv",
        "threshold": float(threshold),
        "people": [
            {
                "name": str(person["name"]).strip() or "いつもの人",
                **(
                    {"speak_name": str(person["speak_name"]).strip()}
                    if str(person.get("speak_name", "")).strip()
                    else {}
                ),
                "role": str(person.get("role", "owner")).strip() or "owner",
                "embeddings": [
                    np.asarray(e, dtype=np.float32).reshape(-1).tolist()
                    for e in person["embeddings"]
                ],
            }
            for person in people
            if person.get("embeddings")
        ],
    }
    tmp = p.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
            f.write("\n")
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
    tmp.replace(p)
    os.chmod(p, 0o600)


def lookup_face_metadata(name, face_profile=DEFAULT_FACE_PROFILE):
    """顔認識プロファイルに同名の人物がいれば speak_name / role を引き継ぐ。"""
    p = Path(face_profile)
    if not p.exists():
        return "", ""
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        for item in data.get("people", []):
            if str(item.get("name", "")).strip() == name:
                return str(item.get("speak_name", "")).strip(), str(item.get("role", "")).strip()
    except Exception:
        pass
    return "", ""


def record_pcm_from_mic(seconds=9.0, device=DEFAULT_MIC, sample_rate=SAMPLE_RATE):
    """ディスクに保存せず、arecord の標準出力からメモリへ直接録音する。"""
    total_bytes = int(seconds * sample_rate * 2)
    cmd = [
        "arecord",
        "-D",
        device,
        "-f",
        "S16_LE",
        "-c",
        "1",
        "-r",
        str(sample_rate),
        "-t",
        "raw",
        "-d",
        str(int(round(seconds))),
        "-q",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        pcm, err = proc.communicate(timeout=seconds + 8.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise RuntimeError("録音がタイムアウトしました")
    if proc.returncode != 0 and not pcm:
        raise RuntimeError(f"arecord 失敗: {err.decode(errors='ignore').strip()}")
    if len(pcm) > total_bytes:
        pcm = pcm[:total_bytes]
    return pcm


class LocalSpeakerMatcher:
    """sherpa-onnx CAM++ による完全ローカル話者認識（ホットリロード対応）。"""

    def __init__(
        self,
        model_path=DEFAULT_MODEL,
        profile_path=DEFAULT_PROFILE,
        threshold_override=None,
        num_threads=2,
    ):
        import sherpa_onnx

        self.model_path = Path(model_path)
        self.profile_path = Path(profile_path)
        if not self.model_path.exists():
            raise FileNotFoundError(f"声紋モデルが見つかりません: {self.model_path}")
        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(self.model_path),
            num_threads=int(num_threads),
            provider="cpu",
        )
        self.extractor = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
        self.lock = threading.Lock()
        self._profile_sig = None
        self.profile = load_profile(self.profile_path)
        self._profile_sig = self._stat_sig()
        self.threshold_override = (
            float(threshold_override) if threshold_override is not None else None
        )

    def _stat_sig(self):
        try:
            st = self.profile_path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def reload_if_changed(self):
        sig = self._stat_sig()
        if sig == self._profile_sig or sig is None:
            return False
        try:
            new_prof = load_profile(self.profile_path)
        except Exception as exc:
            print(f"SPEAKER PROFILE リロード失敗（旧設定を維持）: {exc}", flush=True)
            return False
        with self.lock:
            self.profile = new_prof
            self._profile_sig = sig
        if new_prof is not None:
            total = sum(len(p["embeddings"]) for p in new_prof["people"])
            print(
                f"SPEAKER PROFILE 自動リロード: people={len(new_prof['people'])} embs={total} thr={self.threshold:.3f}",
                flush=True,
            )
        return True

    def reload_profile(self):
        with self.lock:
            self.profile = load_profile(self.profile_path)
            self._profile_sig = self._stat_sig()

    def upsert_speaker(self, name, speak_name, role, emb):
        """メモリ上の声紋ベクトルを既存プロファイルへアトミックに追加/更新する（元音声非保存）。"""
        name = str(name).strip()
        if not name or emb is None:
            raise ValueError("name と emb が必要です")
        with self.lock:
            prof = load_profile(self.profile_path)
            thr = self.threshold_override if self.threshold_override is not None else (
                prof["threshold"] if prof else DEFAULT_THRESHOLD
            )
            people = list(prof["people"]) if prof else []
            existing = next((p for p in people if p["name"] == name), None)
            if existing is not None:
                merged = (existing["embeddings"] + [emb])[-MAX_EMBEDDINGS_PER_PERSON:]
                existing["embeddings"] = merged
                existing["centroid"] = _compute_centroid(merged)
                if speak_name:
                    existing["speak_name"] = str(speak_name).strip()
                if role:
                    existing["role"] = str(role).strip()
                count = len(merged)
            else:
                people.append(
                    {
                        "name": name,
                        "speak_name": str(speak_name or "").strip(),
                        "role": str(role or "guest").strip(),
                        "embeddings": [emb],
                        "centroid": emb,
                    }
                )
                count = 1
            save_profile(people, threshold=thr, profile_path=self.profile_path)
            self.profile = load_profile(self.profile_path)
            self._profile_sig = self._stat_sig()
        return len(people), count

    @property
    def people(self):
        return self.profile["people"] if self.profile else []

    @property
    def threshold(self):
        if self.threshold_override is not None:
            return self.threshold_override
        return self.profile["threshold"] if self.profile else DEFAULT_THRESHOLD

    def extract_embedding_from_samples(self, voiced_samples, min_voiced_sec=1.5, sample_rate=SAMPLE_RATE):
        """無音除去済みのfloat32サンプル列（複数発話連結など）から声紋ベクトルを抽出する。"""
        voiced = np.asarray(voiced_samples, dtype=np.float32).reshape(-1)
        voiced_sec = float(len(voiced)) / float(sample_rate)
        if voiced_sec < min_voiced_sec:
            return None, voiced_sec
        with self.lock:
            st = self.extractor.create_stream()
            st.accept_waveform(sample_rate, voiced)
            st.input_finished()
            if not self.extractor.is_ready(st):
                return None, voiced_sec
            emb = np.asarray(self.extractor.compute(st), dtype=np.float32).reshape(-1)
        n = float(np.linalg.norm(emb))
        if n > 0:
            emb = emb / n
        return emb, voiced_sec

    def extract_embedding(self, pcm_bytes, min_voiced_sec=0.80, sample_rate=SAMPLE_RATE):
        samples = pcm_bytes_to_float32(pcm_bytes)
        voiced, _ = extract_voiced_samples(samples, sample_rate=sample_rate)
        return self.extract_embedding_from_samples(
            voiced, min_voiced_sec=min_voiced_sec, sample_rate=sample_rate
        )

    def cross_similarity(self, embs_a, embs_b):
        ca = _compute_centroid(embs_a)
        cb = _compute_centroid(embs_b)
        if ca is None or cb is None:
            return 0.0
        return _cosine(ca, cb)

    def match_pcm(self, pcm_bytes, min_voiced_sec=0.90, sample_rate=SAMPLE_RATE):
        t0 = monotonic()
        self.reload_if_changed()
        if self.profile is None:
            return {
                "ok": False,
                "reason": "no_profile",
                "matched": False,
                "name": "",
                "speak_name": "",
                "role": "",
                "score": 0.0,
                "second_score": 0.0,
                "voiced_sec": 0.0,
                "elapsed_ms": (monotonic() - t0) * 1000.0,
            }
        emb, voiced_sec = self.extract_embedding(
            pcm_bytes, min_voiced_sec=min_voiced_sec, sample_rate=sample_rate
        )
        if emb is None:
            return {
                "ok": False,
                "reason": "too_short",
                "matched": False,
                "name": "",
                "speak_name": "",
                "role": "",
                "score": 0.0,
                "second_score": 0.0,
                "voiced_sec": voiced_sec,
                "elapsed_ms": (monotonic() - t0) * 1000.0,
            }
        with self.lock:
            scores = []
            for person in self.profile["people"]:
                cent = person.get("centroid")
                if cent is None:
                    cent = _compute_centroid(person["embeddings"])
                scores.append((_cosine(emb, cent), person))
        scores.sort(key=lambda x: x[0], reverse=True)
        top_sc, top_p = scores[0]
        sec_sc = scores[1][0] if len(scores) >= 2 else 0.0
        thr = self.threshold
        matched = top_sc >= thr and (len(scores) < 2 or (top_sc - sec_sc) >= 0.05)
        name = top_p["name"] if matched else ""
        speak_name = (top_p.get("speak_name") or name) if matched else ""
        role = top_p.get("role", "owner") if matched else ""
        return {
            "ok": True,
            "reason": "matched" if matched else "below_threshold",
            "matched": matched,
            "name": name,
            "speak_name": speak_name,
            "role": role,
            "score": top_sc,
            "second_score": sec_sc,
            "top_guess": top_p["name"],
            "threshold": thr,
            "voiced_sec": voiced_sec,
            "elapsed_ms": (monotonic() - t0) * 1000.0,
        }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model", default=str(DEFAULT_MODEL))
    p.add_argument("--profile", default=str(DEFAULT_PROFILE))
    p.add_argument("--face-profile", default=str(DEFAULT_FACE_PROFILE))
    p.add_argument("--mic", default=DEFAULT_MIC)
    p.add_argument("--threshold", type=float, default=None)
    p.add_argument("--seconds", type=float, default=9.0)
    p.add_argument("--name", help="登録または操作する名前")
    p.add_argument("--speak-name", default="", help="音声読み上げ用の名前")
    p.add_argument("--role", default="", help="owner または guest（未指定時は顔プロファイルから継承）")
    p.add_argument("--enroll-mic", action="store_true", help="マイクから録音して新規登録/上書き")
    p.add_argument("--append-mic", action="store_true", help="マイクから録音して既存話者へ追加")
    p.add_argument("--check-mic", action="store_true", help="マイクから数秒録音して照合テスト")
    p.add_argument("--countdown", type=int, default=3)
    p.add_argument("--beep-cue", action="store_true", help="開始・完了をスピーカーのビープ音で知らせる")
    p.add_argument("--remove", help="指定名の話者を削除")
    p.add_argument("--set-role", nargs=2, metavar=("NAME", "ROLE"))
    p.add_argument("--list", action="store_true")
    args = p.parse_args()

    if args.list:
        prof = load_profile(args.profile)
        if not prof:
            print("PROFILE=none")
            return
        print(
            f"PROFILE=ok people={len(prof['people'])} threshold={prof['threshold']} model={prof['model']}"
        )
        for person in prof["people"]:
            sp = f" speak={person['speak_name']}" if person.get("speak_name") else ""
            print(f"  - name={person['name']}{sp} role={person['role']} count={len(person['embeddings'])}")
        for i in range(len(prof["people"])):
            for j in range(i + 1, len(prof["people"])):
                pa, pb = prof["people"][i], prof["people"][j]
                sim = _cosine(pa["centroid"], pb["centroid"])
                print(f"  CROSS_SIM({pa['name']}, {pb['name']})={sim:.3f}")
        return

    if args.remove:
        prof = load_profile(args.profile)
        if not prof:
            print("PROFILE=none")
            return
        new_people = [x for x in prof["people"] if x["name"] != args.remove]
        if len(new_people) == len(prof["people"]):
            print(f"REMOVE=not_found name={args.remove}")
            return
        if new_people:
            save_profile(new_people, threshold=prof["threshold"], profile_path=args.profile)
        else:
            Path(args.profile).unlink(missing_ok=True)
        print(f"REMOVE=ok name={args.remove} remaining={len(new_people)}")
        return

    if args.set_role:
        nm, rl = args.set_role
        prof = load_profile(args.profile)
        if not prof:
            raise SystemExit("エラー: プロファイルがありません")
        found = False
        for person in prof["people"]:
            if person["name"] == nm:
                person["role"] = rl
                found = True
        if not found:
            raise SystemExit(f"エラー: {nm} が見つかりません")
        save_profile(prof["people"], threshold=prof["threshold"], profile_path=args.profile)
        print(f"SET_ROLE=ok name={nm} role={rl}")
        return

    matcher = LocalSpeakerMatcher(
        model_path=args.model,
        profile_path=args.profile,
        threshold_override=args.threshold,
    )

    if args.enroll_mic or args.append_mic:
        if not args.name:
            raise SystemExit("エラー: --name を指定してください")
        if args.beep_cue:
            play_beep_cue("start")
            sleep(0.25)
        else:
            for c in range(args.countdown, 0, -1):
                print(f"録音開始まで {c}...", flush=True)
                sleep(1.0)
        print(f"録音中 ({args.seconds:.1f}秒) — 台本を自然な声で読んでください！", flush=True)
        pcm = record_pcm_from_mic(seconds=args.seconds, device=args.mic)
        print("録音完了 -> 声紋抽出中（元音声は破棄）...", flush=True)
        emb, voiced_sec = matcher.extract_embedding(pcm, min_voiced_sec=2.0)
        del pcm
        if emb is None:
            if args.beep_cue:
                play_beep_cue("fail")
            raise SystemExit(f"エラー: 有音区間が短すぎます ({voiced_sec:.2f}s)。もう少し大きな声で話してください。")
        f_speak, f_role = lookup_face_metadata(args.name, args.face_profile)
        speak_name = args.speak_name.strip() or f_speak
        role = args.role.strip() or f_role or "owner"
        thr = (
            args.threshold
            if args.threshold is not None
            else (matcher.profile["threshold"] if matcher.profile else DEFAULT_THRESHOLD)
        )
        people = list(matcher.profile["people"]) if matcher.profile else []
        if args.append_mic:
            target = next((x for x in people if x["name"] == args.name), None)
            if target is None:
                raise SystemExit(f"エラー: {args.name} が未登録です（先に --enroll-mic を実行）")
            target["embeddings"] = (target["embeddings"] + [emb])[-MAX_EMBEDDINGS_PER_PERSON:]
            target["centroid"] = _compute_centroid(target["embeddings"])
            if speak_name:
                target["speak_name"] = speak_name
            if args.role.strip():
                target["role"] = role
            cnt = len(target["embeddings"])
        else:
            people = [x for x in people if x["name"] != args.name]
            people.append(
                {
                    "name": args.name,
                    "speak_name": speak_name,
                    "role": role,
                    "embeddings": [emb],
                    "centroid": emb,
                }
            )
            cnt = 1
        save_profile(people, threshold=thr, profile_path=args.profile)
        matcher.reload_profile()
        print(
            f"ENROLL=ok name={args.name} speak={speak_name or args.name} role={role} "
            f"voiced={voiced_sec:.2f}s count={cnt} people={len(people)} thr={thr}"
        )
        if args.beep_cue:
            play_beep_cue("ok")
        for other in people:
            if other["name"] != args.name:
                sim = _cosine(emb, other["centroid"])
                print(f"CROSS_SIM({args.name}, {other['name']})={sim:.3f}")
        return

    if args.check_mic:
        for c in range(args.countdown, 0, -1):
            print(f"テスト録音まで {c}...", flush=True)
            sleep(1.0)
        print(f"録音中 ({args.seconds:.1f}秒)...", flush=True)
        pcm = record_pcm_from_mic(seconds=args.seconds, device=args.mic)
        res = matcher.match_pcm(pcm, min_voiced_sec=0.80)
        del pcm
        print(
            f"CHECK ok={res['ok']} matched={res['matched']} name={res['name']} "
            f"top={res.get('top_guess','')} role={res['role']} score={res['score']:.3f} "
            f"sec={res['second_score']:.3f} voiced={res['voiced_sec']:.2f}s "
            f"infer={res['elapsed_ms']:.1f}ms"
        )
        return

    p.print_help()


if __name__ == "__main__":
    main()
