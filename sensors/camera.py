"""Kamera yakalama (OpenCV) ve VisionWorker (kamera + MediaPipe analizi).

Gizlilik: kareler hiçbir zaman diske yazılmaz. Analiz yalnızca sayısal skorlar üretir. En son kare yalnızca BELLEKTE
(SharedState.latest_camera_frame, JPEG) tutulur ve ağa YALNIZCA kullanıcı kendini/odasını sorarsa ("beni görüyor
musun", "elimdeki ne") BrainWorker tarafından görüntü modeline gönderilir.
Kamera açılamazsa/koparsa uygulama çökmez: görüş özellikleri kapanır, sesli mod sürer; periyodik yeniden denenir.

Test: ai_tutor klasöründeyken `python -m sensors.camera`
"""
from __future__ import annotations

import math
import sys
import threading
import time
from typing import Optional

import numpy as np

from config import CameraCfg, Config
from core.events import (
    CalibrationDone, CalibrationStarted, DeviceStatus, EventBus, HotkeyEvent, SpeakRequest, TurnFinished,
)
from core.shared_state import SharedState
from core.worker import Worker
from sensors.emotion_profiler import EmotionProfiler, write_to_shared

CAL_INTRO = ("Merhaba, seni tanıyabilmem ve odak durumunu analiz edebilmem için {n} saniye kameraya doğal bir "
             "şekilde bakar mısın?")
CAL_INTRO_BUBBLE = "Kameraya {n} saniye doğal bir şekilde bakar mısın?"
CAL_DONE = "Tamamdır, hazırım!"
CAL_DONE_NO_FACE = "Yüzünü net göremedim, varsayılan ayarlarla devam ediyorum."
INTRO_MAX_WAIT = 20.0        # rehber cümlesi bitmezse (TTS sorunu vb.) en fazla bu kadar beklenir


def countdown_text(progress: float, seconds: int) -> str:
    """'Yüz taranıyor: 5... 4... 3...' (kalan saniyeye kadar olan sayılar)."""
    remaining = max(1, min(seconds, math.ceil(seconds * (1.0 - progress) - 1e-9)))
    return "Yüz taranıyor: " + " ".join(f"{i}..." for i in range(seconds, remaining - 1, -1))


class Camera:
    def __init__(self, cfg: CameraCfg) -> None:
        self.cfg = cfg
        self._cap = None

    @property
    def is_open(self) -> bool:
        return self._cap is not None

    def open(self) -> bool:
        import cv2

        self.release()
        # Windows'ta CAP_DSHOW hem açılışı hızlandırır hem de MSMF takılmalarını önler.
        backend = cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_ANY
        cap = cv2.VideoCapture(self.cfg.index, backend)
        if not cap.isOpened():
            cap.release()
            return False
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.cfg.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.cfg.height)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        ok, frame = cap.read()
        if not ok or frame is None:
            cap.release()
            return False
        self._cap = cap
        return True

    def read(self) -> Optional[np.ndarray]:
        if self._cap is None:
            return None
        try:
            ok, frame = self._cap.read()
        except Exception:
            return None
        return frame if ok and frame is not None else None

    def release(self) -> None:
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None


class VisionWorker(Worker):
    def __init__(self, cfg: Config, bus: EventBus, shared: SharedState, stop_event: threading.Event,
                 debug: bool = False) -> None:
        super().__init__("VisionWorker", stop_event, bus)
        self.cfg = cfg
        self.shared = shared
        self.debug = debug
        self.camera = Camera(cfg.camera)
        self.analyzer = None
        self._debug_window = False
        self.profiler = EmotionProfiler(cfg.vision.emotion)
        self._intro_turn: Optional[int] = None       # rehber cümlesinin tur numarası (bitmesi beklenir)
        self._intro_deadline = 0.0
        self._cal_text = ""
        self._bubble_clear_at = 0.0
        self._last_jpeg = 0.0

    def setup(self) -> None:
        self.camera = Camera(self.cfg.camera)

    def _no_camera(self, detail: str) -> None:
        self.shared.update(
            camera_ok=False, face_present=False, face_absent_since=None, confusion=0.0, distraction=0.0,
            fatigue=0.0, confusion_active=False, distraction_active=False, fatigue_active=False,
            user_emotion="", emotion_confidence=0.0, emotion_note="", bubble_text="",
            latest_camera_frame=b"", camera_frame_ts=0.0,
        )
        self.bus.publish(DeviceStatus("camera", False, detail))

    # ------------------------------------------------------------------ sesli/görsel kalibrasyon rehberi
    def _say(self, text: str) -> int:
        turn = self.shared.bump_turn()
        self.bus.publish(SpeakRequest(text, turn, rate_pct=self.cfg.tts.rate_pct))
        self.bus.publish(SpeakRequest("", turn, is_last=True))
        return turn

    def _cal_seconds(self) -> int:
        return max(1, int(round(self.cfg.vision.calibration_seconds)))

    def _start_intro(self) -> None:
        """Kalibrasyondan hemen önce kullanıcıyı sesli ve balonla uyarır; cümle bitince kalibrasyon başlar."""
        n = self._cal_seconds()
        self.shared.update(calibrating=True, bubble_text=CAL_INTRO_BUBBLE.format(n=n))
        self._intro_turn = self._say(CAL_INTRO.format(n=n))
        self._intro_deadline = time.monotonic() + INTRO_MAX_WAIT

    def _begin_calibration(self) -> None:
        self._intro_turn = None
        self._cal_text = ""
        self.profiler.reset()
        self.analyzer.start_calibration()
        self.bus.publish(CalibrationStarted())

    def _finish_guide(self, ok: bool, now: float) -> None:
        self.profiler.finish_calibration()
        self.bus.publish(CalibrationDone(ok=ok))
        text = CAL_DONE if ok else CAL_DONE_NO_FACE
        self._say(text)
        self._cal_text = ""
        self.shared.update(bubble_text=text)
        self._bubble_clear_at = now + 3.0

    def work(self) -> None:
        q = self.bus.subscribe("vision", HotkeyEvent, TurnFinished)
        if not self.cfg.camera.enabled:
            self.log.info("Kamera config'te kapalı; yalnızca sesli mod.")
            self._no_camera("devre dışı")
            self.bus.publish(CalibrationDone(ok=False))
            return
        try:
            from sensors.face_analyzer import FaceAnalyzer

            self.analyzer = FaceAnalyzer(self.cfg.vision, self.cfg.models_dir)
        except Exception as exc:
            # Model indirilemedi / mediapipe yok: görüş kapanır, uygulama çalışmaya devam eder.
            self.log.error("Yüz analizi başlatılamadı (%s). Görüş özellikleri kapatıldı.", exc)
            self._no_camera("yüz analizi yok")
            self.bus.publish(CalibrationDone(ok=False))
            return

        period = 1.0 / self.cfg.camera.fps
        next_t = time.monotonic()
        last_open_try = 0.0
        fail_reads = 0
        announced_ok: Optional[bool] = None
        first_attempt = True

        while not self.stop_event.is_set():
            # --- kısayollar ---
            try:
                while True:
                    ev = q.get_nowait()
                    if isinstance(ev, HotkeyEvent) and ev.name == "recalibrate" and self.camera.is_open:
                        self._begin_calibration()
                    elif isinstance(ev, TurnFinished) and ev.turn_id == self._intro_turn:
                        self._begin_calibration()           # rehber cümlesi bitti: sayım başlasın
            except Exception:
                pass

            now = time.monotonic()
            if self._intro_turn is not None and (now > self._intro_deadline
                                                 or self.shared.get("current_turn") != self._intro_turn):
                self._begin_calibration()                    # süre doldu ya da kullanıcı araya girdi
            if self._bubble_clear_at and now >= self._bubble_clear_at:
                self._bubble_clear_at = 0.0
                self.shared.update(bubble_text="")
            if self.shared.get("paused"):
                self.camera.release()
                announced_ok = None
                self.stop_event.wait(0.2)
                next_t = time.monotonic()
                continue

            # --- kamera aç / yeniden dene ---
            if not self.camera.is_open:
                if first_attempt or now - last_open_try >= self.cfg.camera.retry_seconds:
                    last_open_try = now
                    if self.camera.open():
                        self.log.info("Kamera açıldı.")
                        fail_reads = 0
                        announced_ok = True
                        self.shared.update(camera_ok=True)
                        self.bus.publish(DeviceStatus("camera", True))
                        if self.analyzer.processor.baseline is None or first_attempt:
                            if first_attempt:
                                self._start_intro()          # açılışta: önce sesli uyarı, sonra kalibrasyon
                            else:
                                self._begin_calibration()
                    else:
                        if announced_ok is not False:
                            self.log.warning("Kamera açılamadı; görüş kapalı, sesli mod sürüyor. %d sn'de bir denenecek.",
                                             int(self.cfg.camera.retry_seconds))
                            self._no_camera("açılamadı")
                            announced_ok = False
                        if first_attempt:
                            self.analyzer.processor.cancel_calibration()
                            self.bus.publish(CalibrationDone(ok=False))
                    first_attempt = False
                if not self.camera.is_open:
                    self.stop_event.wait(0.5)
                    continue

            frame = self.camera.read()
            if frame is None:
                fail_reads += 1
                if fail_reads >= 5:
                    self.log.warning("Kamera görüntüsü alınamıyor (fiş çekilmiş olabilir); görüş kapatıldı.")
                    self.camera.release()
                    self._no_camera("bağlantı koptu")
                    announced_ok = False
                    last_open_try = now
                self.stop_event.wait(0.1)
                continue
            fail_reads = 0
            if now - self._last_jpeg >= 0.5:                 # en son kareyi hazır tut (yılda iki kez değil, yarım sn'de bir)
                self._last_jpeg = now
                self._store_latest_frame(frame, now)

            sig = self.analyzer.analyze(frame, now, want_landmarks=self.debug)
            absent = self.shared.get("face_absent_since")
            if sig.face_present:
                absent = None
            elif absent is None:
                absent = now
            self.shared.update(
                face_present=sig.face_present, face_absent_since=absent,
                confusion=sig.confusion, distraction=sig.distraction, fatigue=sig.fatigue,
                confusion_active=sig.confusion_active, distraction_active=sig.distraction_active,
                fatigue_active=sig.fatigue_active, calibrating=sig.calibrating,
                calibration_progress=sig.calibration_progress,
            )
            feats = self.analyzer.last_features
            if sig.calibrating:
                self.profiler.add_calibration(feats)
                text = countdown_text(sig.calibration_progress, self._cal_seconds())
                if text != self._cal_text:
                    self._cal_text = text
                    self.shared.update(bubble_text=text)
            elif sig.cal_done is None and self._intro_turn is None:
                write_to_shared(self.shared, self.profiler.update(feats, now))   # duygu/mimik profili
            if sig.cal_done is not None:
                self._finish_guide(sig.cal_done, now)
            if self.debug:
                self._show_debug(frame, sig)

            next_t += period
            delay = next_t - time.monotonic()
            if delay > 0:
                self.stop_event.wait(delay)
            else:
                next_t = time.monotonic()  # geride kaldıysak biriktirme

    def _store_latest_frame(self, frame: np.ndarray, now: float) -> None:
        try:
            import cv2

            ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
            if ok:
                self.shared.update(latest_camera_frame=buf.tobytes(), camera_frame_ts=now)
        except Exception:
            pass

    def _show_debug(self, frame: np.ndarray, sig) -> None:
        """--debug: yer işaretleri ve canlı skorlar (yalnızca yerel pencere; hiçbir yere kaydedilmez)."""
        import cv2

        img = frame.copy()
        h, w = img.shape[:2]
        if self.analyzer.last_landmarks:
            for x, y in self.analyzer.last_landmarks[::3]:
                cv2.circle(img, (int(x * w), int(y * h)), 1, (0, 255, 0), -1)
        lines = [
            f"Kafa karisikligi: {sig.confusion:.2f} {'*' if sig.confusion_active else ''}",
            f"Dikkat dagilma  : {sig.distraction:.2f} {'*' if sig.distraction_active else ''}",
            f"Yorgunluk       : {sig.fatigue:.2f} {'*' if sig.fatigue_active else ''} (kirpma/dk {sig.blink_rate:.0f})",
            "KALIBRASYON %d%%" % int(sig.calibration_progress * 100) if sig.calibrating else "",
        ]
        if sig.z:
            lines.append("z: " + " ".join(f"{k}={v:+.1f}" for k, v in sig.z.items() if k in ("brow_down", "squint", "yaw", "pitch")))
        if not sig.face_present:
            lines.append("YUZ YOK")
        for i, text in enumerate(l for l in lines if l):
            cv2.putText(img, text, (8, 20 + 20 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1, cv2.LINE_AA)
        cv2.imshow("Hoca - debug (kapatmak icin ana uygulamayi kapat)", img)
        cv2.waitKey(1)
        self._debug_window = True

    def cleanup(self) -> None:
        self.camera.release()
        if self.analyzer is not None:
            self.analyzer.close()
            self.analyzer = None
        if self._debug_window:
            try:
                import cv2

                cv2.destroyAllWindows()
            except Exception:
                pass
            self._debug_window = False


if __name__ == "__main__":
    # Bağımsız test: kamerayı aç, 5 kare oku, boyutu yazdır (kare kaydedilmez).
    from config import load_config

    cam = Camera(load_config().camera)
    try:
        if not cam.open():
            print("Kamera açılamadı (bu bir hata değil; uygulama bu durumda sesli modda çalışır).")
        else:
            shapes = {cam.read().shape for _ in range(5) if cam.is_open}
            print("Kamera çalışıyor, kare boyutu:", shapes)
    finally:
        cam.release()
