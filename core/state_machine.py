"""Durum motoru: olaylardan avatar durumunu türetir ve proaktif tetikleyicileri (kafa karışıklığı,
odak kaybı, yorgunluk) koruma kurallarıyla birlikte yönetir.

Durumlar: CALIBRATING -> IDLE <-> LISTENING -> THINKING -> SPEAKING -> IDLE, ayrıca PROACTIVE, PAUSED, ERROR.

Test: ai_tutor klasöründeyken `python -m core.state_machine`
"""
from __future__ import annotations

import math
import queue
import threading
import time
from typing import Dict, Optional

from config import ProactiveCfg, VisionCfg
from core.events import (
    CalibrationDone, CalibrationStarted, DeviceStatus, DoNotDisturb, ErrorEvent, EventBus, HotkeyEvent,
    NetworkRestored, PlaybackStarted, ProactiveFeedback, ProactiveTrigger, SpeechStarted, StopSpeaking,
    TurnFinished, UtteranceReady,
)
from core.shared_state import AvatarState, Mode, SharedData, SharedState
from core.worker import Worker

FLOWS = ("confusion", "idle", "distraction", "fatigue")  # öncelik sırası
PROACTIVE_LABELS = {"confusion": "takıldın mı?", "idle": "dalıp gittin mi?", "distraction": "buradayım",
                    "fatigue": "mola zamanı?"}


class ProactiveManager:
    """Proaktif akışların tetikleme kararı (saf mantık; thread içermez, kolay test edilir)."""

    def __init__(self, cfg: ProactiveCfg, vision: VisionCfg) -> None:
        self.cfg = cfg
        self.ignore_absent = vision.distraction.ignore_absent_seconds
        self.hold: Dict[str, float] = {
            "confusion": cfg.confusion_seconds,
            "distraction": cfg.distraction_seconds,
            "fatigue": cfg.fatigue_seconds,
            "idle": cfg.idle_seconds,
        }
        self.base_cooldown: Dict[str, float] = {
            "confusion": cfg.confusion_cooldown,
            "distraction": cfg.distraction_cooldown,
            "fatigue": cfg.fatigue_cooldown,
            "idle": cfg.idle_cooldown,
        }
        self.cooldown = dict(self.base_cooldown)
        self.since: Dict[str, Optional[float]] = {k: None for k in FLOWS}
        self.last_fired: Dict[str, float] = {k: -math.inf for k in FLOWS}
        self.last_any = -math.inf
        self.last_kind: Optional[str] = None

    def tick(self, snap: SharedData, now: float) -> Optional[str]:
        """Tetiklenmesi gereken akışın adını döndürür (yoksa None)."""
        absent_long = snap.face_absent_since is not None and now - snap.face_absent_since > self.ignore_absent
        active = {
            "confusion": snap.confusion_active and snap.face_present,
            "distraction": snap.distraction_active and not absent_long,
            "fatigue": snap.fatigue_active and snap.face_present,
            # Boş bakma: yüz ekranda, dikkat ekranda (odak kaybı değil) ama klavye/fare kullanılmıyor
            "idle": snap.face_present and not snap.distraction_active and self.cfg.idle_seconds > 0,
        }
        # Süre sayaçları koruma kurallarından bağımsız işler (kesintisiz süre ölçülür)
        for kind in FLOWS:
            if active[kind]:
                if self.since[kind] is None:
                    self.since[kind] = now
            else:
                self.since[kind] = None

        if not self.cfg.enabled:
            return None
        # --- zorunlu koruma kuralları ---
        if snap.avatar_state != AvatarState.IDLE:           # konuşurken/dinlerken/düşünürken asla
            return None
        if snap.paused or snap.offline or snap.calibrating:
            return None
        if now < snap.dnd_until:                            # "beni rahatsız etme"
            return None
        if now - snap.last_user_speech_ts < self.cfg.quiet_after_user_speech:
            return None
        if now - self.last_any < self.cfg.min_gap_between:
            return None

        for kind in FLOWS:
            started = self.since[kind]
            if started is None:
                continue
            if kind == "idle":
                # Sayaç; son girdiden, son konuşmamızdan (IDLE'a dönüş) ve kullanıcının son sözünden başlar
                started = max(started, snap.last_input_ts, snap.state_since, snap.last_user_speech_ts)
            if now - started >= self.hold[kind] and now - self.last_fired[kind] >= self.cooldown[kind]:
                self.since[kind] = None
                self.last_fired[kind] = now
                self.last_any = now
                self.last_kind = kind
                return kind
        return None

    def feedback_dismissed(self, now: float) -> None:
        """'Yok iyiyim' yanıtı: son tetiklenen akışın beklemesi 2 katına çıkar (en fazla max_cooldown)."""
        kind = self.last_kind
        if kind is None or now - self.last_fired[kind] > self.cfg.feedback_window:
            return
        cap = max(self.cfg.max_cooldown, self.base_cooldown[kind])
        self.cooldown[kind] = min(self.cooldown[kind] * 2, cap)


class StateMachine:
    """Olay -> durum geçişleri. Yalnızca SharedState'i günceller ve gerekirse olay yayınlar."""

    def __init__(self, shared: SharedState, bus: EventBus, proactive: ProactiveManager) -> None:
        self.shared = shared
        self.bus = bus
        self.proactive = proactive

    def _go(self, state: AvatarState, text: str) -> None:
        self.shared.set_state(state)
        self.shared.update(last_event=text)

    def handle(self, ev: object, now: float) -> None:
        sh = self.shared
        snap = sh.snapshot()

        if isinstance(ev, HotkeyEvent) and ev.name == "pause":
            self._toggle_pause(snap)
            return
        if isinstance(ev, DeviceStatus):
            sh.update(**({"camera_ok": ev.ok} if ev.device == "camera" else {"mic_ok": ev.ok} if ev.device == "mic" else {}))
            if not ev.ok:
                sh.update(status_text=f"{ev.device} yok", last_event=f"{ev.device} kullanılamıyor")
            return
        if isinstance(ev, DoNotDisturb):
            sh.update(dnd_until=now + ev.minutes * 60.0, last_event="rahatsız etme kapalı")
            return
        if isinstance(ev, ProactiveFeedback):
            self.proactive.feedback_dismissed(now)
            return
        if isinstance(ev, ErrorEvent):
            if ev.offline:
                sh.update(offline=True)
                if not snap.paused:
                    self._go(AvatarState.ERROR, "bağlantı yok")
            else:
                sh.update(last_event=ev.message[:40])
                if ev.fatal and not snap.paused:
                    self._go(AvatarState.ERROR, ev.message[:40])
            return
        if isinstance(ev, NetworkRestored):
            sh.update(offline=False)
            if not snap.paused:
                self._go(AvatarState.IDLE, "bağlantı geri geldi")
            return
        if isinstance(ev, CalibrationStarted):
            sh.update(calibrating=True)
            if not snap.paused and not snap.offline:
                self._go(AvatarState.CALIBRATING, "kalibrasyon")
            return
        if isinstance(ev, CalibrationDone):
            sh.update(calibrating=False, last_event="kalibrasyon bitti" if ev.ok else "kalibrasyon atlandı")
            if snap.avatar_state == AvatarState.CALIBRATING:
                self._go(AvatarState.IDLE, "hazır")
            return

        # Aşağıdaki geçişler duraklatılmışken veya çevrimdışıyken yok sayılır
        if snap.paused or snap.offline:
            return
        if isinstance(ev, SpeechStarted):
            self._go(AvatarState.LISTENING, "dinliyorum")
        elif isinstance(ev, UtteranceReady):
            if ev.turn_id == snap.current_turn:
                self._go(AvatarState.THINKING, "düşünüyorum")
        elif isinstance(ev, ProactiveTrigger):
            if ev.turn_id == snap.current_turn:
                self._go(AvatarState.PROACTIVE, PROACTIVE_LABELS.get(ev.kind, ev.kind))
        elif isinstance(ev, PlaybackStarted):
            if ev.turn_id == snap.current_turn:
                self._go(AvatarState.SPEAKING, "konuşuyorum")
        elif isinstance(ev, TurnFinished):
            if ev.turn_id == snap.current_turn and snap.avatar_state in (
                AvatarState.THINKING, AvatarState.SPEAKING, AvatarState.PROACTIVE, AvatarState.LISTENING
            ):
                self._go(AvatarState.IDLE, "hazır")

    def _toggle_pause(self, snap: SharedData) -> None:
        if snap.paused:
            self.shared.update(paused=False)
            self._go(AvatarState.CALIBRATING if snap.calibrating else AvatarState.IDLE, "devam ediyorum")
        else:
            self.shared.update(paused=True, voice_level=0.0, mic_level=0.0)
            self.shared.bump_turn()  # süren üretimi iptal et
            self.bus.publish(StopSpeaking("duraklatıldı"))
            self._go(AvatarState.PAUSED, "duraklatıldı")

    def tick(self, now: float) -> None:
        """Proaktif tetikleyici kontrolü (periyodik çağrılır)."""
        kind = self.proactive.tick(self.shared.snapshot(), now)
        if kind is None:
            return
        turn = self.shared.bump_turn()
        self.shared.update(last_proactive_ts=now, last_proactive_kind=kind)
        self.handle(ProactiveTrigger(kind, turn), now)
        self.bus.publish(ProactiveTrigger(kind, turn))


class StateWorker(Worker):
    def __init__(self, cfg, bus: EventBus, shared: SharedState, stop_event: threading.Event) -> None:
        super().__init__("StateWorker", stop_event, bus)
        self.shared = shared
        self.machine = StateMachine(shared, bus, ProactiveManager(cfg.proactive, cfg.vision))
        # Abonelik worker başlamadan (ana thread'de) yapılır: diğer worker'ların açılıştaki
        # olayları (kalibrasyon, cihaz durumu) kaçırılmaz ve yeniden başlatmada kuyruk korunur.
        self._queue = bus.subscribe(
            "state", SpeechStarted, UtteranceReady, ProactiveTrigger, PlaybackStarted, TurnFinished, HotkeyEvent,
            CalibrationStarted, CalibrationDone, DeviceStatus, ErrorEvent, NetworkRestored, ProactiveFeedback,
            DoNotDisturb,
        )

    def work(self) -> None:
        q = self._queue
        last_tick = 0.0
        while not self.stop_event.is_set():
            try:
                ev = q.get(timeout=0.1)
                # Kendi yayınladığımız ProactiveTrigger'ı tick() zaten işledi; tekrar işleme.
                if not isinstance(ev, ProactiveTrigger):
                    self.machine.handle(ev, time.monotonic())
            except queue.Empty:
                pass
            now = time.monotonic()
            if now - last_tick >= 0.25:
                last_tick = now
                self.machine.tick(now)


if __name__ == "__main__":
    from config import load_config

    cfg = load_config()
    shared = SharedState(Mode.STREET)
    bus = EventBus()
    pm = ProactiveManager(cfg.proactive, cfg.vision)
    sm = StateMachine(shared, bus, pm)
    q_pro = bus.subscribe("p", ProactiveTrigger)
    t = 1000.0

    # Açılış: kalibrasyon -> IDLE
    sm.handle(CalibrationStarted(), t)
    assert shared.get("avatar_state") == AvatarState.CALIBRATING
    sm.handle(CalibrationDone(), t)
    assert shared.get("avatar_state") == AvatarState.IDLE

    # Akış A: ses
    turn = shared.bump_turn()
    sm.handle(SpeechStarted(turn), t)
    assert shared.get("avatar_state") == AvatarState.LISTENING
    sm.handle(UtteranceReady(turn, b"", 16000), t)
    assert shared.get("avatar_state") == AvatarState.THINKING
    sm.handle(PlaybackStarted(turn), t)
    assert shared.get("avatar_state") == AvatarState.SPEAKING
    # Barge-in: yeni tur başlar, eski turun TurnFinished'ı yok sayılır
    turn2 = shared.bump_turn()
    sm.handle(SpeechStarted(turn2), t)
    sm.handle(TurnFinished(turn), t)
    assert shared.get("avatar_state") == AvatarState.LISTENING
    sm.handle(TurnFinished(turn2), t)
    assert shared.get("avatar_state") == AvatarState.IDLE

    # Akış B: 5 sn kesintisiz kafa karışıklığı -> tek tetik; 90 sn dolmadan tekrar yok
    # (boş bakma akışı bu bölümde devre dışı: girdi zamanı çok ileri)
    shared.update(face_present=True, confusion_active=True, last_user_speech_ts=t - 100, last_input_ts=1e12)
    base = t + 100
    fired = []
    for i in range(0, 340):  # 0.25 sn adımlarla 85 sn: ilk tetik ~5. sn'de, 90 sn bekleme henüz dolmadı
        now = base + i * 0.25
        sm.tick(now)
        if not q_pro.empty():
            fired.append(q_pro.get_nowait())
            # Asistan konuşup bitirsin
            sm.handle(TurnFinished(fired[-1].turn_id), now)
    assert len(fired) == 1, f"Beklenen 1 tetik, bulunan {len(fired)}"
    # İlk tetikten 90 sn sonra ikinci kez tetiklenir
    for i in range(0, 80):
        now = base + 85 + i * 0.25
        sm.tick(now)
        if not q_pro.empty():
            fired.append(q_pro.get_nowait())
            sm.handle(TurnFinished(fired[-1].turn_id), now)
            break
    assert len(fired) == 2

    # "Yok iyiyim" -> bekleme 2 katına çıkar
    before = pm.cooldown["confusion"]
    sm.handle(ProactiveFeedback(), pm.last_fired["confusion"] + 5)
    assert pm.cooldown["confusion"] == before * 2

    # Boş bakma: yüz ekranda, 10 sn klavye/fare yok -> tek tetik; girdi olursa sayaç sıfırlanır
    pm2 = ProactiveManager(cfg.proactive, cfg.vision)
    sh2 = SharedState(Mode.STREET)
    sh2.set_state(AvatarState.IDLE)
    t2 = 10_000.0
    sh2.update(face_present=True, state_since=t2, last_input_ts=t2, last_user_speech_ts=t2 - 100)
    assert pm2.tick(sh2.snapshot(), t2) is None
    assert pm2.tick(sh2.snapshot(), t2 + 9.0) is None
    sh2.update(last_input_ts=t2 + 9.5)                      # fareyi oynattı
    assert pm2.tick(sh2.snapshot(), t2 + 15.0) is None      # sayaç 9.5'ten başladı
    assert pm2.tick(sh2.snapshot(), t2 + 19.6) == "idle"
    assert pm2.tick(sh2.snapshot(), t2 + 60.0) is None      # 120 sn bekleme

    # DND ve duraklatma
    sm.handle(DoNotDisturb(30), 5000.0)
    assert shared.get("dnd_until") == 5000.0 + 1800
    sm.handle(HotkeyEvent("pause"), 5000.0)
    assert shared.get("avatar_state") == AvatarState.PAUSED
    sm.handle(HotkeyEvent("pause"), 5001.0)
    assert shared.get("avatar_state") == AvatarState.IDLE
    # Çevrimdışı -> ERROR -> geri gelince IDLE
    sm.handle(ErrorEvent("brain", "internet yok", offline=True), 5002.0)
    assert shared.get("avatar_state") == AvatarState.ERROR
    sm.handle(NetworkRestored(), 5003.0)
    assert shared.get("avatar_state") == AvatarState.IDLE
    print("state_machine testi geçti.")
