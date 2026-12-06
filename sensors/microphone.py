"""Mikrofon: cihaz seçimi (ada göre), 16 kHz mono yakalama, webrtcvad ile konuşma bölütleme.

3.5 mm TRRS kulaklık yazılımda ayrı bir tür olarak görünmez; işletim sisteminin giriş cihazı adıyla seçilir
(config.yaml -> audio.mic_name_contains). Ad boşsa (varsayılan) sabit bir cihaza kilitlenmeden Windows'un o anki
varsayılan giriş cihazı izlenir: kulaklık çıkarılır / yeni mikrofon takılırsa akış kendiliğinden yeni varsayılana geçer.
Ad verilmişse ve bulunamazsa sistem varsayılanı kullanılır ve loglanır.

Konuşma başı/sonu: webrtcvad + ortam gürültüsüne göre enerji kapısı. ~700 ms sessizlik = cümle sonu.
Bas-konuş (F7): tuş basılıyken VAD'den bağımsız kayıt, bırakınca hemen bitirir.
Barge-in: yeni konuşma başlayınca SharedState turu artırılır; oynatıcı ve beyin eski turu bırakır.

Test: ai_tutor klasöründeyken `python -m sensors.microphone`
"""
from __future__ import annotations

import math
import queue
import sys
import threading
import time
from collections import deque
from typing import Deque, List, Optional, Tuple

import numpy as np

from config import AudioCfg, Config
from core.events import DeviceStatus, EventBus, HotkeyEvent, SpeechStarted, TurnFinished, UtteranceReady
from core.shared_state import AvatarState, SharedState
from core.worker import Worker
from utils.logger import get_logger

log = get_logger("mic")


def list_input_devices() -> List[dict]:
    import sounddevice as sd

    hostapis = sd.query_hostapis()
    out = []
    for idx, dev in enumerate(sd.query_devices()):
        if dev["max_input_channels"] > 0:
            out.append({
                "index": idx, "name": dev["name"], "channels": dev["max_input_channels"],
                "hostapi": hostapis[dev["hostapi"]]["name"], "default_sr": dev["default_samplerate"],
            })
    return out


def find_input_device(name_contains: str) -> Tuple[Optional[int], str]:
    """(cihaz_indeksi, açıklama). Bulunamazsa (None, ...) -> sistem varsayılanı."""
    import sounddevice as sd

    devices = list_input_devices()
    if name_contains.strip():
        needle = name_contains.strip().lower()
        matches = [d for d in devices if needle in d["name"].lower()]
        if matches:
            # Aynı cihaz birden çok ses API'sinde görünür; 16 kHz için en sorunsuzu MME'dir.
            matches.sort(key=lambda d: 0 if "MME" in d["hostapi"] else 1)
            d = matches[0]
            return d["index"], f"{d['name']} (#{d['index']}, {d['hostapi']})"
        log.warning("'%s' adını içeren giriş cihazı bulunamadı; sistem varsayılanına dönülüyor. "
                    "Cihazları görmek için: python main.py --list-devices", name_contains)
    try:
        default_idx = sd.default.device[0]
        if default_idx is not None and default_idx >= 0:
            return None, f"sistem varsayılanı ({sd.query_devices(default_idx)['name']})"
    except Exception:
        pass
    return None, "sistem varsayılanı"


def default_capture_id() -> Optional[str]:
    """Windows'un o anki varsayılan giriş (kayıt) uç noktasının kimliği (MMDevice API, ctypes).

    Dönüş: kimlik metni | "" (hiç giriş cihazı yok) | None (Windows değil ya da sorgulanamadı).
    PortAudio'nun önbellekli cihaz listesine bağlı değildir; bu yüzden sıcak takılan cihazı da görür.
    """
    if sys.platform != "win32":
        return None
    import ctypes
    import uuid
    from ctypes import POINTER, byref, c_void_p, c_wchar_p

    class GUID(ctypes.Structure):
        _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort), ("d", ctypes.c_ubyte * 8)]

    def guid(text: str) -> "GUID":
        u = uuid.UUID(text)
        g = GUID()
        g.a, g.b, g.c = u.time_low, u.time_mid, u.time_hi_version
        for i, byte in enumerate(u.bytes[8:]):
            g.d[i] = byte
        return g

    def method(obj: c_void_p, index: int, *argtypes):
        vtbl = ctypes.cast(ctypes.cast(obj, POINTER(c_void_p))[0], POINTER(c_void_p))
        return ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, *argtypes)(vtbl[index])

    ole32 = ctypes.OleDLL("ole32")
    initialized = False
    enum, dev = c_void_p(), c_void_p()
    try:
        try:
            ole32.CoInitializeEx(None, 0)       # COINIT_MULTITHREADED; zaten başlatılmışsa sorun değil
            initialized = True
        except OSError:
            pass
        ole32.CoCreateInstance(byref(guid("BCDE0395-E52F-467C-8E3D-C4579291692E")), None, 23,
                               byref(guid("A95664D2-9614-4F35-A746-DE8DB63617E6")), byref(enum))
        try:
            method(enum, 4, ctypes.c_int, ctypes.c_int, POINTER(c_void_p))(enum, 1, 0, byref(dev))  # eCapture, eConsole
        except OSError:
            return ""                            # varsayılan giriş cihazı yok (E_NOTFOUND)
        ident = c_wchar_p()
        method(dev, 5, POINTER(c_wchar_p))(dev, byref(ident))                                       # IMMDevice::GetId
        value = ident.value or ""
        ole32.CoTaskMemFree(ident)
        return value
    except Exception:
        return None
    finally:
        for obj in (dev, enum):
            if obj:
                try:
                    method(obj, 2)(obj)          # Release
                except Exception:
                    pass
        if initialized:
            ole32.CoUninitialize()


def rms_of(frame: bytes) -> float:
    arr = np.frombuffer(frame, dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(arr * arr))) if arr.size else 0.0


class AdaptiveGate:
    """Konuşma kapısı (RMS eşiği) = max(gürültü tabanı x çarpan, min_gate_rms), üst sınır max_gate_rms.

    Gürültü tabanı yalnızca KULLANICI KONUŞMUYORKEN (sessizlik/bekleme kareleri) yavaş bir üstel hareketli ortalamayla
    (EMA) güncellenir: ortam gürültülenince (fan, kalabalık, müzik) kapı yükselir, sessizleşince alçalır ve kısık
    konuşma da yakalanır. Konuşma sırasında / hemen sonrasında / asistan konuşurken güncellenmez; böylece kullanıcının
    kendi sesi eşiği şişirmez. Tek karelik patlamalar örnek kırpmasıyla sınırlanır. Saf mantık: ses akışı içermez."""

    CLIP_FACTOR = 4.0       # bir örnek en çok mevcut kapının bu katı kadar etki eder

    def __init__(self, cfg: AudioCfg, initial_noise: float) -> None:
        self.cfg = cfg
        self.noise = max(0.0, float(initial_noise))

    @property
    def gate(self) -> float:
        c = self.cfg
        return min(max(self.noise * c.noise_gate_multiplier, c.min_gate_rms), c.max_gate_rms)

    def update(self, rms: float, quiet: bool, dt: float) -> None:
        """quiet: bu kare gerçekten 'kullanıcı konuşmuyor' mu (çağıran belirler). dt: kare süresi (sn)."""
        if not quiet or not self.cfg.adaptive_gate or dt <= 0:
            return
        sample = min(rms, max(self.gate, 1.0) * self.CLIP_FACTOR)
        k = 1.0 - math.exp(-dt / self.cfg.noise_adapt_seconds)
        self.noise += k * (sample - self.noise)


class BargeInGuard:
    """Yankı koruması: asistan konuşurken/düşünürken araya girmek için KESİNTİSİZ `barge_in_ms` boyunca insan sesi gerekir.

    Çağıran, bu karede 'sıkı' insan sesi var mı bilgisini verir (VAD + RMS > normal kapı x echo_gate_multiplier).
    Tek bir kare bile bu şartı bozarsa sayaç sıfırlanır: hoparlör yankısı, nefes ya da kısa gürültüler konuşmayı kesmez."""

    def __init__(self, cfg: AudioCfg) -> None:
        self.cfg = cfg
        self.need = max(1, math.ceil(cfg.barge_in_ms / cfg.frame_ms))
        self.run = 0

    def reset(self) -> None:
        self.run = 0

    def update(self, strict_voiced: bool) -> bool:
        self.run = self.run + 1 if strict_voiced else 0
        return self.run >= self.need


class UtteranceSegmenter:
    """Kare kare beslenen konuşma bölütleyici (saf mantık; ses akışı ve thread içermez)."""

    def __init__(self, cfg: AudioCfg) -> None:
        self.cfg = cfg
        self.frame_ms = cfg.frame_ms
        self.in_speech = False
        self.ring: Deque[bool] = deque(maxlen=6)
        self.preroll: Deque[bytes] = deque(maxlen=max(1, cfg.preroll_ms // cfg.frame_ms))
        self.frames: List[bytes] = []
        self.voiced = 0
        self.silence = 0
        self.ptt = False

    def feed(self, frame: bytes, voiced: bool):
        """Dönüş: ('start', None) | ('end', pcm_bytes_or_None) | None.
        'end' için None: konuşma çok kısaydı (tık sesi), çöpe atıldı."""
        if not self.in_speech:
            self.ring.append(voiced or self.ptt)
            self.preroll.append(frame)
            if self.ptt or sum(self.ring) >= self.cfg.start_frames:
                self.in_speech = True
                self.frames = list(self.preroll)
                self.voiced = sum(self.ring)
                self.silence = 0
                return ("start", None)
            return None
        self.frames.append(frame)
        if voiced or self.ptt:
            self.silence = 0
            self.voiced += 1
        else:
            self.silence += 1
        too_long = len(self.frames) * self.frame_ms >= self.cfg.max_utterance_seconds * 1000
        ended = (not self.ptt) and self.silence * self.frame_ms >= self.cfg.silence_ms
        if ended or too_long:
            return ("end", self._finish())
        return None

    def set_preroll_frames(self, frames: int) -> None:
        """Geriye dönük kayıt tamponu uzunluğu (barge-in'de 450 ms'lik tetik süresi kaybolmasın diye uzatılır)."""
        frames = max(1, frames)
        if self.preroll.maxlen != frames:
            self.preroll = deque(self.preroll, maxlen=frames)

    def force_end(self):
        """Bas-konuş bırakıldı: bekleme yapmadan bitir."""
        if self.in_speech:
            return ("end", self._finish())
        return None

    def _finish(self) -> Optional[bytes]:
        pcm = b"".join(self.frames)
        voiced_s = self.voiced * self.frame_ms / 1000.0
        self.in_speech = False
        self.frames, self.voiced, self.silence = [], 0, 0
        self.ring.clear()
        self.preroll.clear()
        return pcm if voiced_s >= self.cfg.min_voiced_seconds else None


class MicrophoneWorker(Worker):
    def __init__(self, cfg: Config, bus: EventBus, shared: SharedState, stop_event: threading.Event) -> None:
        super().__init__("MicrophoneWorker", stop_event, bus)
        self.cfg = cfg
        self.acfg = cfg.audio
        self.shared = shared
        self._frames: "queue.Queue[bytes]" = queue.Queue(maxsize=300)
        self._stream = None
        self.vad = None
        self._default_id: Optional[str] = None     # akış açılırken geçerli olan Windows varsayılan giriş kimliği
        self._last_frame_ts = 0.0
        self._opened_at = 0.0

    def setup(self) -> None:
        import webrtcvad

        self.vad = webrtcvad.Vad(self.acfg.vad_aggressiveness)

    # --- ses akışı ---
    def _callback(self, indata, frames, time_info, status) -> None:
        self._last_frame_ts = time.monotonic()
        try:
            self._frames.put_nowait(bytes(indata))
        except queue.Full:
            try:
                self._frames.get_nowait()  # en eskiyi at
                self._frames.put_nowait(bytes(indata))
            except queue.Empty:
                pass

    def _open_stream(self) -> bool:
        import sounddevice as sd

        self._default_id = default_capture_id()
        device, desc = find_input_device(self.acfg.mic_name_contains)
        block = self.acfg.sample_rate * self.acfg.frame_ms // 1000
        try:
            self._stream = sd.RawInputStream(
                samplerate=self.acfg.sample_rate, channels=1, dtype="int16", blocksize=block,
                device=device, callback=self._callback,
            )
            self._stream.start()
        except Exception as exc:
            self._stream = None
            self.log.warning("Mikrofon açılamadı (%s). Yalnızca proaktif mod sürer; %d sn sonra yeniden denenecek.",
                             exc, self._retry_seconds())
            self.shared.update(mic_ok=False)
            self.bus.publish(DeviceStatus("mic", False, str(exc)))
            return False
        self._opened_at = self._last_frame_ts = time.monotonic()
        self.log.info("Mikrofon: %s", desc)
        self.shared.update(mic_ok=True)
        self.bus.publish(DeviceStatus("mic", True, desc))
        return True

    def _follows_default(self) -> bool:
        """Ad sabitlenmemişse Windows'un varsayılan giriş cihazı izlenir (sıcak takma/çıkarma)."""
        return not self.acfg.mic_name_contains.strip()

    def _retry_seconds(self) -> int:
        return 2 if self._follows_default() else 10

    def _device_problem(self) -> Optional[str]:
        """Açık akışın yeniden açılmasını gerektiren bir durum varsa nedenini döndürür (yoksa None)."""
        now = time.monotonic()
        stream = self._stream
        if stream is None:
            return None
        try:
            if not stream.active:
                return "akış durdu (cihaz çıkarılmış olabilir)"
        except Exception:
            return "akış durumu okunamadı"
        if now - self._last_frame_ts > 2.0 and now - self._opened_at > 3.0:
            return "2 sn'dir ses gelmiyor (cihaz çıkarılmış olabilir)"
        if self._follows_default():
            current = default_capture_id()
            if current is not None and current != self._default_id:
                return "Windows varsayılan giriş cihazı değişti"
        return None

    def _close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        while not self._frames.empty():
            try:
                self._frames.get_nowait()
            except queue.Empty:
                break

    def _calibrate_noise(self) -> float:
        """Açılışta ortam gürültüsünü ölçer (RMS); kapıyı AdaptiveGate bundan başlatıp sürekli uyarlar."""
        need = int(self.acfg.noise_calib_seconds * 1000 / self.acfg.frame_ms)
        levels: List[float] = []
        deadline = time.monotonic() + self.acfg.noise_calib_seconds + 2.0
        while len(levels) < need and time.monotonic() < deadline and not self.stop_event.is_set():
            try:
                levels.append(rms_of(self._frames.get(timeout=0.2)))
            except queue.Empty:
                continue
        noise = float(np.mean(levels)) if levels else 0.0
        self.log.info("Ortam gürültüsü RMS=%.0f, konuşma kapısı=%.0f", noise, AdaptiveGate(self.acfg, noise).gate)
        return noise

    def work(self) -> None:
        hot_q = self.bus.subscribe("mic", HotkeyEvent)
        seg = UtteranceSegmenter(self.acfg)
        tracker = AdaptiveGate(self.acfg, 0.0)
        logged_gate = tracker.gate
        guard = BargeInGuard(self.acfg)
        base_preroll = max(1, self.acfg.preroll_ms // self.acfg.frame_ms)
        guard_on = False
        calibrated = False
        turn_id = 0
        next_open_try = 0.0
        next_watch = 0.0
        sr = self.acfg.sample_rate
        level_smooth = 0.0

        while not self.stop_event.is_set():
            # kısayollar (bas-konuş)
            try:
                while True:
                    ev = hot_q.get_nowait()
                    if ev.name == "ptt_down" and not self.shared.get("paused"):
                        seg.ptt = True
                    elif ev.name == "ptt_up" and seg.ptt:
                        seg.ptt = False
                        result = seg.force_end()
                        if result:
                            self._emit_end(result[1], turn_id, sr)
            except queue.Empty:
                pass

            if self.shared.get("paused"):
                if self._stream is not None:
                    self._close_stream()
                    calibrated = False
                    seg = UtteranceSegmenter(self.acfg)
                self.shared.update(mic_level=0.0)
                self.stop_event.wait(0.2)
                continue

            if self._stream is not None and time.monotonic() >= next_watch:
                next_watch = time.monotonic() + 1.0
                problem = self._device_problem()
                if problem:
                    self.log.info("Mikrofon yeniden bağlanıyor: %s", problem)
                    self._close_stream()
                    next_open_try = 0.0

            if self._stream is None:
                now = time.monotonic()
                if now < next_open_try:
                    self.stop_event.wait(0.3)
                    continue
                if not self._open_stream():
                    next_open_try = now + self._retry_seconds()
                    continue
                if not seg.in_speech:           # konuşma ortasında geçildiyse eski eşik sürer, cümle bölünmez
                    calibrated = False

            if not calibrated:
                tracker = AdaptiveGate(self.acfg, self._calibrate_noise())
                logged_gate = tracker.gate
                calibrated = True
                continue

            try:
                frame = self._frames.get(timeout=0.2)
            except queue.Empty:
                continue

            rms = rms_of(frame)
            level_smooth = 0.6 * level_smooth + 0.4 * min(1.0, rms / 6000.0)
            self.shared.update(mic_level=level_smooth)

            # Hoparlör kullanıcıları için: asistan konuşurken mikrofonu yok say
            if self.acfg.mute_mic_while_speaking and self.shared.get("avatar_state") == AvatarState.SPEAKING \
                    and not seg.in_speech:
                continue

            gate = tracker.gate
            try:
                vad_speech = bool(self.vad.is_speech(frame, sr))
            except Exception:
                vad_speech = False
            voiced = vad_speech and rms > gate

            # Gürültü tabanı: yalnızca kullanıcı konuşmuyorken, asistan da konuşmuyorken ve konuşmadan 1 sn sonra
            now_t = time.monotonic()
            quiet = (not seg.in_speech and not seg.ptt and not voiced and now_t - self.shared.get("last_user_speech_ts") > 1.0
                     and self.shared.get("avatar_state") != AvatarState.SPEAKING)
            tracker.update(rms, quiet, self.acfg.frame_ms / 1000.0)
            if abs(tracker.gate - logged_gate) > 0.3 * logged_gate:        # kayda değer değişimi bir kez logla
                self.log.info("Konuşma kapısı uyarlandı: %.0f -> %.0f (ortam RMS ~%.0f)", logged_gate, tracker.gate, tracker.noise)
                logged_gate = tracker.gate

            # Yankı koruması: asistan konuşuyor/düşünüyorsa kapı x2.5 ve kesintisiz 450 ms insan sesi şart
            state = self.shared.get("avatar_state")
            echo_guard = state in (AvatarState.SPEAKING, AvatarState.THINKING) and not seg.in_speech and not seg.ptt
            if echo_guard != guard_on:
                guard_on = echo_guard
                seg.set_preroll_frames(base_preroll + guard.need if guard_on else base_preroll)
                guard.reset()
            if echo_guard:
                strict = vad_speech and rms > gate * self.acfg.echo_gate_multiplier
                was_waiting = guard.run < guard.need
                if guard.update(strict):
                    if was_waiting:                              # tetiklendi: bölütleyici hemen başlasın
                        seg.ring.extend([True] * self.acfg.start_frames)
                    voiced = True
                else:
                    voiced = False

            result = seg.feed(frame, voiced)
            if result is None:
                if seg.in_speech and voiced:
                    self.shared.update(last_user_speech_ts=time.monotonic())
                continue
            if result[0] == "start":
                turn_id = self.shared.bump_turn()   # barge-in: eski tur burada iptal olur
                self.shared.update(last_user_speech_ts=time.monotonic())
                self.bus.publish(SpeechStarted(turn_id, ptt=seg.ptt, barge_in=echo_guard))
            else:
                self._emit_end(result[1], turn_id, sr)

    def _emit_end(self, pcm: Optional[bytes], turn_id: int, sr: int) -> None:
        self.shared.update(last_user_speech_ts=time.monotonic())
        if pcm is None:
            self.bus.publish(TurnFinished(turn_id))   # tık sesi: durumu IDLE'a döndür
        else:
            self.bus.publish(UtteranceReady(turn_id, pcm, sr))

    def cleanup(self) -> None:
        self._close_stream()


if __name__ == "__main__":
    import dataclasses

    from config import load_config

    # Bölütleyici testi (donanım gerekmez)
    cfg_a = load_config().audio
    fm = cfg_a.frame_ms
    silence = b"\x00\x00" * (cfg_a.sample_rate * fm // 1000)
    seg = UtteranceSegmenter(cfg_a)
    events = []
    for i in range(100):
        voiced = 20 <= i < 60  # 40 kare ≈ 1.2 sn konuşma
        r = seg.feed(silence, voiced)
        if r:
            events.append((i, r[0], None if r[1] is None else len(r[1])))
    assert [e[1] for e in events] == ["start", "end"], events
    assert events[1][2] is not None and events[1][0] >= 60 + cfg_a.silence_ms // fm - 1
    seg2 = UtteranceSegmenter(cfg_a)  # tek kare tık sesi konuşma sayılmamalı
    assert all(seg2.feed(silence, i == 5) is None for i in range(50))

    # Yankı koruması: kısa/aralıklı sesler tetiklemez, 450 ms kesintisiz insan sesi tetikler
    bg = BargeInGuard(dataclasses.replace(cfg_a, barge_in_ms=450, frame_ms=30))
    assert bg.need == 15
    assert not any(bg.update(True) for _ in range(14))                 # 420 ms: henüz değil
    assert bg.update(True) and bg.update(True)                         # 450 ms'ye ulaştı
    bg.reset()
    pattern = ([True] * 10 + [False]) * 6                               # nefes/yankı: sürekli kesiliyor
    assert not any(bg.update(x) for x in pattern)
    seg_g = UtteranceSegmenter(cfg_a)
    seg_g.set_preroll_frames(25)
    assert seg_g.preroll.maxlen == 25

    # Uyarlanabilir kapı: gürültü artınca yükselir, sessizleşince min_gate_rms'e iner, konuşurken şişmez
    ag_cfg = dataclasses.replace(cfg_a, adaptive_gate=True, noise_adapt_seconds=10.0, min_gate_rms=40.0,
                                 noise_gate_multiplier=1.2, max_gate_rms=2500.0)
    ag = AdaptiveGate(ag_cfg, 20.0)
    assert abs(ag.gate - 40.0) < 1e-9                                  # 20*1.2=24 < taban 40
    dt = 0.03
    for _ in range(int(60 / dt)):                                      # 60 sn fan sesi: RMS ~500
        ag.update(500.0, True, dt)
    assert 500 < ag.gate <= 600, ag.gate
    high = ag.gate
    for _ in range(int(60 / dt)):                                      # kullanıcı konuşuyor (quiet=False): kapı şişmez
        ag.update(4000.0, False, dt)
    assert ag.gate == high
    for _ in range(int(0.3 / dt)):                                     # kısa patlama (kapı çarpması) kapıyı sıçratmaz
        ag.update(30000.0, True, dt)
    assert ag.gate < high * 1.15, ag.gate
    for _ in range(int(120 / dt)):                                     # ortam tamamen sessiz: kapı tabana iner, altına inmez
        ag.update(3.0, True, dt)
    assert ag.gate == 40.0, ag.gate
    capped = AdaptiveGate(ag_cfg, 0.0)
    for _ in range(int(300 / dt)):                                     # aşırı gürültüde üst sınır
        capped.update(100000.0, True, dt)
    assert capped.gate == 2500.0
    off = AdaptiveGate(dataclasses.replace(ag_cfg, adaptive_gate=False), 100.0)
    off.update(5000.0, True, 5.0)
    assert off.noise == 100.0                                          # kapalıyken sabit

    # Varsayılan giriş cihazı sorgusu (Windows dışında None)
    _cid = default_capture_id()
    assert _cid is None or isinstance(_cid, str)
    print("Windows varsayılan giriş kimliği:", repr(_cid))

    # Cihaz listesi ve kısa ölçüm
    try:
        for d in list_input_devices():
            print(f"  #{d['index']:<3} {d['name']}  [{d['hostapi']}]")
        import sounddevice as sd

        dev, desc = find_input_device(cfg_a.mic_name_contains)
        print("Seçilen cihaz:", desc)
        with sd.RawInputStream(samplerate=16000, channels=1, dtype="int16", device=dev) as stream:
            data, _ = stream.read(8000)
            print("0.5 sn RMS:", round(rms_of(bytes(data))))
    except Exception as exc:
        print("Mikrofon testi atlandı:", exc)
    print("microphone testi geçti.")
