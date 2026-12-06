"""Thread'ler arası paylaşılan anlık durum (tek, kilitli nesne).

Test: ai_tutor klasöründeyken `python -m core.shared_state`
"""
from __future__ import annotations

import dataclasses
import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional, Tuple


class AvatarState(str, Enum):
    CALIBRATING = "CALIBRATING"
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    THINKING = "THINKING"
    SPEAKING = "SPEAKING"
    PROACTIVE = "PROACTIVE"
    PAUSED = "PAUSED"
    ERROR = "ERROR"


class Mode(str, Enum):
    SLOW = "SLOW"
    STREET = "STREET"
    EXAM = "EXAM"


@dataclass
class SharedData:
    """Kilit altında tutulan alanlar. Zaman damgaları time.monotonic() cinsindendir."""

    avatar_state: AvatarState = AvatarState.CALIBRATING
    state_since: float = 0.0
    mode: Mode = Mode.STREET
    last_event: str = "başlıyor"
    status_text: str = ""
    # Ses
    voice_level: float = 0.0      # asistanın ses genliği 0-1
    mic_level: float = 0.0        # mikrofon seviyesi 0-1
    # Görüntü skorları (0-1) ve histerezisli bayraklar
    confusion: float = 0.0
    distraction: float = 0.0
    fatigue: float = 0.0
    confusion_active: bool = False
    distraction_active: bool = False
    fatigue_active: bool = False
    face_present: bool = False
    face_absent_since: Optional[float] = None
    calibrating: bool = False
    calibration_progress: float = 0.0
    # Duygu/mimik profili (sensors/emotion_profiler.py yazar; boş = yüz yok ya da kamera kapalı)
    user_emotion: str = ""          # odakli | yorgun | kafasi_karisik | mutlu | dalgin
    emotion_confidence: float = 0.0
    emotion_note: str = ""
    # Kamera: en son kare (JPEG, yalnızca bellekte; diske yazılmaz, yalnızca kullanıcı kendini sorunca modele gider)
    latest_camera_frame: bytes = b""
    camera_frame_ts: float = 0.0
    # Hitap: config.yaml app.user_name ya da ilk açılışta öğrenilen ad
    user_name: str = ""
    awaiting_name: bool = False
    # Eylem bağlamı (actions/router.py yazar): ön plandaki pencere bir web uygulamasıysa anahtarı
    active_web_context: str = ""    # notebooklm | youtube | youtube_music | chatgpt | google_drive | github ... | ""
    foreground_title: str = ""
    # Avatar konuşma balonu metni (boş = balon yok); kalibrasyon rehberi kullanır
    bubble_text: str = ""
    # Genel
    paused: bool = False
    offline: bool = False
    camera_ok: bool = False
    mic_ok: bool = False
    current_turn: int = 0
    last_user_speech_ts: float = -1e9
    last_input_ts: float = -1e9   # son klavye/fare girdisi (boş bakma uyarısı için)
    last_proactive_ts: float = -1e9
    last_proactive_kind: str = ""
    dnd_until: float = 0.0
    avatar_rect: Optional[Tuple[int, int, int, int]] = None  # (x, y, w, h) ekran koordinatı


class SharedState:
    """SharedData üzerinde kilitli erişim sağlar."""

    def __init__(self, mode: Mode = Mode.STREET) -> None:
        self._lock = threading.RLock()
        self._d = SharedData(mode=mode, state_since=time.monotonic())

    def update(self, **kwargs: Any) -> None:
        with self._lock:
            for key, value in kwargs.items():
                if not hasattr(self._d, key):
                    raise AttributeError(f"SharedState'te '{key}' alanı yok")
                setattr(self._d, key, value)

    def get(self, name: str) -> Any:
        with self._lock:
            return getattr(self._d, name)

    def snapshot(self) -> SharedData:
        """Tüm durumun tutarlı bir kopyasını verir (çizim gibi çok okuma gereken yerler için)."""
        with self._lock:
            return dataclasses.replace(self._d)

    def set_state(self, state: AvatarState) -> bool:
        """Avatar durumunu değiştirir; gerçekten değiştiyse True döner."""
        with self._lock:
            if self._d.avatar_state == state:
                return False
            self._d.avatar_state = state
            self._d.state_since = time.monotonic()
            return True

    def bump_turn(self) -> int:
        """Yeni konuşma turu başlatır. Eski turun üretimi/çalması bu sayede iptal olur (barge-in)."""
        with self._lock:
            self._d.current_turn += 1
            return self._d.current_turn


if __name__ == "__main__":
    s = SharedState()
    assert s.set_state(AvatarState.IDLE) and not s.set_state(AvatarState.IDLE)
    t1 = s.bump_turn()
    assert s.bump_turn() == t1 + 1
    s.update(voice_level=0.5)
    assert s.snapshot().voice_level == 0.5
    try:
        s.update(yok_boyle_alan=1)
    except AttributeError:
        pass
    else:
        raise AssertionError("Bilinmeyen alan hata vermeliydi")
    print("shared_state testi geçti.")
