"""PlayerWorker: ses çalma, genlik zarfı (RMS -> SharedState.voice_level) ve kesme (barge-in).

Tek bir sounddevice OutputStream açık tutulur; geri çağrım (callback) tamponu tüketir.
Tur numarası değişirse (kullanıcı araya girdi / duraklatma) tampon bir sonraki blokta (~20 ms) boşaltılır.

Test: ai_tutor klasöründeyken `python -m output.player` (kısa bir bip çalar)
"""
from __future__ import annotations

import queue
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Deque, List, Tuple

import numpy as np

from config import Config
from core.events import AudioReady, DeviceStatus, EventBus, PlaybackStarted, StopSpeaking, TurnFinished
from core.shared_state import SharedState
from core.worker import Worker


@dataclass
class _Chunk:
    turn: int
    data: np.ndarray       # int16 mono
    is_last: bool
    offset: int = 0


class PlayerWorker(Worker):
    BLOCK_MS = 20

    def __init__(self, cfg: Config, bus: EventBus, shared: SharedState, stop_event: threading.Event) -> None:
        super().__init__("PlayerWorker", stop_event, bus)
        self.cfg = cfg
        self.shared = shared
        self.sr = cfg.tts.sample_rate
        self._lock = threading.Lock()
        self._chunks: Deque[_Chunk] = deque()
        self._pending: Deque[Tuple[str, int]] = deque()    # ('start'|'end', turn) callback -> thread
        self._announced_turn = -1
        self._level = 0.0
        self._stream = None

    # ---- ses geri çağrımı (gerçek zamanlı iş parçacığı: hafif tut) ----
    def _callback(self, outdata, frames, time_info, status) -> None:
        out = outdata[:, 0]
        out[:] = 0
        pos = 0
        current = self.shared.get("current_turn")
        with self._lock:
            while pos < frames and self._chunks:
                ch = self._chunks[0]
                if ch.turn != current:                      # eski tur: hemen kes
                    self._chunks.clear()
                    break
                n = min(frames - pos, len(ch.data) - ch.offset)
                if n > 0:
                    if self._announced_turn != ch.turn:
                        self._announced_turn = ch.turn
                        self._pending.append(("start", ch.turn))
                    out[pos:pos + n] = ch.data[ch.offset:ch.offset + n]
                    pos += n
                    ch.offset += n
                if ch.offset >= len(ch.data):
                    self._chunks.popleft()
                    if ch.is_last:
                        self._pending.append(("end", ch.turn))
        if pos > 0:
            rms = float(np.sqrt(np.mean(out[:pos].astype(np.float32) ** 2)))
            target = min(1.0, rms / 8000.0)
            self._level = max(target, self._level * 0.7)    # hızlı yükselir, yumuşak düşer
        else:
            self._level *= 0.6
        self.shared.update(voice_level=self._level)

    def _open(self) -> bool:
        import sounddevice as sd

        try:
            self._stream = sd.OutputStream(
                samplerate=self.sr, channels=1, dtype="int16",
                blocksize=self.sr * self.BLOCK_MS // 1000, latency="low", callback=self._callback,
            )
            self._stream.start()
            self.bus.publish(DeviceStatus("speaker", True))
            return True
        except Exception as exc:
            self._stream = None
            self.log.warning("Ses çıkışı açılamadı (%s); 10 sn sonra yeniden denenecek.", exc)
            self.bus.publish(DeviceStatus("speaker", False, str(exc)))
            return False

    def clear(self) -> None:
        with self._lock:
            self._chunks.clear()

    def enqueue(self, ev: AudioReady) -> None:
        pcm = np.frombuffer(ev.pcm, dtype=np.int16).copy()
        with self._lock:
            self._chunks.append(_Chunk(ev.turn_id, pcm, ev.is_last))

    def work(self) -> None:
        q = self.bus.subscribe("player", AudioReady, StopSpeaking)
        retry_at = 0.0

        while not self.stop_event.is_set():
            if self._stream is None and time.monotonic() >= retry_at:
                if not self._open():
                    retry_at = time.monotonic() + 10.0
            try:
                ev = q.get(timeout=0.02)
                if isinstance(ev, StopSpeaking):
                    self.clear()
                elif ev.turn_id == self.shared.get("current_turn"):
                    if self._stream is None:
                        # Hoparlör yoksa sessizce atla; yine de tur kapansın
                        if ev.is_last:
                            self.bus.publish(TurnFinished(ev.turn_id))
                    else:
                        self.enqueue(ev)
            except queue.Empty:
                pass
            # Geri çağrımın bıraktığı olayları yayınla (callback içinde yayın yapılmaz)
            events: List[Tuple[str, int]] = []
            with self._lock:
                while self._pending:
                    events.append(self._pending.popleft())
            for kind, turn in events:
                self.bus.publish(PlaybackStarted(turn) if kind == "start" else TurnFinished(turn))

    def cleanup(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        self.shared.update(voice_level=0.0)


if __name__ == "__main__":
    from config import load_config
    from core.shared_state import Mode

    cfg = load_config()
    bus, shared, stop = EventBus(), SharedState(Mode.STREET), threading.Event()
    out = bus.subscribe("t", PlaybackStarted, TurnFinished)
    player = PlayerWorker(cfg, bus, shared, stop)

    # Mantık testi: geri çağrımı donanımsız çağır
    sr = player.sr
    tone = (np.sin(2 * np.pi * 440 * np.arange(sr // 2) / sr) * 8000).astype(np.int16)
    turn = shared.bump_turn()
    player.enqueue(AudioReady(turn, tone.tobytes(), sr, False))
    player.enqueue(AudioReady(turn, b"", sr, True))
    block = np.zeros((sr * player.BLOCK_MS // 1000, 1), dtype=np.int16)
    played = 0
    for _ in range(40):
        player._callback(block, block.shape[0], None, None)
        played += int(np.count_nonzero(block))
    assert played > 0 and shared.get("voice_level") >= 0
    kinds = [k for k, _ in player._pending]
    assert kinds == ["start", "end"], kinds
    # Barge-in: tur değişince tampon bir blokta boşalır
    player._pending.clear()
    turn = shared.bump_turn()
    player.enqueue(AudioReady(turn, tone.tobytes(), sr, True))
    shared.bump_turn()
    player._callback(block, block.shape[0], None, None)
    assert not np.any(block) and not player._chunks
    print("player mantık testi geçti.")

    # Donanım testi (varsa): 0,3 sn bip
    try:
        import sounddevice as sd

        sd.play(tone[: sr // 3], sr)
        sd.wait()
        print("Bip çalındı.")
    except Exception as exc:
        print("Ses çıkışı testi atlandı:", exc)
