"""Konuşma hafızası: son N tur tutulur, aşan eski turlar tek paragraf özete sıkıştırılır.
Görüntüler geçmişe eklenmez; yalnızca "o anda ekranda şu vardı" biçiminde kısa bir metin notu eklenir.

Test: ai_tutor klasöründeyken `python -m brain.memory`
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Callable, List, Optional

from utils.logger import get_logger

log = get_logger("memory")

_COMPRESS_SLACK = 4   # her turda değil, sınırı bu kadar aşınca toplu sıkıştır (LLM çağrısı sayısını azaltır)


@dataclass
class Turn:
    user: Optional[str]       # None: proaktif (yalnızca asistan konuştu)
    assistant: str


def first_sentence(text: str, limit: int = 140) -> str:
    for i, ch in enumerate(text):
        if ch in ".!?" and i >= 10:
            return text[: i + 1].strip()[:limit]
    return text.strip()[:limit]


class ConversationMemory:
    def __init__(self, max_turns: int = 10) -> None:
        self.max_turns = max_turns
        self.summary = ""
        self._turns: List[Turn] = []
        self._lock = threading.Lock()
        self._compressing = False

    def add_turn(self, user_text: str, assistant_text: str, screen_shared: bool = False) -> None:
        """screen_shared=True ise kullanıcı mesajına kısa bir ekran notu eklenir (görüntü değil)."""
        note = ""
        if screen_shared:
            note = f" [O anda ekranda şu vardı (özet): {first_sentence(assistant_text)}]"
        with self._lock:
            self._turns.append(Turn(user_text + note, assistant_text))

    def add_assistant_only(self, assistant_text: str) -> None:
        with self._lock:
            self._turns.append(Turn(None, assistant_text))

    def messages(self) -> List[dict]:
        """Sohbet modeline verilecek geçmiş mesajlar (özet ayrıca `summary` alanında)."""
        with self._lock:
            out: List[dict] = []
            for t in self._turns[-self.max_turns:]:
                if t.user is not None:
                    out.append({"role": "user", "content": t.user})
                out.append({"role": "assistant", "content": t.assistant})
            return out

    def turn_count(self) -> int:
        with self._lock:
            return len(self._turns)

    def _needs_compression(self) -> bool:
        return len(self._turns) > self.max_turns + _COMPRESS_SLACK

    def compress(self, summarizer: Callable[[str], str]) -> bool:
        """Sınırı aşan eski turları (ve mevcut özeti) tek paragrafa sıkıştırır. Sıkıştırma yapıldıysa True."""
        with self._lock:
            if not self._needs_compression() or self._compressing:
                return False
            self._compressing = True
            old = self._turns[: len(self._turns) - self.max_turns]
            prev_summary = self.summary
        try:
            lines = [f"Önceki özet: {prev_summary}"] if prev_summary else []
            for t in old:
                if t.user is not None:
                    lines.append(f"Kullanıcı: {t.user}")
                lines.append(f"Hoca: {t.assistant}")
            try:
                new_summary = summarizer("\n".join(lines)).strip()
            except Exception as exc:
                log.warning("Özetleme başarısız (%s); kaba özet kullanılıyor.", exc)
                new_summary = ""
            if not new_summary:
                new_summary = " ".join(lines)[-600:]
            with self._lock:
                self.summary = new_summary
                del self._turns[: len(old)]
            return True
        finally:
            with self._lock:
                self._compressing = False

    def compress_async(self, summarizer: Callable[[str], str]) -> None:
        """Yanıtı geciktirmemek için arka planda sıkıştırır."""
        with self._lock:
            if not self._needs_compression() or self._compressing:
                return
        threading.Thread(target=self.compress, args=(summarizer,), daemon=True, name="MemoryCompress").start()


if __name__ == "__main__":
    mem = ConversationMemory(max_turns=10)
    for i in range(14):
        mem.add_turn(f"soru {i}", f"Cevap numarası {i} burada bitiyor.", screen_shared=(i == 3))
    assert mem.turn_count() == 14 and len(mem.messages()) == 20     # eşik içinde: sıkıştırma yok
    assert not mem.compress(lambda s: "özet")
    mem.add_turn("soru 14", "Cevap 14 burada bitiyor.")
    assert mem.compress(lambda s: "Önceki konuşmanın kısa özeti.")
    assert mem.turn_count() == 10 and mem.summary.startswith("Önceki")
    assert mem.messages()[0]["content"].startswith("soru 5")
    # Özetleyici çökerse kaba özetle devam
    for i in range(20):
        mem.add_assistant_only(f"Proaktif cümle {i} tamam.")
    def boom(_: str) -> str:
        raise RuntimeError("ağ yok")
    assert mem.compress(boom) and mem.summary
    # Ekran notu görüntü değil kısa metindir
    m2 = ConversationMemory()
    m2.add_turn("bu ne?", "Ekranda bir for döngüsü görüyorum. Toplam hesaplıyor.", screen_shared=True)
    assert "ekranda şu vardı" in m2.messages()[0]["content"] and "for döngüsü" in m2.messages()[0]["content"]
    print("memory testi geçti.")
