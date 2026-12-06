"""Konuşma tanıma: birincil Groq Whisper (ApiKeyManager üzerinden), yedek Google (speech_recognition).

Ses yalnızca döküm için ağa gider; diske yazılmaz.

Test: ai_tutor klasöründeyken `python -m brain.stt` (ağ gerektirmeyen kısımlar sınanır)
"""
from __future__ import annotations

import io
import re
import wave

from brain.groq_client import AllRestingError, GroqClient, GroqError, NetworkError, NoKeysError
from brain.text_utils import normalize_tr
from config import SttCfg
from utils.logger import get_logger

log = get_logger("stt")

# Whisper, sessiz/gürültülü kayıtlarda bu tür "hayalet" cümleler uydurabilir.
_HALLUCINATIONS = {
    "altyazı m k", "altyazı", "izlediğiniz için teşekkürler", "izlediğiniz için teşekkür ederim",
    "abone olmayı unutmayın", "teşekkürler", "bir sonraki videoda görüşmek üzere", "iyi seyirler",
    "sesli betimleme", "amara org topluluğu tarafından hazırlanan altyazılar",
}


# --------------------------------------------------------------------------- fonetik terim düzeltici
# Türkçe sesli okunuştan bozulan uygulama/site adları -> doğru yazılış. Kök + isteğe bağlı Türkçe ek yakalanır:
# "yutupta" -> "YouTube'ta", "krom'u" -> "Chrome'u". Çok sözcüklü kalıplar kısa kalıplardan önce gelir.
_SFX = r"(?:['’]?(?P<sfx>[a-zçğıöşü]{1,4}))?\b"
_YT = r"(?:yutube|yutup|yutub|youtube|you tube|yutuv|yutuup|yu tup)"
_TERMS = [
    ("NotebookLM", r"\bno+t\s?e?b(?:o+|u|ü)k\s?(?:l\.?\s?m|el\s?em|elm)"),
    ("YouTube Music", r"\b" + _YT + r"\s+(?:m[uü]zi[kğ]|music|myuzik)"),
    ("YouTube", r"\b" + _YT),
    ("Chrome", r"\b(?:google\s+)?(?:çrom|çorm|crom|krom|kırom|chrom|kirom)(?:e)?"),
    ("Spotify", r"\b(?:sıpotifay|sipotifay|spotifay|spotifai|spotifi|spotify|spoti)"),
    ("VS Code", r"\b(?:vs|vi\s?es|ve\s?es|vee\s?es)\s+(?:kod|code|kot)"),
    ("GitHub", r"\b(?:git\s?hub|githab|gitub|git\s?hab|gıthab|gıt\s?hab)"),
    ("ChatGPT", r"\b(?:çet\s?(?:gpt|jpt|cpt)|chat\s?(?:gpt|jpt)|çat\s?gpt)"),
    ("Google Drive", r"\b(?:gugıl|google|gugil)\s+(?:drive|draiv|drayv)"),
]
_TERM_RES = [(canon, re.compile(pat + _SFX, re.IGNORECASE)) for canon, pat in _TERMS]


def normalize_transcript(text: str) -> str:
    """Whisper çıktısındaki bozuk uygulama/site/teknik terimleri doğru yazılışa çevirir (komut çözücüden önce çalışır)."""
    if not text:
        return text
    for canon, rx in _TERM_RES:
        text = rx.sub(lambda m, c=canon: c + (f"'{m.group('sfx')}" if m.group("sfx") else ""), text)
    return text


def pcm_to_wav(pcm: bytes, sample_rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return buf.getvalue()


def is_hallucination(text: str) -> bool:
    return normalize_tr(text) in _HALLUCINATIONS


class Transcriber:
    def __init__(self, client: GroqClient, cfg: SttCfg) -> None:
        self.client = client
        self.cfg = cfg

    def transcribe(self, pcm: bytes, sample_rate: int) -> str:
        """Boş string: konuşma yok/çok kısa. NetworkError: hem Groq hem Google'a ulaşılamadı."""
        seconds = len(pcm) / 2.0 / sample_rate
        if seconds < self.cfg.min_seconds:
            return ""
        text = ""
        groq_failed = False
        try:
            text = self.client.transcribe(pcm_to_wav(pcm, sample_rate), self.cfg.language, self.cfg.hint)
        except (AllRestingError, NoKeysError, GroqError, NetworkError) as exc:
            groq_failed = True
            log.warning("Groq Whisper kullanılamadı (%s); Google yedeğine geçiliyor.", type(exc).__name__)
        if groq_failed:
            text = self._google(pcm, sample_rate)
        text = text.strip()
        if not text or is_hallucination(text) or self._echoes_hint(text):
            return ""
        return normalize_transcript(text)

    def _echoes_hint(self, text: str) -> bool:
        """Whisper sessiz kayıtta ipucu metnini aynen geri verebilir; bunu konuşma sayma."""
        t, hint = normalize_tr(text), normalize_tr(self.cfg.hint)
        return bool(hint) and len(t) >= 12 and t in hint

    def _google(self, pcm: bytes, sample_rate: int) -> str:
        import speech_recognition as sr

        recognizer = sr.Recognizer()
        audio = sr.AudioData(pcm, sample_rate, 2)
        try:
            return recognizer.recognize_google(audio, language=self.cfg.google_language)
        except sr.UnknownValueError:
            return ""
        except sr.RequestError as exc:
            raise NetworkError(f"Google STT erişilemedi: {exc}") from exc


if __name__ == "__main__":
    # Ağ gerektirmeyen testler
    wav = pcm_to_wav(b"\x00\x00" * 16000, 16000)
    with wave.open(io.BytesIO(wav)) as w:
        assert w.getframerate() == 16000 and w.getnframes() == 16000 and w.getnchannels() == 1
    assert is_hallucination("Altyazı M.K.") and is_hallucination("İzlediğiniz için teşekkürler!")
    assert not is_hallucination("Bu döngü ne yapıyor?")

    from config import load_config

    class FakeClient:
        def __init__(self, result):
            self.result = result

        def transcribe(self, wav_bytes, language, prompt=""):
            if isinstance(self.result, Exception):
                raise self.result
            return self.result

    cfg = load_config().stt
    one_sec = b"\x01\x00" * 16000
    assert Transcriber(FakeClient("Merhaba hocam"), cfg).transcribe(one_sec, 16000) == "Merhaba hocam"
    assert Transcriber(FakeClient("Merhaba"), cfg).transcribe(b"\x00\x00" * 1600, 16000) == ""   # 0,1 sn: atılır
    assert Transcriber(FakeClient("Altyazı M.K."), cfg).transcribe(one_sec, 16000) == ""
    N = normalize_transcript
    cases = {
        "nootbook lm'e gir": "NotebookLM'e gir", "notbuk lm aç": "NotebookLM aç", "notebook lm'de ders aç": "NotebookLM'de ders aç",
        "Notebook LM": "NotebookLM", "notebook elem'i aç": "NotebookLM'i aç",
        "yutup müzikte lofi çal": "YouTube Music'te lofi çal", "youtube muzik aç": "YouTube Music aç",
        "YouTube Music'te Sezen Aksu": "YouTube Music'te Sezen Aksu", "yutup'ta ders izle": "YouTube'ta ders izle",
        "yutubu aç": "YouTube'u aç", "youtube'da lofi çal": "YouTube'da lofi çal",
        "çrom'u aç": "Chrome'u aç", "krom aç": "Chrome aç", "krome geç": "Chrome geç",
        "spoti'yi aç": "Spotify'yi aç", "sıpotifay çal": "Spotify çal",
        "vs kod aç": "VS Code aç", "vi es kod'u aç": "VS Code'u aç",
        "githab'a gir": "GitHub'a gir", "git hub aç": "GitHub aç", "çet gpt aç": "ChatGPT aç",
        "Bu döngü ne yapıyor": "Bu döngü ne yapıyor", "yutmak istiyorum": "yutmak istiyorum",
        "notu defterime ekle": "notu defterime ekle", "sekmeyi kapat": "sekmeyi kapat", "": "",
    }
    for src, want in cases.items():
        assert N(src) == want, (src, N(src), want)
    assert Transcriber(FakeClient("yutup müzikte lofi çal"), cfg).transcribe(one_sec, 16000) == "YouTube Music'te lofi çal"
    for term in ("NotebookLM", "YouTube Music", "VS Code", "GitHub", "ChatGPT", "Google Drive"):
        assert term in cfg.hint, term
    print("stt testi geçti.")
