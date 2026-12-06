"""Yüz analizi: MediaPipe Tasks FaceLandmarker + kişisel kalibrasyon + z-skor tabanlı bileşik skorlar.

Yapı:
  SignalProcessor : saf matematik (mediapipe/OpenCV gerektirmez) -> kalibrasyon, EMA, histerezis, skorlar.
  FaceAnalyzer    : kareyi FaceLandmarker'a verir, ham sinyalleri çıkarır, SignalProcessor'a besler.

MediaPipe API notu: `mp.solutions.face_mesh` yerine belgelenmiş Tasks API kullanılır
(FaceLandmarker, RunningMode.VIDEO, output_face_blendshapes, output_facial_transformation_matrixes).
Kamera kareleri diske yazılmaz, ağa gönderilmez; yalnızca sayısal skorlar üretilir.

Test (kamera/mediapipe gerekmez): ai_tutor klasöründeyken `python -m sensors.face_analyzer`
"""
from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Deque, Dict, List, Optional, Tuple

import numpy as np

from config import VisionCfg
from sensors.emotion_profiler import ear_from_landmarks, features_from_blendshapes
from utils.logger import get_logger

log = get_logger("face")

MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task"
)
RAW_KEYS = ("brow_down", "brow_up", "squint", "blink", "yaw", "pitch", "roll", "gaze_x", "gaze_y", "depth")


def clip01(x: float) -> float:
    return 0.0 if x < 0.0 else 1.0 if x > 1.0 else x


class Hysteresis:
    """Girme eşiği > çıkma eşiği; ayrıca girmek için eşik üstünde ardışık `min_frames` kare gerekir.
    Böylece tek karelik sıçramalar durumu değiştirmez."""

    def __init__(self, enter: float, exit_: float, min_frames: int = 1) -> None:
        self.enter, self.exit, self.min_frames = enter, exit_, min_frames
        self.active = False
        self._above = 0

    def update(self, value: float) -> bool:
        if self.active:
            if value < self.exit:
                self.active = False
                self._above = 0
        elif value > self.enter:
            self._above += 1
            if self._above >= self.min_frames:
                self.active = True
        else:
            self._above = 0
        return self.active


@dataclass
class FaceSignals:
    face_present: bool = False
    confusion: float = 0.0
    distraction: float = 0.0
    fatigue: float = 0.0
    confusion_active: bool = False
    distraction_active: bool = False
    fatigue_active: bool = False
    calibrating: bool = False
    calibration_progress: float = 0.0
    cal_done: Optional[bool] = None       # kalibrasyon bu karede bittiyse True/False
    blink_rate: float = 0.0
    z: Dict[str, float] = field(default_factory=dict)


class SignalProcessor:
    """Ham sinyal sözlüğü -> yumuşatılmış, kalibrasyona göre normalize edilmiş skorlar."""

    def __init__(self, cfg: VisionCfg) -> None:
        self.cfg = cfg
        self.baseline: Optional[Dict[str, Tuple[float, float]]] = None
        self._cal_start: Optional[float] = None
        self._cal_samples: Dict[str, List[float]] = {k: [] for k in RAW_KEYS}
        self._cal_n = 0
        self._ema: Dict[str, float] = {}
        c, d, f = cfg.confusion, cfg.distraction, cfg.fatigue
        self._h_conf = Hysteresis(c.enter, c.exit, min_frames=3)
        self._h_dist = Hysteresis(d.enter, d.exit)   # zaten yavaş EMA'lı
        self._h_fat = Hysteresis(f.enter, f.exit, min_frames=3)
        self._away_ema = 0.0
        self._last_t: Optional[float] = None
        # yorgunluk durumu
        self._eye_closed = False
        self._closed_since = 0.0
        self._long_counted = False
        self._blinks: Deque[float] = deque()
        self._long_closures: Deque[float] = deque()
        self._face_seen_since: Optional[float] = None

    # ---- kalibrasyon ----
    @property
    def calibrating(self) -> bool:
        return self._cal_start is not None

    def start_calibration(self, now: float) -> None:
        self._cal_start = now
        self._cal_samples = {k: [] for k in RAW_KEYS}
        self._cal_n = 0
        self._ema.clear()
        self._away_ema = 0.0
        self._blinks.clear()
        self._long_closures.clear()
        self._face_seen_since = None
        log.info("Kalibrasyon başladı (%.0f sn). Lütfen nötr bir yüz ifadesiyle ekrana bak.", self.cfg.calibration_seconds)

    def cancel_calibration(self) -> None:
        self._cal_start = None

    def _floor(self, key: str) -> float:
        c = self.cfg
        if key in ("yaw", "pitch", "roll"):
            return c.min_std_angle
        if key in ("gaze_x", "gaze_y"):
            return c.min_std_gaze
        if key == "depth":
            return c.min_std_depth
        return c.min_std_blend

    def _finish_calibration(self, ok: bool) -> None:
        base: Dict[str, Tuple[float, float]] = {}
        for key in RAW_KEYS:
            vals = self._cal_samples[key]
            if ok and len(vals) >= 2:
                arr = np.asarray(vals, dtype=np.float64)
                base[key] = (float(arr.mean()), max(float(arr.std()), self._floor(key)))
            else:
                base[key] = (0.0, self._floor(key))
        self.baseline = base
        self._cal_start = None
        log.info("Kalibrasyon bitti (%s, %d örnek).", "başarılı" if ok else "varsayılan değerlerle", self._cal_n)

    # ---- ana güncelleme ----
    def update(self, raw: Optional[Dict[str, float]], now: float) -> FaceSignals:
        out = FaceSignals(face_present=raw is not None)
        dt = 0.0 if self._last_t is None else max(0.0, min(now - self._last_t, 1.0))
        self._last_t = now

        if self._cal_start is not None:
            return self._update_calibration(raw, now, out)
        if self.baseline is None:
            return out  # kalibrasyon hiç başlamadı

        if raw is not None:
            if self._face_seen_since is None:
                self._face_seen_since = now
            a = self.cfg.ema_alpha
            for key, value in raw.items():
                prev = self._ema.get(key)
                self._ema[key] = value if prev is None else a * value + (1 - a) * prev
        else:
            self._face_seen_since = None

        z = self._zscores() if raw is not None and self._ema else {}
        out.z = z

        # --- kafa karışıklığı ---
        confusion = 0.0
        if raw is not None and z:
            c = self.cfg.confusion

            def comp(zv: float) -> float:
                return clip01((zv - c.z_dead) / (c.z_full - c.z_dead))

            parts = (
                (c.w_brow_down, comp(z["brow_down"])),
                (c.w_squint, comp(z["squint"])),
                (c.w_brow_up, comp(z["brow_up"])),
                (c.w_lean, comp(abs(z["depth"]))),
            )
            wsum = sum(w for w, _ in parts) or 1.0
            confusion = sum(w * v for w, v in parts) / wsum
        out.confusion = confusion
        out.confusion_active = self._h_conf.update(confusion)

        # --- dikkat dağınıklığı: ekrandan uzakta olma oranının zaman sabitli ortalaması ---
        d = self.cfg.distraction
        away = True  # yüz yoksa da "uzakta" sayılır
        if raw is not None and z:
            head_away = abs(z["yaw"]) > d.head_away_z or abs(z["pitch"]) > d.head_away_z
            gaze_away = abs(z["gaze_x"]) > d.gaze_away_z or abs(z["gaze_y"]) > d.gaze_away_z
            away = head_away or gaze_away
        k = 1.0 - math.exp(-dt / max(d.tau_seconds, 0.1)) if dt > 0 else 0.0
        self._away_ema += k * ((1.0 if away else 0.0) - self._away_ema)
        out.distraction = self._away_ema
        out.distraction_active = self._h_dist.update(self._away_ema)

        # --- yorgunluk ---
        out.fatigue, out.blink_rate = self._fatigue(raw, now)
        out.fatigue_active = self._h_fat.update(out.fatigue)
        return out

    def _update_calibration(self, raw: Optional[Dict[str, float]], now: float, out: FaceSignals) -> FaceSignals:
        assert self._cal_start is not None
        out.calibrating = True
        if raw is not None:
            for key in RAW_KEYS:
                self._cal_samples[key].append(raw[key])
            self._cal_n += 1
        elapsed = now - self._cal_start
        secs = self.cfg.calibration_seconds
        out.calibration_progress = clip01(elapsed / secs)
        enough = self._cal_n >= self.cfg.min_calibration_samples
        if elapsed >= secs and enough:
            self._finish_calibration(True)
            out.calibrating, out.cal_done, out.calibration_progress = False, True, 1.0
        elif elapsed >= secs * 4:  # yüz hiç bulunamadı: varsayılanlarla devam et
            self._finish_calibration(False)
            out.calibrating, out.cal_done = False, False
        return out

    def _zscores(self) -> Dict[str, float]:
        assert self.baseline is not None
        z = {}
        for key in RAW_KEYS:
            mean, std = self.baseline[key]
            z[key] = (self._ema.get(key, mean) - mean) / std
        return z

    def _fatigue(self, raw: Optional[Dict[str, float]], now: float) -> Tuple[float, float]:
        f = self.cfg.fatigue
        if raw is not None:
            blink = raw["blink"]
            if not self._eye_closed and blink > f.blink_closed:
                self._eye_closed, self._closed_since, self._long_counted = True, now, False
            elif self._eye_closed:
                if blink < f.blink_open:
                    self._eye_closed = False
                    self._blinks.append(now)
                elif not self._long_counted and now - self._closed_since >= f.long_closure_seconds:
                    self._long_counted = True
                    self._long_closures.append(now)
        while self._blinks and now - self._blinks[0] > f.window_seconds:
            self._blinks.popleft()
        while self._long_closures and now - self._long_closures[0] > f.long_window_seconds:
            self._long_closures.popleft()

        observed = 0.0 if self._face_seen_since is None else now - self._face_seen_since
        rate = 0.0
        rate_comp = 0.0
        if observed >= f.min_window_seconds:
            window = min(observed, f.window_seconds)
            rate = len(self._blinks) * 60.0 / window
            rate_comp = clip01((rate - f.rate_normal) / (f.rate_high - f.rate_normal))
        long_comp = clip01(len(self._long_closures) / max(1, f.long_full_count))
        wsum = (f.w_rate + f.w_long) or 1.0
        return (f.w_rate * rate_comp + f.w_long * long_comp) / wsum, rate


def ensure_model(models_dir: Path) -> Path:
    """face_landmarker.task dosyası yoksa ilk çalıştırmada indirir (models/ altında önbelleğe alınır)."""
    path = models_dir / "face_landmarker.task"
    if path.exists() and path.stat().st_size > 1_000_000:
        return path
    import httpx

    models_dir.mkdir(parents=True, exist_ok=True)
    log.info("Yüz modeli indiriliyor (yalnızca ilk çalıştırmada, ~4 MB)...")
    tmp = path.with_suffix(".part")
    with httpx.stream("GET", MODEL_URL, timeout=60.0, follow_redirects=True) as resp:
        resp.raise_for_status()
        with open(tmp, "wb") as fh:
            for chunk in resp.iter_bytes():
                fh.write(chunk)
    tmp.replace(path)
    return path


def euler_from_matrix(m: np.ndarray) -> Tuple[float, float, float]:
    """4x4 dönüşüm matrisinden (yaw, pitch, roll) derece. İşaret/eksen kuralı sabit olduğundan,
    kalibrasyon tabanından sapma (z-skoru) hesabında yön önemli değildir."""
    r = np.array(m[:3, :3], dtype=np.float64)
    scale = np.linalg.norm(r, axis=0)
    scale[scale == 0] = 1.0
    r = r / scale
    sy = math.hypot(r[0, 0], r[1, 0])
    pitch = math.degrees(math.atan2(r[2, 1], r[2, 2]))
    yaw = math.degrees(math.atan2(-r[2, 0], sy))
    roll = math.degrees(math.atan2(r[1, 0], r[0, 0]))
    return yaw, pitch, roll


def raw_from_blendshapes(bs: Dict[str, float], matrix: np.ndarray) -> Dict[str, float]:
    g = bs.get
    yaw, pitch, roll = euler_from_matrix(matrix)
    gaze_x = (g("eyeLookInLeft", 0) + g("eyeLookOutRight", 0) - g("eyeLookOutLeft", 0) - g("eyeLookInRight", 0)) / 2
    gaze_y = (g("eyeLookUpLeft", 0) + g("eyeLookUpRight", 0) - g("eyeLookDownLeft", 0) - g("eyeLookDownRight", 0)) / 2
    return {
        "brow_down": (g("browDownLeft", 0) + g("browDownRight", 0)) / 2,
        "brow_up": (g("browInnerUp", 0) + g("browOuterUpLeft", 0) + g("browOuterUpRight", 0)) / 3,
        "squint": (g("eyeSquintLeft", 0) + g("eyeSquintRight", 0)) / 2,
        "blink": (g("eyeBlinkLeft", 0) + g("eyeBlinkRight", 0)) / 2,
        "yaw": yaw, "pitch": pitch, "roll": roll,
        "gaze_x": gaze_x, "gaze_y": gaze_y,
        "depth": float(matrix[2, 3]),  # kafanın kameraya uzaklığı (cm); yaklaşma/uzaklaşma göstergesi
    }


class FaceAnalyzer:
    def __init__(self, cfg: VisionCfg, models_dir: Path) -> None:
        import mediapipe as mp
        from mediapipe.tasks import python as mp_python
        from mediapipe.tasks.python import vision as mp_vision

        self._mp = mp
        self.processor = SignalProcessor(cfg)
        model_path = ensure_model(models_dir)
        options = mp_vision.FaceLandmarkerOptions(
            base_options=mp_python.BaseOptions(model_asset_path=str(model_path)),
            running_mode=mp_vision.RunningMode.VIDEO,
            num_faces=1,
            output_face_blendshapes=True,
            output_facial_transformation_matrixes=True,
        )
        self._landmarker = mp_vision.FaceLandmarker.create_from_options(options)
        self._last_ts = -1
        self.last_landmarks: Optional[List[Tuple[float, float]]] = None
        self.last_features: Optional[Dict[str, float]] = None   # sensors.emotion_profiler için özellikler (son kare)

    def start_calibration(self, now: Optional[float] = None) -> None:
        self.processor.start_calibration(time.monotonic() if now is None else now)

    def analyze(self, bgr: np.ndarray, now: float, want_landmarks: bool = False) -> FaceSignals:
        import cv2

        rgb = np.ascontiguousarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
        ts = max(int(now * 1000), self._last_ts + 1)  # VIDEO modu: zaman damgası artan olmalı
        self._last_ts = ts
        result = self._landmarker.detect_for_video(image, ts)

        raw = None
        self.last_landmarks = None
        self.last_features = None
        if result.face_blendshapes and result.facial_transformation_matrixes:
            bs = {c.category_name: float(c.score) for c in result.face_blendshapes[0]}
            matrix = np.asarray(result.facial_transformation_matrixes[0])
            raw = raw_from_blendshapes(bs, matrix)
            ear = None
            if result.face_landmarks:
                try:
                    ear = ear_from_landmarks(result.face_landmarks[0], bgr.shape[1], bgr.shape[0])
                except Exception:
                    ear = None
            self.last_features = features_from_blendshapes(bs, matrix, ear)
            if want_landmarks and result.face_landmarks:
                self.last_landmarks = [(p.x, p.y) for p in result.face_landmarks[0]]
        return self.processor.update(raw, now)

    def close(self) -> None:
        try:
            self._landmarker.close()
        except Exception:
            pass


if __name__ == "__main__":
    # SignalProcessor'ı sentetik verilerle sına (kamera ve mediapipe gerekmez).
    import random

    from config import load_config

    random.seed(1)
    cfg = load_config().vision

    def neutral() -> Dict[str, float]:
        return {
            "brow_down": 0.05 + random.gauss(0, 0.01), "brow_up": 0.05 + random.gauss(0, 0.01),
            "squint": 0.05 + random.gauss(0, 0.01), "blink": 0.08 + random.gauss(0, 0.01),
            "yaw": random.gauss(0, 1.0), "pitch": random.gauss(0, 1.0), "roll": random.gauss(0, 1.0),
            "gaze_x": random.gauss(0, 0.02), "gaze_y": random.gauss(0, 0.02), "depth": -50 + random.gauss(0, 0.3),
        }

    sp = SignalProcessor(cfg)
    t = 0.0
    sp.start_calibration(t)
    done = None
    while done is None:
        t += 1 / 15
        s = sp.update(neutral(), t)
        assert s.calibrating or s.cal_done
        done = s.cal_done
    assert done is True and sp.baseline is not None

    # Nötr yüz: skorlar düşük kalmalı
    for _ in range(60):
        t += 1 / 15
        s = sp.update(neutral(), t)
    assert s.confusion < 0.2 and not s.confusion_active, s.confusion

    # Tek karelik sıçrama durumu değiştirmemeli
    spike = neutral(); spike["brow_down"] = 0.6; spike["squint"] = 0.6
    t += 1 / 15
    s = sp.update(spike, t)
    assert not s.confusion_active

    # Kalıcı kaş çatma/göz kısma: aktif olmalı; geçince histerezisle kapanmalı
    for _ in range(40):
        t += 1 / 15
        frown = neutral(); frown["brow_down"] = 0.5; frown["squint"] = 0.45; frown["brow_up"] = 0.4
        s = sp.update(frown, t)
    assert s.confusion_active and s.confusion > 0.55, s.confusion
    for _ in range(60):
        t += 1 / 15
        s = sp.update(neutral(), t)
    assert not s.confusion_active

    # Yüz kaybı: dikkat dağınıklığı zamanla yükselir
    for _ in range(15 * 12):
        t += 1 / 15
        s = sp.update(None, t)
    assert s.distraction_active and not s.face_present

    # Sık göz kırpma + uzun kapanma: yorgunluk yükselir
    for i in range(15 * 90):
        t += 1 / 15
        r = neutral()
        phase = (i % 15)  # saniyede ~1 kırpma, her 5. saniyede uzun kapanma
        r["blink"] = 0.9 if phase < 2 or (i % 75 < 10) else 0.05
        s = sp.update(r, t)
    assert s.fatigue_active, (s.fatigue, s.blink_rate)

    # Euler açıları: birim matris = 0 derece
    assert all(abs(a) < 1e-6 for a in euler_from_matrix(np.eye(4)))
    print("face_analyzer testi geçti.")
