"""Bağımsız duygu / mimik profilleyici: yüz özelliklerinden kullanıcının anlık durum profilini çıkarır.

Girdi: MediaPipe FaceLandmarker çıktısından türetilen özellik sözlüğü (`features_from_blendshapes`):
  göz açıklığı (EAR), kaş çatıklığı ve kaş eğimi, ağız köşesi kıvrımı (gülümseme), çene açıklığı (esneme),
  baş yönelimi (yaw/pitch/roll) ve bakış yönü. Kamera görüntüsü bu modüle gelmez; yalnızca sayılar işlenir.

Çıktı (`EmotionProfile`): label, confidence (0-1), note (modele verilecek kısa Türkçe not).
  odakli | yorgun | kafasi_karisik | mutlu | dalgin   (yüz görünmüyorsa label = "")
Anlık gürültü, son birkaç saniyelik hareketli ortalama (kayan pencere) ve etiket tutma süresiyle bastırılır.
Kişisel sapma için ilk örneklerden (ya da kalibrasyondan) bir taban çizgisi alınır.

SharedState'e yazma işini çağıran (VisionWorker) yapar: `write_to_shared(shared, profile)`.

Test (kamera/mediapipe gerekmez): ai_tutor klasöründeyken `python -m sensors.emotion_profiler`
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional, Sequence, Tuple

import numpy as np

from config import EmotionCfg

LABELS = ("odakli", "yorgun", "kafasi_karisik", "mutlu", "dalgin")
FEATURE_KEYS = ("ear", "furrow", "squint", "brow_tilt", "smile", "jaw_open", "yaw", "pitch", "roll", "gaze_x", "gaze_y")

# MediaPipe FaceMesh göz çevresi noktaları: (dış köşe, üst1, üst2, iç köşe, alt2, alt1)
RIGHT_EYE = (33, 160, 158, 133, 153, 144)
LEFT_EYE = (362, 385, 387, 263, 373, 380)

NOTES = {
    "odakli": "ekrana odaklı, rahat görünüyor",
    "yorgun": "yorgun görünüyor (göz kapakları ağırlaşmış, esniyor ya da başı düşüyor)",
    "kafasi_karisik": "kafası karışık görünüyor (kaşları çatık ya da kafası yana eğik)",
    "mutlu": "keyfi yerinde, gülümsüyor",
    "dalgin": "dalgın görünüyor (bakışı uzun süredir ekran dışında)",
    "": "yüz görünmüyor",
}


def clip01(x: float) -> float:
    return 0.0 if x < 0.0 else 1.0 if x > 1.0 else x


def eye_aspect_ratio(p: Sequence[Tuple[float, float]]) -> float:
    """Klasik EAR: (|p2-p6| + |p3-p5|) / (2 |p1-p4|). Açık göz ~0.25-0.35, kapalı göz ~0."""
    d = lambda a, b: math.hypot(a[0] - b[0], a[1] - b[1])    # noqa: E731
    horizontal = d(p[0], p[3])
    return 0.0 if horizontal < 1e-9 else (d(p[1], p[5]) + d(p[2], p[4])) / (2.0 * horizontal)


def ear_from_landmarks(landmarks: Sequence, width: int, height: int) -> float:
    """İki gözün EAR ortalaması. landmarks: .x/.y (0-1 normalize) taşıyan noktalar; piksel oranı korunur."""
    vals = []
    for idx in (RIGHT_EYE, LEFT_EYE):
        vals.append(eye_aspect_ratio([(landmarks[i].x * width, landmarks[i].y * height) for i in idx]))
    return float(sum(vals) / len(vals))


def features_from_blendshapes(bs: Dict[str, float], matrix: np.ndarray, ear: Optional[float] = None) -> Dict[str, float]:
    """Blendshape + baş dönüşüm matrisinden profilleyici özellikleri. `ear` verilmezse 1 - göz kırpma kullanılır."""
    from sensors.face_analyzer import euler_from_matrix       # döngüsel içe aktarmayı önlemek için geç

    g = bs.get
    yaw, pitch, roll = euler_from_matrix(np.asarray(matrix))
    blink = (g("eyeBlinkLeft", 0) + g("eyeBlinkRight", 0)) / 2
    return {
        "ear": float(ear) if ear is not None else 1.0 - blink,
        "furrow": (g("browDownLeft", 0) + g("browDownRight", 0)) / 2,
        "squint": (g("eyeSquintLeft", 0) + g("eyeSquintRight", 0)) / 2,
        "brow_tilt": g("browInnerUp", 0) - (g("browOuterUpLeft", 0) + g("browOuterUpRight", 0)) / 2,
        "smile": (g("mouthSmileLeft", 0) + g("mouthSmileRight", 0)) / 2,
        "jaw_open": g("jawOpen", 0),
        "yaw": yaw, "pitch": pitch, "roll": roll,
        "gaze_x": (g("eyeLookInLeft", 0) + g("eyeLookOutRight", 0) - g("eyeLookOutLeft", 0) - g("eyeLookInRight", 0)) / 2,
        "gaze_y": (g("eyeLookUpLeft", 0) + g("eyeLookUpRight", 0) - g("eyeLookDownLeft", 0) - g("eyeLookDownRight", 0)) / 2,
    }


@dataclass
class EmotionProfile:
    label: str = ""                 # LABELS'ten biri; yüz yoksa ""
    confidence: float = 0.0
    note: str = NOTES[""]
    scores: Dict[str, float] = field(default_factory=dict)


class EmotionProfiler:
    AUTO_BASELINE_SAMPLES = 30      # kalibrasyon yapılmadıysa ilk ~2 sn taban çizgisi olur

    def __init__(self, cfg: EmotionCfg) -> None:
        self.cfg = cfg
        self.baseline: Optional[Dict[str, float]] = None
        self._cal: List[Dict[str, float]] = []
        self._hist: Deque[Tuple[float, Optional[Dict[str, float]]]] = deque()
        self._label = "odakli"
        self._label_since = 0.0
        self.profile = EmotionProfile(label="")

    # ---- taban çizgisi ----
    def reset(self) -> None:
        """Yeni kalibrasyon öncesi: taban çizgisini ve geçmişi sıfırlar."""
        self.baseline, self._cal = None, []
        self._hist.clear()
        self._label, self.profile = "odakli", EmotionProfile(label="")

    def add_calibration(self, features: Optional[Dict[str, float]]) -> None:
        if features is not None:
            self._cal.append(features)

    def finish_calibration(self) -> None:
        if len(self._cal) >= 5:
            self._set_baseline(self._cal)
        self._cal = []

    def _set_baseline(self, samples: Sequence[Dict[str, float]]) -> None:
        self.baseline = {k: float(np.median([s[k] for s in samples])) for k in FEATURE_KEYS}

    # ---- ana güncelleme ----
    def update(self, features: Optional[Dict[str, float]], now: float) -> EmotionProfile:
        c = self.cfg
        self._hist.append((now, features))
        while self._hist and now - self._hist[0][0] > c.long_window_seconds:
            self._hist.popleft()

        if self.baseline is None:                                  # kalibrasyonsuz: ilk örneklerden öğren
            self.add_calibration(features)
            if len(self._cal) >= self.AUTO_BASELINE_SAMPLES:
                self._set_baseline(self._cal)
                self._cal = []
            self.profile = EmotionProfile("odakli" if features else "", 0.3 if features else 0.0,
                                          NOTES["odakli" if features else ""])
            return self.profile

        short = [f for t, f in self._hist if now - t <= c.window_seconds]
        present = [f for f in short if f is not None]
        long_all = list(self._hist)
        if len(present) < max(3, 0.3 * len(short)):                 # pencerenin çoğunda yüz yok
            self._label, self._label_since = "odakli", now
            self.profile = EmotionProfile("", 0.0, NOTES[""])
            return self.profile

        scores = self._scores(present, long_all)
        label, conf = self._select(scores, now)
        self.profile = EmotionProfile(label, conf, NOTES[label], scores)
        return self.profile

    def _scores(self, present: List[Dict[str, float]], long_all: List[Tuple[float, Optional[Dict[str, float]]]]) -> Dict[str, float]:
        b = self.baseline
        assert b is not None
        mean = lambda k: float(np.mean([f[k] for f in present]))     # noqa: E731
        base_ear = max(b["ear"], 1e-3)
        ear_ratio = mean("ear") / base_ear
        perclos = float(np.mean([f["ear"] < 0.6 * base_ear for f in present]))
        heavy = clip01((1.0 - ear_ratio - 0.10) / 0.25)             # göz kapakları taban çizgisinden ne kadar düşük
        dpitch, dyaw, droll = abs(mean("pitch") - b["pitch"]), abs(mean("yaw") - b["yaw"]), abs(mean("roll") - b["roll"])

        happy = clip01((mean("smile") - b["smile"] - 0.12) / 0.30)

        droop = clip01((dpitch - 10.0) / 15.0) * (0.4 + 0.6 * heavy)
        yawn = clip01((mean("jaw_open") - b["jaw_open"] - 0.40) / 0.30) * 0.85
        tired = max(clip01((perclos - 0.10) / 0.25), 0.8 * heavy if perclos > 0.05 else 0.4 * heavy, yawn, droop)

        furrow = clip01((mean("furrow") - b["furrow"] - 0.10) / 0.30)
        squint = clip01((mean("squint") - b["squint"] - 0.12) / 0.30)
        tilt_brow = clip01((mean("brow_tilt") - b["brow_tilt"] - 0.15) / 0.30)
        head_tilt = clip01((droll - 8.0) / 12.0) * 0.7
        confused = max(0.7 * furrow + 0.3 * squint, 0.8 * tilt_brow, head_tilt)

        def off_screen(f: Dict[str, float]) -> bool:
            return (abs(f["yaw"] - b["yaw"]) > 20.0 or abs(f["pitch"] - b["pitch"]) > 18.0
                    or abs(f["gaze_x"] - b["gaze_x"]) > 0.35 or (f["gaze_y"] - b["gaze_y"]) < -0.30)

        frames = [f for _, f in long_all]
        off_frac = float(np.mean([f is None or off_screen(f) for f in frames])) if frames else 0.0
        eyes_open = clip01((ear_ratio - 0.6) / 0.3)
        dazed = clip01((off_frac - 0.5) / 0.4) * (0.5 + 0.5 * eyes_open)
        if dyaw > 25.0:                                              # uzun süre yana dönük
            dazed = max(dazed, 0.5 * clip01((dyaw - 25.0) / 15.0) * (off_frac > 0.5))

        focus = clip01(1.0 - max(happy, tired, confused, dazed)) * (0.6 + 0.4 * eyes_open)
        return {"odakli": focus, "yorgun": tired, "kafasi_karisik": confused, "mutlu": happy, "dalgin": dazed}

    def _select(self, scores: Dict[str, float], now: float) -> Tuple[str, float]:
        c = self.cfg
        order = ("yorgun", "dalgin", "kafasi_karisik", "mutlu")       # eşitlikte öncelik
        best = max(order, key=lambda k: scores[k])
        cand = best if scores[best] >= c.min_confidence else "odakli"
        cur = self._label
        if cand != cur:
            held = now - self._label_since >= c.hold_seconds
            cur_score = scores[cur]
            weak = cur != "odakli" and cur_score < c.min_confidence * 0.65
            stronger = cand != "odakli" and scores[cand] > cur_score + 0.15
            if held and (weak or stronger or cur == "odakli"):
                self._label, self._label_since = cand, now
        label = self._label
        conf = scores[label] if label != "odakli" else clip01(1.0 - max(scores[k] for k in order))
        return label, round(float(conf), 3)


def write_to_shared(shared, profile: EmotionProfile) -> None:
    """Profili SharedState'e yazar (user_emotion, emotion_confidence, emotion_note)."""
    shared.update(user_emotion=profile.label, emotion_confidence=profile.confidence, emotion_note=profile.note)


if __name__ == "__main__":
    import random

    from config import load_config
    from core.shared_state import SharedState

    random.seed(3)
    cfg = load_config().vision.emotion

    def neutral(**over: float) -> Dict[str, float]:
        f = {"ear": 0.30, "furrow": 0.05, "squint": 0.05, "brow_tilt": 0.02, "smile": 0.05, "jaw_open": 0.03,
             "yaw": 0.0, "pitch": 0.0, "roll": 0.0, "gaze_x": 0.0, "gaze_y": 0.0}
        f = {k: v + random.gauss(0, 0.005 if abs(v) < 1 else 0.5) for k, v in f.items()}
        f.update(over)
        return f

    def run(p: EmotionProfiler, seconds: float, t: float, make) -> Tuple[EmotionProfile, float]:
        prof = p.profile
        for _ in range(int(seconds * 15)):
            t += 1 / 15
            prof = p.update(make(), t)
        return prof, t

    # geometrik EAR
    open_eye = [(0, 0), (1, 1), (3, 1), (4, 0), (3, -1), (1, -1)]
    shut_eye = [(0, 0), (1, 0.05), (3, 0.05), (4, 0), (3, -0.05), (1, -0.05)]
    assert eye_aspect_ratio(open_eye) > 0.4 and eye_aspect_ratio(shut_eye) < 0.05

    # blendshape -> özellik
    feats = features_from_blendshapes({"mouthSmileLeft": 0.8, "mouthSmileRight": 0.6, "eyeBlinkLeft": 0.1}, np.eye(4))
    assert abs(feats["smile"] - 0.7) < 1e-9 and abs(feats["yaw"]) < 1e-6 and set(feats) == set(FEATURE_KEYS)

    sp = EmotionProfiler(cfg)
    t = 0.0
    for _ in range(20):                                  # kalibrasyon
        t += 1 / 15
        sp.add_calibration(neutral())
    sp.finish_calibration()
    assert sp.baseline is not None

    prof, t = run(sp, 6, t, neutral)
    assert prof.label == "odakli" and prof.confidence > 0.5, prof

    spike = neutral(smile=0.9)                           # tek karelik gülümseme etiketi değiştirmemeli
    t += 1 / 15
    assert sp.update(spike, t).label == "odakli"

    prof, t = run(sp, 8, t, lambda: neutral(smile=0.55))
    assert prof.label == "mutlu", prof
    prof, t = run(sp, 8, t, neutral)
    assert prof.label == "odakli", prof

    prof, t = run(sp, 8, t, lambda: neutral(ear=0.12 if random.random() < 0.5 else 0.28))
    assert prof.label == "yorgun", prof
    prof, t = run(sp, 8, t, neutral)
    assert prof.label == "odakli", prof

    prof, t = run(sp, 8, t, lambda: neutral(furrow=0.5, squint=0.3))
    assert prof.label == "kafasi_karisik", prof
    prof, t = run(sp, 8, t, neutral)
    assert prof.label == "odakli", prof

    prof, t = run(sp, 12, t, lambda: neutral(yaw=35.0, gaze_x=0.5))
    assert prof.label == "dalgin", prof
    prof, t = run(sp, 12, t, neutral)
    assert prof.label == "odakli", prof

    prof, t = run(sp, 6, t, lambda: None)                # yüz yok
    assert prof.label == "" and prof.confidence == 0.0

    sh = SharedState()
    write_to_shared(sh, EmotionProfile("mutlu", 0.8, NOTES["mutlu"]))
    snap = sh.snapshot()
    assert (snap.user_emotion, snap.emotion_confidence) == ("mutlu", 0.8) and snap.emotion_note
    print("emotion_profiler testi geçti.")
