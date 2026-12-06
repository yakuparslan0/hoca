"""Tipli olay dataclass'ları ve thread-safe EventBus.

Her abone kendi adıyla bir queue.Queue alır; yayıncı, olayın türüne abone olan herkesin kuyruğuna koyar.
Aynı adla tekrar abone olunursa eski kuyruk değiştirilir (worker yeniden başlatmalarında çift abonelik olmaz).

Test: ai_tutor klasöründeyken `python -m core.events`
"""
from __future__ import annotations

import queue
import threading
from dataclasses import dataclass
from typing import Dict, Tuple, Type


class Event:
    """Tüm olayların tabanı."""


@dataclass
class SpeechStarted(Event):
    turn_id: int
    ptt: bool = False
    barge_in: bool = False      # asistan konuşurken/düşünürken gerçek bir insan sesiyle araya girildi


@dataclass
class UtteranceReady(Event):
    turn_id: int
    pcm: bytes          # 16-bit mono PCM
    sample_rate: int


@dataclass
class ProactiveTrigger(Event):
    kind: str           # confusion | distraction | fatigue
    turn_id: int


@dataclass
class SpeakRequest(Event):
    """Beyinden TTS'e: bu cümleyi seslendir. text boş + is_last=True: 'söyleyecek başka şey yok'."""
    text: str
    turn_id: int
    is_last: bool = False
    rate_pct: int = 0
    offline_only: bool = False


@dataclass
class AudioReady(Event):
    turn_id: int
    pcm: bytes
    sample_rate: int
    is_last: bool


@dataclass
class PlaybackStarted(Event):
    turn_id: int


@dataclass
class TurnFinished(Event):
    turn_id: int


@dataclass
class StopSpeaking(Event):
    reason: str = ""


@dataclass
class HotkeyEvent(Event):
    name: str           # pause | mode | recalibrate | ptt_down | ptt_up | quit


@dataclass
class CalibrationStarted(Event):
    pass


@dataclass
class CalibrationDone(Event):
    ok: bool = True


@dataclass
class DeviceStatus(Event):
    device: str         # camera | mic | speaker
    ok: bool
    detail: str = ""


@dataclass
class ErrorEvent(Event):
    source: str
    message: str
    offline: bool = False   # True: internet yok (avatar ERROR)
    fatal: bool = False     # True: worker kalıcı olarak öldü


@dataclass
class NetworkRestored(Event):
    pass


@dataclass
class ProactiveFeedback(Event):
    """Kullanıcı 'yok iyiyim' dedi: ilgili akışın bekleme süresi iki katına çıkar."""


@dataclass
class DoNotDisturb(Event):
    minutes: float


class EventBus:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: Dict[str, Tuple[Tuple[Type[Event], ...], "queue.Queue[Event]"]] = {}

    def subscribe(self, name: str, *types: Type[Event]) -> "queue.Queue[Event]":
        if not types:
            types = (Event,)
        q: "queue.Queue[Event]" = queue.Queue()
        with self._lock:
            self._subs[name] = (types, q)
        return q

    def unsubscribe(self, name: str) -> None:
        with self._lock:
            self._subs.pop(name, None)

    def publish(self, event: Event) -> None:
        with self._lock:
            targets = [q for types, q in self._subs.values() if isinstance(event, types)]
        for q in targets:
            q.put(event)


if __name__ == "__main__":
    bus = EventBus()
    q_hot = bus.subscribe("a", HotkeyEvent)
    q_all = bus.subscribe("b")
    bus.publish(HotkeyEvent("pause"))
    bus.publish(TurnFinished(1))
    assert q_hot.qsize() == 1 and q_all.qsize() == 2
    # Aynı adla yeniden abonelik eski kuyruğu değiştirir
    q_new = bus.subscribe("a", HotkeyEvent)
    bus.publish(HotkeyEvent("quit"))
    assert q_new.qsize() == 1 and q_hot.qsize() == 1

    # Çok thread'li yayın
    q = bus.subscribe("c", TurnFinished)
    threads = [threading.Thread(target=lambda i=i: [bus.publish(TurnFinished(i)) for _ in range(100)]) for i in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert q.qsize() == 500
    print("events testi geçti.")
