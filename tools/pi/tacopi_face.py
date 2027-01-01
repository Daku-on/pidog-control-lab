"""たこぱい 完全ローカル顔認識モジュール（OpenCV YuNet + SFace、複数人物対応）。

カメラ画像および参照顔画像は外部APIへ一切送信しない。
登録時は128次元の特徴量ベクトルのみをローカルJSON（chmod 600）へ保存し、元画像は保持しない。
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
from time import monotonic

import cv2
import numpy as np
from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parent
DEFAULT_YUNET = ROOT / "models" / "face" / "face_detection_yunet_2023mar.onnx"
DEFAULT_SFACE = ROOT / "models" / "face" / "face_recognition_sface_2021dec.onnx"
DEFAULT_PROFILE = Path.home() / ".config" / "tacopi" / "face_owner.json"
DEFAULT_THRESHOLD = 0.363  # SFace 公式推奨コサイン類似度閾値
MAX_EMBEDDINGS_PER_PERSON = 12


def capture_jpeg_bytes(width=640, height=480, quality=80, timeout_ms=200):
    """ov5647 CSIカメラで1枚撮影してJPEGバイト列を返す（一時ファイルは即削除）。"""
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


def decode_image_bytes(img_bytes):
    arr = np.frombuffer(img_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("画像をデコードできませんでした")
    return img


def load_image_file(path):
    """EXIF回転を反映したBGR画像を返す。"""
    with Image.open(path) as pil_img:
        pil_img = ImageOps.exif_transpose(pil_img).convert("RGB")
        rgb = np.asarray(pil_img)
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def resize_for_detection(img, max_side=960):
    h, w = img.shape[:2]
    longest = max(h, w)
    if longest <= max_side:
        return img, 1.0
    scale = max_side / float(longest)
    return cv2.resize(img, (max(1, int(w * scale)), max(1, int(h * scale)))), scale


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
    return c.reshape(1, -1)


def _parse_embs(raw_list):
    embs = []
    for vec in raw_list:
        arr = np.asarray(vec, dtype=np.float32).reshape(1, -1)
        if arr.shape[1] == 128:
            embs.append(arr)
    return embs


def load_profile(profile_path=DEFAULT_PROFILE):
    p = Path(profile_path)
    if not p.exists():
        return None
    data = json.loads(p.read_text(encoding="utf-8"))
    thr = float(data.get("threshold", DEFAULT_THRESHOLD))
    people = []
    if isinstance(data.get("people"), list):
        for item in data["people"]:
            embs = _parse_embs(item.get("embeddings", []))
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
    else:
        # 旧v1形式（1人だけ）との後方互換
        embs = _parse_embs(data.get("embeddings", []))
        if embs:
            people.append(
                {
                    "name": str(data.get("name", "いつもの人")).strip() or "いつもの人",
                    "speak_name": str(data.get("speak_name", "")).strip(),
                    "role": str(data.get("role", "owner")).strip() or "owner",
                    "embeddings": embs,
                    "centroid": _compute_centroid(embs),
                }
            )
    if not people:
        return None
    return {
        "threshold": thr,
        "people": people,
        "model": str(data.get("model", "yunet_2023mar+sface_2021dec")),
    }


def save_profile(people, threshold=DEFAULT_THRESHOLD, profile_path=DEFAULT_PROFILE):
    p = Path(profile_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(p.parent, 0o700)
    payload = {
        "model": "yunet_2023mar+sface_2021dec",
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


class LocalFaceMatcher:
    """YuNet で顔検出し、SFace 128次元コサイン類似度で登録人物（1〜複数名）を照合する。"""

    def __init__(
        self,
        yunet_path=DEFAULT_YUNET,
        sface_path=DEFAULT_SFACE,
        profile_path=DEFAULT_PROFILE,
        score_threshold=0.78,
        threshold_override=None,
    ):
        self.yunet_path = Path(yunet_path)
        self.sface_path = Path(sface_path)
        self.profile_path = Path(profile_path)
        if not self.yunet_path.exists():
            raise FileNotFoundError(f"YuNet モデルが見つかりません: {self.yunet_path}")
        if not self.sface_path.exists():
            raise FileNotFoundError(f"SFace モデルが見つかりません: {self.sface_path}")
        self.detector = cv2.FaceDetectorYN.create(
            str(self.yunet_path),
            "",
            (640, 480),
            float(score_threshold),
            0.30,
            5000,
        )
        self.recognizer = cv2.FaceRecognizerSF.create(str(self.sface_path), "")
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
            print(f"FACE PROFILE リロード失敗（旧設定を維持）: {exc}", flush=True)
            return False
        with self.lock:
            self.profile = new_prof
            self._profile_sig = sig
        if new_prof is not None:
            total = sum(len(p["embeddings"]) for p in new_prof["people"])
            print(
                f"FACE PROFILE 自動リロード: people={len(new_prof['people'])} embs={total} thr={self.threshold:.3f}",
                flush=True,
            )
        return True

    @property
    def people(self):
        return self.profile["people"] if self.profile else []

    @property
    def known_names(self):
        names = []
        for p in self.people:
            names.append(p["name"])
            if p.get("speak_name") and p["speak_name"] != p["name"]:
                names.append(p["speak_name"])
        return names

    @property
    def owner_name(self):
        for p in self.people:
            if p.get("role") == "owner":
                return p["name"]
        return self.people[0]["name"] if self.people else "いつもの人"

    @property
    def threshold(self):
        if self.threshold_override is not None:
            return self.threshold_override
        return self.profile["threshold"] if self.profile else DEFAULT_THRESHOLD

    def reload_profile(self):
        with self.lock:
            self.profile = load_profile(self.profile_path)
            self._profile_sig = self._stat_sig()

    def upsert_person(self, name, speak_name, role, feats):
        """メモリ上の特徴量リストを既存プロファイルへアトミックに追加/更新する（元画像非保存）。"""
        name = str(name).strip()
        if not name or not feats:
            raise ValueError("name と feats が必要です")
        with self.lock:
            prof = load_profile(self.profile_path)
            thr = self.threshold_override if self.threshold_override is not None else (
                prof["threshold"] if prof else DEFAULT_THRESHOLD
            )
            people = list(prof["people"]) if prof else []
            existing = next((p for p in people if p["name"] == name), None)
            if existing is not None:
                merged = (existing["embeddings"] + list(feats))[-MAX_EMBEDDINGS_PER_PERSON:]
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
                        "embeddings": list(feats),
                        "centroid": _compute_centroid(feats),
                    }
                )
                count = len(feats)
            save_profile(people, threshold=thr, profile_path=self.profile_path)
            self.profile = load_profile(self.profile_path)
            self._profile_sig = self._stat_sig()
        return len(people), count

    def _detect_locked(self, img):
        h, w = img.shape[:2]
        self.detector.setInputSize((w, h))
        _, faces = self.detector.detect(img)
        if faces is None or len(faces) == 0:
            return []
        return [f for f in faces]

    def crop_face_region(self, img, margin=2.2, max_detect_side=1600, out_size=640):
        """全身写真などで顔が小さい場合に、顔周辺を大きくクロップ＋リサイズして返す。"""
        h_orig, w_orig = img.shape[:2]
        det_img, scale = resize_for_detection(img, max_side=max_detect_side)
        with self.lock:
            faces = self._detect_locked(det_img)
            if len(faces) == 0:
                raise ValueError("クロップ前の画像から顔が検出されませんでした")
            if len(faces) > 1:
                raise ValueError(f"顔が複数（{len(faces)}人）検出されました。1人だけの画像を指定してください")
            f = faces[0]
        bx, by, bw, bh = [float(v) / scale for v in f[:4]]
        cx = bx + bw * 0.5
        cy = by + bh * 0.5
        side = max(bw, bh) * float(margin)
        x0 = max(0, int(round(cx - side * 0.5)))
        y0 = max(0, int(round(cy - side * 0.5)))
        x1 = min(w_orig, int(round(cx + side * 0.5)))
        y1 = min(h_orig, int(round(cy + side * 0.5)))
        crop = img[y0:y1, x0:x1]
        if max(crop.shape[:2]) > out_size:
            s2 = out_size / float(max(crop.shape[:2]))
            crop = cv2.resize(
                crop,
                (max(1, int(crop.shape[1] * s2)), max(1, int(crop.shape[0] * s2))),
                interpolation=cv2.INTER_AREA,
            )
        elif max(crop.shape[:2]) < 320:
            s2 = 480.0 / float(max(crop.shape[:2]))
            crop = cv2.resize(
                crop,
                (max(1, int(crop.shape[1] * s2)), max(1, int(crop.shape[0] * s2))),
                interpolation=cv2.INTER_CUBIC,
            )
        return crop, (x0, y0, x1, y1), (w_orig, h_orig)

    def extract_embedding(self, img, require_single=True, include_mirror=False, max_side=960):
        """画像からSFace特徴量ベクトル（1x128）を抽出する。"""
        proc, _ = resize_for_detection(img, max_side=max_side)
        with self.lock:
            faces = self._detect_locked(proc)
            if len(faces) == 0:
                raise ValueError("顔が検出されませんでした")
            if require_single and len(faces) > 1:
                raise ValueError(f"顔が複数（{len(faces)}人）検出されました。1人だけの画像を指定してください")
            face = max(faces, key=lambda f: float(f[2]) * float(f[3]))
            aligned = self.recognizer.alignCrop(proc, face)
            feat = self.recognizer.feature(aligned).copy()
            feats = [feat]
            if include_mirror:
                flipped = cv2.flip(aligned, 1)
                feats.append(self.recognizer.feature(flipped).copy())
            return feats, face, float(face[14]), proc.shape[:2]

    def cross_similarity(self, embs_a, embs_b):
        ca = _compute_centroid(embs_a)
        cb = _compute_centroid(embs_b)
        if ca is None or cb is None:
            return 0.0
        with self.lock:
            return float(self.recognizer.match(ca, cb, cv2.FaceRecognizerSF_FR_COSINE))

    def match_image(self, img):
        """BGR画像内の全顔を全登録人物の正規化平均ベクトル（centroid）で公平に照合する。"""
        t0 = monotonic()
        self.reload_if_changed()
        if self.profile is None:
            raise RuntimeError(f"登録プロファイルがありません: {self.profile_path}")
        proc, _ = resize_for_detection(img)
        h, w = proc.shape[:2]
        with self.lock:
            faces = self._detect_locked(proc)
            best_score = -1.0
            second_score = -1.0
            best_person = None
            best_box = None
            best_conf = 0.0
            for face in faces:
                aligned = self.recognizer.alignCrop(proc, face)
                feat = self.recognizer.feature(aligned)
                per_person = []
                for person in self.profile["people"]:
                    cent = person.get("centroid")
                    if cent is None:
                        cent = _compute_centroid(person["embeddings"])
                    sc = float(self.recognizer.match(feat, cent, cv2.FaceRecognizerSF_FR_COSINE))
                    per_person.append((sc, person))
                per_person.sort(key=lambda x: x[0], reverse=True)
                top_sc, top_p = per_person[0]
                sec_sc = per_person[1][0] if len(per_person) >= 2 else -1.0
                if top_sc > best_score:
                    best_score = top_sc
                    second_score = sec_sc
                    best_person = top_p
                    best_conf = float(face[14])
                    bx, by, bw, bh = [float(x) for x in face[:4]]
                    best_box = (bx / w, by / h, bw / w, bh / h)
        thr = self.threshold
        matched = len(faces) > 0 and best_person is not None and best_score >= thr
        name = best_person["name"] if best_person is not None else ""
        speak_name = (
            (best_person.get("speak_name") or name) if best_person is not None else ""
        )
        role = best_person.get("role", "owner") if best_person is not None else ""
        return {
            "faces": len(faces),
            "matched": matched,
            "score": best_score if len(faces) > 0 else 0.0,
            "second_score": second_score if len(faces) > 0 and second_score > -0.9 else 0.0,
            "threshold": thr,
            "det_conf": best_conf,
            "box_norm": best_box,
            "name": name if matched else "",
            "speak_name": speak_name if matched else "",
            "role": role if matched else "",
            "owner_name": name if matched else self.owner_name,
            "elapsed_ms": (monotonic() - t0) * 1000.0,
        }

    def match_jpeg_bytes(self, img_bytes):
        return self.match_image(decode_image_bytes(img_bytes))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--yunet", default=str(DEFAULT_YUNET))
    p.add_argument("--sface", default=str(DEFAULT_SFACE))
    p.add_argument("--profile", default=str(DEFAULT_PROFILE))
    p.add_argument("--threshold", type=float, default=None)
    p.add_argument("--enroll", help="登録または上書きする顔画像パス（1人だけ写った画像）")
    p.add_argument("--replace-all", action="store_true", help="既存人物をすべて消して新規登録する")
    p.add_argument("--append", help="指定した人物へ特徴量を追加する画像パス")
    p.add_argument("--remove", help="指定した名前の人物をプロファイルから削除")
    p.add_argument("--set-role", nargs=2, metavar=("NAME", "ROLE"), help="指定人物のroleを変更")
    p.add_argument("--name", default="ご主人様", help="登録時の呼び名（表示用）")
    p.add_argument("--speak-name", default="", help="音声読み上げ用の名前（省略時は --name を使用）")
    p.add_argument("--role", default="owner", help="役割（owner / guest など）")
    p.add_argument("--crop-face", action="store_true", help="顔が小さい全身写真などで顔周辺を大きくトリミングしてから特徴抽出")
    p.add_argument("--crop-margin", type=float, default=2.2, help="顔サイズに対するクロップ倍率")
    p.add_argument("--mirror", action="store_true", help="左右反転の特徴量も同時に登録")
    p.add_argument("--delete-source", action="store_true", help="登録後に元画像を即削除")
    p.add_argument("--check", help="ローカル画像で照合テスト")
    p.add_argument("--camera-check", action="store_true", help="CSIカメラで1枚撮って照合テスト（画像は保存しない）")
    p.add_argument("--list", action="store_true", help="登録プロファイルの概要と人物間類似度を表示")
    args = p.parse_args()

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
        target_name, new_role = args.set_role
        prof = load_profile(args.profile)
        if not prof:
            raise SystemExit("エラー: プロファイルがありません")
        found = False
        for person in prof["people"]:
            if person["name"] == target_name:
                person["role"] = new_role
                found = True
        if not found:
            raise SystemExit(f"エラー: {target_name} が見つかりません")
        save_profile(prof["people"], threshold=prof["threshold"], profile_path=args.profile)
        print(f"SET_ROLE=ok name={target_name} role={new_role}")
        return

    matcher = LocalFaceMatcher(
        yunet_path=args.yunet,
        sface_path=args.sface,
        profile_path=args.profile,
        threshold_override=args.threshold,
    )

    if args.list:
        prof = matcher.profile
        if not prof:
            print("PROFILE=none")
            return
        print(f"PROFILE=ok people={len(prof['people'])} threshold={prof['threshold']} model={prof['model']}")
        for person in prof["people"]:
            print(f"  - name={person['name']} role={person['role']} count={len(person['embeddings'])}")
        for i in range(len(prof["people"])):
            for j in range(i + 1, len(prof["people"])):
                pa, pb = prof["people"][i], prof["people"][j]
                sim = matcher.cross_similarity(pa["embeddings"], pb["embeddings"])
                print(f"  CROSS_SIM({pa['name']}, {pb['name']})={sim:.3f}")
        return

    if args.enroll:
        src = Path(args.enroll)
        try:
            img = load_image_file(src)
            orig_hw = img.shape[:2]
            if args.crop_face:
                img, crop_box, orig_wh = matcher.crop_face_region(img, margin=args.crop_margin)
                print(
                    f"CROP=ok orig={orig_wh[0]}x{orig_wh[1]} crop_box={crop_box} "
                    f"crop_size={img.shape[1]}x{img.shape[0]}"
                )
            feats, face, conf, det_hw = matcher.extract_embedding(
                img, require_single=True, include_mirror=args.mirror
            )
            thr = (
                args.threshold
                if args.threshold is not None
                else (matcher.profile["threshold"] if matcher.profile and not args.replace_all else DEFAULT_THRESHOLD)
            )
            entry = {
                "name": args.name,
                "speak_name": args.speak_name.strip(),
                "role": args.role,
                "embeddings": feats,
            }
            if args.replace_all or not matcher.profile:
                people = [entry]
            else:
                people = [p for p in matcher.profile["people"] if p["name"] != args.name]
                people.append(entry)
            save_profile(people, threshold=thr, profile_path=args.profile)
            matcher.reload_profile()
            print(
                f"ENROLL=ok name={args.name} role={args.role} count={len(feats)} "
                f"people={len(people)} orig={orig_hw[1]}x{orig_hw[0]} det_img={det_hw[1]}x{det_hw[0]} "
                f"det_conf={conf:.3f} box=({int(face[0])},{int(face[1])},{int(face[2])},{int(face[3])}) "
                f"threshold={thr} profile={args.profile}"
            )
            for other in people:
                if other["name"] != args.name:
                    sim = matcher.cross_similarity(feats, other["embeddings"])
                    print(f"CROSS_SIM({args.name}, {other['name']})={sim:.3f}")
        finally:
            if args.delete_source and src.exists():
                src.unlink()
                print("SOURCE_DELETED=ok")
        return

    if args.append:
        prof = matcher.profile
        if not prof:
            raise SystemExit("エラー: 先に --enroll で登録してください")
        src = Path(args.append)
        try:
            img = load_image_file(src)
            if args.crop_face:
                img, crop_box, orig_wh = matcher.crop_face_region(img, margin=args.crop_margin)
                print(
                    f"CROP=ok orig={orig_wh[0]}x{orig_wh[1]} crop_box={crop_box} "
                    f"crop_size={img.shape[1]}x{img.shape[0]}"
                )
            feats, face, conf, _ = matcher.extract_embedding(
                img, require_single=True, include_mirror=args.mirror
            )
            target = next((x for x in prof["people"] if x["name"] == args.name), None)
            if target is None:
                raise SystemExit(f"エラー: {args.name} が見つかりません")
            target["embeddings"] = (target["embeddings"] + feats)[-MAX_EMBEDDINGS_PER_PERSON:]
            thr = args.threshold if args.threshold is not None else prof["threshold"]
            save_profile(prof["people"], threshold=thr, profile_path=args.profile)
            matcher.reload_profile()
            print(
                f"APPEND=ok name={args.name} added={len(feats)} total={len(target['embeddings'])} "
                f"det_conf={conf:.3f} threshold={thr}"
            )
        finally:
            if args.delete_source and src.exists():
                src.unlink()
                print("SOURCE_DELETED=ok")
        return

    if args.check:
        res = matcher.match_image(load_image_file(args.check))
        print(
            f"CHECK faces={res['faces']} matched={res['matched']} name={res['name']} "
            f"role={res['role']} score={res['score']:.3f} second={res['second_score']:.3f} "
            f"thr={res['threshold']:.3f} det_conf={res['det_conf']:.3f} elapsed={res['elapsed_ms']:.1f}ms"
        )
        return

    if args.camera_check:
        t0 = monotonic()
        jpeg = capture_jpeg_bytes(timeout_ms=500)
        t_cap = (monotonic() - t0) * 1000.0
        res = matcher.match_jpeg_bytes(jpeg)
        print(
            f"CAM_CHECK cap={t_cap:.1f}ms infer={res['elapsed_ms']:.1f}ms "
            f"faces={res['faces']} matched={res['matched']} name={res['name']} "
            f"role={res['role']} score={res['score']:.3f} second={res['second_score']:.3f} "
            f"thr={res['threshold']:.3f} det_conf={res['det_conf']:.3f}"
        )
        return

    p.print_help()


if __name__ == "__main__":
    main()
