"""TTS: birincil edge-tts (MP3 -> miniaudio ile PCM, ffmpeg gerekmez), yedek pyttsx3 (çevrimdışı).

Canlı konuşma: edge-tts'in ücretsiz uç noktası SSML etiketlerini (<break>, iç içe <prosody>) KABUL ETMEZ: etiketler ya
düz metin gibi okunur ya da istek reddedilir (ölçüldü). Bu yüzden aynı etki cümle düzeyinde elde edilir: metin virgül/
noktalı virgülden kısa ifadelere bölünür, her ifade kendi hız/perde ayarıyla (vurgu sözcüklerinde biraz yavaş ve yüksek,
soru sonunda yukarı perde) paralel sentezlenir, aralarına PCM sessizlik eklenir (virgülde ~180 ms, cümle sonunda ~320 ms
nefes). Gelen metindeki olası SSML etiketleri her yolda temizlenir.

TtsWorker: SpeakRequest alır, sırayla sentezler ve üretilen PCM'i kendi hoparlör çıkışından
(SpeakerOut, sounddevice) doğrudan çalar. Sentez ve çalma ayrı thread'lerdedir: bir cümle çalınırken
sıradaki cümle sentezlenir, böylece cümle aralarında boşluk oluşmaz.
Eski tura ait (araya girilmiş) istekler sentezlenmeden atlanır; çalınmakta olan ses ~20 ms içinde kesilir.

Test: ai_tutor klasöründeyken `python -m output.tts` (sentezler ve hoparlörden çalar)
"""
from __future__ import annotations

import asyncio
import os
import queue
import re
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np

from config import Config, TtsCfg
from core.events import DeviceStatus, EventBus, PlaybackStarted, SpeakRequest, TurnFinished
from core.shared_state import SharedState
from core.worker import Worker
from utils.logger import get_logger

log = get_logger("tts")


def decode_to_pcm(data: bytes, sample_rate: int) -> bytes:
    """MP3/WAV baytlarını mono 16-bit PCM'e çevirir (miniaudio; ffmpeg gerekmez)."""
    import miniaudio

    decoded = miniaudio.decode(
        data, output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1, sample_rate=sample_rate
    )
    return decoded.samples.tobytes()


_SSML_TAG = re.compile(r"<[^>]+>")
_CLAUSE_SPLIT = re.compile(r"(?<=[,;:…])\s+|(?<=\.\.\.)\s+")
# Cümle başında vurgulanan günlük konuşma bağlaçları/ünlemleri
_EMPHASIS = ("bak şimdi", "aslında", "harika", "hah", "dikkat", "önemli", "işte", "şöyle", "yani", "tabii")


def strip_ssml(text: str) -> str:
    """Metindeki SSML/HTML etiketlerini temizler (hiçbir motorun etiketi sesli okumaması için)."""
    return re.sub(r"\s+", " ", _SSML_TAG.sub(" ", text)).strip()


@dataclass
class Clause:
    text: str
    rate_pct: int
    pitch_hz: int
    pause_ms: int           # bu ifadeden sonra eklenecek sessizlik


def plan_clauses(text: str, rate_pct: int = 0, clause_pause_ms: int = 180, sentence_pause_ms: int = 320,
                 max_clauses: int = 4) -> List[Clause]:
    """Cümleyi ritimli ifadelere böler: virgül arası kısa nefes, cümle sonu uzun nefes, hafif hız/perde değişimi."""
    clean = strip_ssml(text)
    if not clean:
        return []
    parts = [p.strip() for p in _CLAUSE_SPLIT.split(clean) if p.strip()]
    merged: List[str] = []
    for p in parts:                                          # tek sözcüklük parçaları yanındakine kat (kesik kesik konuşmasın)
        if merged and (len(merged[-1].split()) < 2 or len(p.split()) < 2):
            merged[-1] = f"{merged[-1]} {p}"
        else:
            merged.append(p)
    while len(merged) > max_clauses:                         # istek sayısını sınırla
        merged[-2] = f"{merged[-2]} {merged[-1]}"
        merged.pop()
    out: List[Clause] = []
    jitter = (0, 3, -2, 2)
    for i, part in enumerate(merged):
        last = i == len(merged) - 1
        rate = rate_pct + jitter[i % 4]
        pitch = 0
        if part.lower().startswith(_EMPHASIS):               # vurgulu açılış: biraz yavaş ve yüksek
            rate, pitch = rate_pct - 6, 4
        if last:
            tail = part.rstrip()[-1:]
            pitch = {"?": 6, "!": 4, ".": -2}.get(tail, pitch)
        out.append(Clause(part, max(-50, min(100, rate)), pitch, sentence_pause_ms if last else clause_pause_ms))
    return out


def trim_silence(pcm: bytes, sample_rate: int, threshold: int = 350, keep_ms: int = 25) -> bytes:
    """İfadenin başındaki/sonundaki motor sessizliğini kırpar (ifadeler arası boşluğu biz belirleriz)."""
    samples = pcm_to_samples(pcm)
    loud = np.flatnonzero(np.abs(samples.astype(np.int32)) > threshold)
    if loud.size == 0:
        return pcm
    keep = int(sample_rate * keep_ms / 1000)
    start, end = max(0, int(loud[0]) - keep), min(samples.size, int(loud[-1]) + keep + 1)
    return samples[start:end].tobytes()


def silence_pcm(ms: int, sample_rate: int) -> bytes:
    return b"\x00\x00" * int(sample_rate * ms / 1000)


def rate_string(rate_pct: int) -> str:
    """edge-tts hız biçimi: '+10%' / '-15%'."""
    return f"{int(rate_pct):+d}%"


def pcm_to_samples(pcm: bytes) -> np.ndarray:
    """PCM16 mono baytlarını int16 diziye çevirir (tek kalan baytı atar)."""
    return np.frombuffer(pcm[: len(pcm) - (len(pcm) % 2)], dtype=np.int16).copy()


class TtsEngine:
    def __init__(self, cfg: TtsCfg) -> None:
        self.cfg = cfg
        self._edge_down_until = 0.0

    # ---- birincil: edge-tts ----
    def _edge(self, text: str, rate_pct: int) -> bytes:
        import edge_tts

        async def run() -> bytes:
            comm = edge_tts.Communicate(text, self.cfg.voice, rate=rate_string(rate_pct))
            buf = bytearray()
            async for chunk in comm.stream():
                if chunk["type"] == "audio":
                    buf += chunk["data"]
            return bytes(buf)

        data = asyncio.run(asyncio.wait_for(run(), timeout=self.cfg.edge_timeout))
        if not data:
            raise RuntimeError("edge-tts boş ses döndürdü")
        return data

    def _edge_expressive(self, text: str, rate_pct: int) -> bytes:
        """İfadeleri paralel sentezleyip aralarına sessizlik koyarak tek PCM üretir (SSML gerektirmez)."""
        import edge_tts

        clauses = plan_clauses(text, rate_pct, self.cfg.clause_pause_ms, self.cfg.sentence_pause_ms)
        if not clauses:
            raise RuntimeError("seslendirilecek metin yok")

        async def one(c: Clause) -> bytes:
            comm = edge_tts.Communicate(c.text, self.cfg.voice, rate=rate_string(c.rate_pct), pitch=f"{c.pitch_hz:+d}Hz")
            buf = bytearray()
            async for chunk in comm.stream():
                if chunk["type"] == "audio":
                    buf += chunk["data"]
            if not buf:
                raise RuntimeError("edge-tts boş ses döndürdü")
            return bytes(buf)

        async def run() -> List[bytes]:
            return list(await asyncio.gather(*(one(c) for c in clauses)))

        datas = asyncio.run(asyncio.wait_for(run(), timeout=self.cfg.edge_timeout + 4.0))
        sr = self.cfg.sample_rate
        return b"".join(trim_silence(decode_to_pcm(d, sr), sr) + silence_pcm(c.pause_ms, sr) for d, c in zip(datas, clauses))

    # ---- yedek: pyttsx3 ----
    def _local(self, text: str, rate_pct: int) -> bytes:
        import pyttsx3

        engine = pyttsx3.init()
        try:
            engine.setProperty("rate", int(self.cfg.local_rate_wpm * (1 + rate_pct / 100.0)))
            for voice in engine.getProperty("voices"):
                ident = f"{getattr(voice, 'id', '')} {getattr(voice, 'name', '')}".lower()
                langs = " ".join(str(l) for l in (getattr(voice, "languages", None) or [])).lower()
                if "tr-tr" in ident or "turk" in ident or "tr_tr" in ident or "tr" == langs[:2]:
                    engine.setProperty("voice", voice.id)
                    break
            fd, path = tempfile.mkstemp(suffix=".wav")
            os.close(fd)
            try:
                engine.save_to_file(text, path)
                engine.runAndWait()
                with open(path, "rb") as fh:
                    data = fh.read()
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
        finally:
            try:
                engine.stop()
            except Exception:
                pass
        if len(data) < 100:
            raise RuntimeError("pyttsx3 ses üretemedi")
        return data

    def synthesize(self, text: str, rate_pct: int = 0, offline_only: bool = False) -> Tuple[bytes, int]:
        """(PCM16 mono, örnekleme hızı). edge-tts hata verirse çevrimdışı sese düşer."""
        sr = self.cfg.sample_rate
        text = strip_ssml(text)
        if not offline_only and time.monotonic() >= self._edge_down_until:
            try:
                if self.cfg.expressive:
                    try:
                        return self._edge_expressive(text, rate_pct), sr
                    except Exception as exc:                 # ifade bölme başarısızsa tek parça düz sentez
                        log.info("Canlı (ifadeli) sentez başarısız (%s); düz sentez deneniyor.", type(exc).__name__)
                return decode_to_pcm(self._edge(text, rate_pct), sr), sr
            except Exception as exc:
                self._edge_down_until = time.monotonic() + self.cfg.edge_fail_cooldown
                log.warning("edge-tts başarısız (%s); %d sn çevrimdışı ses kullanılacak.",
                            type(exc).__name__, int(self.cfg.edge_fail_cooldown))
        return decode_to_pcm(self._local(text, rate_pct), sr), sr


class SpeakerOut(threading.Thread):
    """Hoparlör çıkışı: kuyruğa konan PCM'i tek bir sounddevice OutputStream'e sırayla yazar.

    Bloklayan yazma + yüksek gecikmeli (geniş) tampon kullanılır; geri çağrım (callback) yoktur.
    Böylece kamera/avatar thread'leri işlemciyi meşgul ettiğinde ses takılmaz.
    Ses 20 ms'lik bloklarla yazılır; tur değişirse (araya girme / duraklatma) çalma hemen kesilir.
    """

    BLOCK_MS = 20
    RETRY_SECONDS = 10.0

    def __init__(self, bus: EventBus, shared: SharedState, stop_event: threading.Event) -> None:
        super().__init__(name="TtsSpeaker", daemon=True)
        self.bus = bus
        self.shared = shared
        self.stop_event = stop_event
        self._closed = threading.Event()
        self._q: "queue.Queue[Tuple[int, np.ndarray, int, bool]]" = queue.Queue()
        self._stream = None
        self._stream_sr = 0
        self._retry_at = 0.0
        self._level = 0.0
        self._announced_turn = -1

    # ---- dışarıdan kullanılanlar ----
    def put(self, turn_id: int, pcm: bytes, sample_rate: int, is_last: bool) -> None:
        self._q.put((turn_id, pcm_to_samples(pcm), sample_rate, is_last))

    def close(self) -> None:
        self._closed.set()

    # ---- iç işleyiş ----
    def _alive(self) -> bool:
        return not (self._closed.is_set() or self.stop_event.is_set())

    def _current(self, turn_id: int) -> bool:
        return self.shared.get("current_turn") == turn_id

    def _set_level(self, level: float) -> None:
        self._level = level
        self.shared.update(voice_level=level)

    def _ensure_stream(self, sample_rate: int) -> bool:
        if self._stream is not None and self._stream_sr == sample_rate:
            return True
        self._drop_stream()
        if time.monotonic() < self._retry_at:
            return False
        try:
            import sounddevice as sd

            stream = sd.OutputStream(samplerate=sample_rate, channels=1, dtype="int16", latency="high")
            stream.start()
        except Exception as exc:
            self._retry_at = time.monotonic() + self.RETRY_SECONDS
            log.warning("Ses çıkışı açılamadı (%s); %d sn sonra yeniden denenecek.", exc, int(self.RETRY_SECONDS))
            self.bus.publish(DeviceStatus("speaker", False, str(exc)))
            return False
        self._stream, self._stream_sr = stream, sample_rate
        self.bus.publish(DeviceStatus("speaker", True))
        return True

    def _drop_stream(self, abort: bool = False) -> None:
        stream, self._stream = self._stream, None
        if stream is None:
            return
        try:
            if abort:
                stream.abort()      # tampondaki sesi de at (araya girme)
            else:
                stream.stop()       # tampondaki ses bitene kadar bekler
            stream.close()
        except Exception:
            pass

    def _play(self, turn_id: int, samples: np.ndarray, sample_rate: int) -> bool:
        """Sesi çalar. Tamamlandıysa True, araya girildiği için kesildiyse False döner."""
        if not self._ensure_stream(sample_rate):
            return True             # hoparlör yok: sessizce atla, tur yine de kapansın
        block = max(1, sample_rate * self.BLOCK_MS // 1000)
        for start in range(0, len(samples), block):
            if not self._alive() or not self._current(turn_id):
                self._drop_stream(abort=True)
                self._set_level(0.0)
                return False
            chunk = samples[start:start + block]
            if self._announced_turn != turn_id:
                self._announced_turn = turn_id
                self.bus.publish(PlaybackStarted(turn_id))
            try:
                self._stream.write(chunk)
            except Exception as exc:
                log.warning("Ses çalınamadı (%s); çıkış yeniden açılacak.", exc)
                self._drop_stream(abort=True)
                self._set_level(0.0)
                return True
            rms = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))
            self._set_level(max(min(1.0, rms / 8000.0), self._level * 0.7))   # hızlı yükselir, yumuşak düşer
        return True

    def _drain(self, turn_id: int) -> None:
        """Tampondaki son sesin hoparlörden çıkmasını bekler (araya girilirse beklemeyi keser)."""
        latency = float(getattr(self._stream, "latency", 0.0) or 0.0) if self._stream is not None else 0.0
        deadline = time.monotonic() + min(latency, 1.0)
        while time.monotonic() < deadline and self._alive() and self._current(turn_id):
            time.sleep(0.01)

    def run(self) -> None:
        try:
            while self._alive():
                try:
                    turn_id, samples, sample_rate, is_last = self._q.get(timeout=0.1)
                except queue.Empty:
                    if self._level > 0.0:
                        self._set_level(self._level * 0.5 if self._level > 0.01 else 0.0)
                    continue
                if not self._current(turn_id):
                    continue                            # araya girilmiş tur: çalma
                finished = self._play(turn_id, samples, sample_rate) if len(samples) else True
                if is_last and finished:
                    self._drain(turn_id)
                    if self._current(turn_id):
                        self.bus.publish(TurnFinished(turn_id))
        except Exception:
            log.exception("Hoparlör thread'i hata verdi.")
        finally:
            self._drop_stream(abort=True)
            try:
                self.shared.update(voice_level=0.0)
            except Exception:
                pass


class TtsWorker(Worker):
    def __init__(self, cfg: Config, bus: EventBus, shared: SharedState, stop_event: threading.Event) -> None:
        super().__init__("TtsWorker", stop_event, bus)
        self.shared = shared
        self.cfg = cfg
        self.engine = TtsEngine(cfg.tts)
        self.speaker: Optional[SpeakerOut] = None

    def setup(self) -> None:
        self.speaker = SpeakerOut(self.bus, self.shared, self.stop_event)
        self.speaker.start()

    def work(self) -> None:
        q = self.bus.subscribe("tts", SpeakRequest)
        sr = self.cfg.tts.sample_rate
        speaker = self.speaker
        while not self.stop_event.is_set():
            try:
                req: SpeakRequest = q.get(timeout=0.2)
            except queue.Empty:
                continue
            if req.turn_id != self.shared.get("current_turn"):
                continue                                # araya girilmiş tur: sentezleme
            if not req.text:
                speaker.put(req.turn_id, b"", sr, req.is_last)
                continue
            try:
                pcm, rate = self.engine.synthesize(req.text, req.rate_pct, req.offline_only)
            except Exception:
                self.log.exception("Hiçbir TTS motoru ses üretemedi; cümle atlandı.")
                if req.is_last:
                    speaker.put(req.turn_id, b"", sr, True)
                continue
            speaker.put(req.turn_id, pcm, rate, req.is_last)

    def cleanup(self) -> None:
        if self.speaker is not None:
            self.speaker.close()
            self.speaker.join(timeout=2.0)
            self.speaker = None


if __name__ == "__main__":
    from config import load_config

    assert rate_string(10) == "+10%" and rate_string(-15) == "-15%" and rate_string(0) == "+0%"
    assert len(pcm_to_samples(b"\x01\x00\x02\x00\x03")) == 2
    # SSML temizliği ve ritim planı
    assert strip_ssml('Merhaba<break time="200ms"/> dünya <prosody rate="+5%">tamam</prosody>') == "Merhaba dünya tamam"
    cl = plan_clauses("Bak şimdi, bu çok basit, değil mi?", 0)
    assert [c.text for c in cl] == ["Bak şimdi,", "bu çok basit,", "değil mi?"], cl
    assert [c.pause_ms for c in cl] == [180, 180, 320]                          # virgülde kısa, cümle sonunda uzun nefes
    assert cl[0].pitch_hz == 4 and cl[0].rate_pct == -6 and cl[2].pitch_hz == 6  # vurgulu açılış, soru sonu yukarı perde
    one = plan_clauses("Tamam.", 10)
    assert len(one) == 1 and one[0].pause_ms == 320 and one[0].pitch_hz == -2 and one[0].rate_pct == 10
    assert len(plan_clauses("a b, c d, e f, g h, i j, k l", 0)) == 4 and plan_clauses("<br/>", 0) == []
    assert [c.text for c in plan_clauses("Evet, tamam, olur bu iş.", 0)] == ["Evet, tamam,", "olur bu iş."]   # tek sözcükler yapışır
    assert len(silence_pcm(180, 24000)) == 2 * 4320
    quiet = np.zeros(2000, dtype=np.int16)
    loud = np.concatenate([quiet, np.full(500, 3000, dtype=np.int16), quiet]).tobytes()
    assert len(trim_silence(loud, 24000)) // 2 == 500 + 2 * 600                     # kenarlarda 25 ms (600 örnek) pay kalır
    assert trim_silence(quiet.tobytes(), 24000) == quiet.tobytes()
    engine = TtsEngine(load_config().tts)
    for offline in (False, True):
        name = "çevrimdışı" if offline else "edge-tts"
        try:
            pcm, sr = engine.synthesize("Merhaba, bu bir deneme.", 0, offline_only=offline)
            print(f"{name} sentez: {len(pcm) / 2 / sr:.1f} sn ses")
            assert len(pcm) > 1000
        except Exception as exc:
            print(f"{name} sentez atlandı: {exc}")
            continue
        try:
            import sounddevice as sd

            sd.play(pcm_to_samples(pcm), sr)
            sd.wait()
            print(f"{name} ses hoparlörden çalındı.")
        except Exception as exc:
            print(f"{name} ses çalınamadı: {exc}")
    print("tts testi tamamlandı.")
