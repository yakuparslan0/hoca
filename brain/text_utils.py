"""Metin yardımcıları: Türkçe normalleştirme, yerel sesli komutlar, ekran-ilgisi kararı,
akıştan cümle bölme ve TTS için metin temizleme.

Test: ai_tutor klasöründeyken `python -m brain.text_utils`
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional

from core.shared_state import Mode

_TR_MAP = str.maketrans({"İ": "i", "I": "ı"})


def normalize_tr(text: str) -> str:
    """Türkçe'ye uygun küçük harf + noktalama temizliği + boşluk sadeleştirme."""
    t = text.translate(_TR_MAP).lower()
    t = re.sub(r"[^\w\s]", " ", t, flags=re.UNICODE)
    return re.sub(r"\s+", " ", t).strip()


# --------------------------------------------------------------------------- sesli komutlar
@dataclass
class VoiceCommand:
    kind: str                    # mode | dnd | dismiss | shutdown | help
    mode: Optional[Mode] = None


_MODE_PHRASES = {
    Mode.SLOW: ("yavaş anlat", "yavaşça anlat", "tane tane", "yavaş mod", "daha yavaş anlat"),
    Mode.STREET: ("samimi mod", "samimi anlat", "samimi konuş", "arkadaş gibi anlat"),
    Mode.EXAM: ("özet geç", "özetle geç", "sınav modu", "özet mod", "kısa özet geç"),
}
_DND_PHRASES = ("beni rahatsız etme", "rahatsız etme", "beni rahat bırak")
# Asistanın kendisini kapatma (boşluksuz karşılaştırılır: "Asistan'ı kapat" -> "asistanıkapat")
_SHUTDOWN_PHRASES = ("asistanıkapat", "asistankapan", "asistanikapat", "kendinikapat", "hocayıkapat", "hocakapan",
                     "hocakapat", "asistanısonlandır", "asistandançık", "asistanıkapatabilirsin", "kendinikapatabilirsin")
_HELP_PHRASES = ("neleryapabilirsin", "neleryapabiliyorsun", "neyapabilirsin", "neyapabiliyorsun", "komutlarınneler",
                 "hangikomutlar", "nelerebiliyorsun")
_DISMISS_PHRASES = ("yok iyiyim", "sorun yok", "iyiyim", "gerek yok", "takılmadım", "bir şey yok", "yok bir şey")


def detect_voice_command(text: str, proactive_recent: bool = False) -> Optional[VoiceCommand]:
    """Sesli komutları LLM'e gitmeden yerelde yakalar.

    'Yok iyiyim' gibi yanıtlar yalnızca yakın zamanda proaktif bir soru sorulduysa komut sayılır."""
    t = normalize_tr(text)
    if not t:
        return None
    compact = t.replace(" ", "")
    if any(p in compact for p in _SHUTDOWN_PHRASES):
        return VoiceCommand("shutdown")
    if any(p in compact for p in _HELP_PHRASES):
        return VoiceCommand("help")
    for phrase in _DND_PHRASES:
        if phrase in t:
            return VoiceCommand("dnd")
    for mode, phrases in _MODE_PHRASES.items():
        if any(p in t for p in phrases):
            return VoiceCommand("mode", mode)
    if proactive_recent and len(t.split()) <= 6 and any(p in t for p in _DISMISS_PHRASES):
        return VoiceCommand("dismiss")
    return None


# --------------------------------------------------------------------------- ekran ilgisi
_SCREEN_WORDS = {
    "şu", "şunu", "şuna", "şunda", "şurada", "şuradaki", "şundan", "burada", "buradaki", "ekran", "ekranda",
    "ekrandaki", "ekranımda", "ekrana", "ekranı", "anlamadım", "anlamıyorum",
    # işaret sözcükleri: "bu ne", "bunu açıkla", "şurası" çoğunlukla ekrandaki bir şeyi gösterir
    "bu", "bunu", "bunun", "buna", "bunlar", "bunları", "burası", "burayı", "buraya", "şurası", "şurayı", "şunlar",
    "bak", "bakar", "baksana", "bakabilir", "oku", "okur", "okusana", "görüyor", "görüyorsun", "görebiliyor",
    "yazıyor", "yazan", "satır", "satırı", "satırda", "sayfa", "sayfada", "sayfayı", "kod", "kodu", "kodda",
    "hata", "hatayı", "soru", "soruyu", "soruda", "grafik", "tablo", "resim", "resimde", "şekil", "şekilde",
}
_SELECTION_RE = re.compile(r"\b(seçtiğim|seçtiklerim\w*|seçili\w*|seçilen\w*|seçmiş olduğum|işaretlediğim\w*|işaretli\w*|"
                           r"vurguladığım\w*)\b")
_CLIPBOARD_RE = re.compile(r"\b(kopyaladığım\w*|panoda\w*|panoya\w*|kopyalanan\w*)\b")


def wants_selection(text: str) -> Optional[str]:
    """'Seçtiğim kısmı açıkla' -> 'selection'; 'kopyaladığım metni özetle' -> 'clipboard'; değilse None."""
    t = normalize_tr(text)
    if _CLIPBOARD_RE.search(t):
        return "clipboard"
    if _SELECTION_RE.search(t):
        return "selection"
    return None
_SCREEN_PHRASES = (
    "bu kod", "bu fonksiyon", "bu döngü", "bu satır", "bu soru", "bu hata", "bu kısım", "bu cümle", "bu formül",
    "bu şekil", "bu grafik", "bu ifade", "bu denklem", "bu sayfa", "bu program", "bu bölüm",
)


def needs_screen(text: str, seconds_since_last_screen: Optional[float], reuse_window: float = 60.0) -> bool:
    """Ayrı bir LLM çağrısı olmadan: anahtar kelime + 'son 60 sn içinde ekran gönderildi mi' kuralı."""
    t = normalize_tr(text)
    words = set(t.split())
    if words & _SCREEN_WORDS or any(p in t for p in _SCREEN_PHRASES):
        return True
    # Ekran yakın zamanda paylaşıldıysa kısa takip soruları ("peki neden?") hâlâ ekranla ilgilidir
    recent = seconds_since_last_screen is not None and seconds_since_last_screen < reuse_window
    return recent and len(words) <= 6


# Kullanıcı kendisini / odasını / hareketini soruyor: ekran değil KAMERA karesi gerekir
_CAMERA_RE = re.compile(
    r"\bbeni (?:görüyor|görebiliyor|görür|görebil)\w*|\bne yapıyorum\b|\bne yaptığımı\b|\bnasıl görünüyorum\b|"
    r"\belimde(?:ki)?\b|\belimi(?:n)?\b.*\b(?:gör|bak|nedir|ne)\w*|\bsağa sola\b|\bel salla\w*|\bkameraya?\s+bak\w*|"
    r"\bkamerada\b|\bne giyiyorum\b|\bodam(?:da|ı|ın)?\b|\barkamda\b|\bhareketlerimi\w*|\bhareketimi\w*|\bbana bak\w*|"
    r"\byüzüme bak\w*|\bşu an ne yapıyorum\b|\bburada kimse var mı\b|\bnerede(?:yim| oturuyorum)\b")


def needs_camera(text: str) -> bool:
    """'beni görüyor musun', 'elimdeki ne', 'ne yapıyorum' gibi kamerayı işaret eden sorular."""
    return bool(_CAMERA_RE.search(normalize_tr(text)))


_NAME_STOP = {"benim", "adım", "adim", "ismim", "ben", "bana", "de", "diye", "diyebilirsin", "diyebilirsiniz", "dersin",
              "deyin", "hitap", "et", "edebilirsin", "olsun", "lütfen", "evet", "tamam", "merhaba", "selam", "hoca", "hocam",
              "sen", "beni", "çağır", "çağırabilirsin", "adımla", "ismimle", "ismin", "adın", "benimki", "şey", "yani",
              "ya", "efendim", "bir", "ise", "dır", "dir", "ım", "im", "yım", "yim", "dur", "ismimi", "adımı"}


def _title_tr(word: str) -> str:
    first = {"i": "İ", "ı": "I"}.get(word[0], word[0].upper())
    return first + word[1:].lower().replace("I", "ı").replace("İ", "i")


def extract_name(text: str) -> str:
    """'Bana Yakup diyebilirsin' -> 'Yakup'. Anlaşılamazsa (boş / 3+ kelime / ses tekrarı) boş döner."""
    words = [w for w in re.split(r"[^\wçğıöşüÇĞİÖŞÜ'’-]+", text) if w]
    words = [re.sub(r"['’].*$", "", w) for w in words]            # "Yakup'a" -> "Yakup"
    kept = [w for w in words if w and normalize_tr(w) not in _NAME_STOP and not w.isdigit()]
    if not kept or len(kept) > 2 or any(len(w) > 20 for w in kept):
        return ""
    return " ".join(_title_tr(w) for w in kept)


_STUCK_MARKERS = ("anlamadım", "anlamıyorum", "hala", "hâlâ", "yine", "olmadı", "çözemedim", "kafam karıştı", "bir daha")


def is_stuck_again(text: str) -> bool:
    """Kullanıcı yeniden takıldığını söylüyor mu? (Cevabı artık açıkça anlatmak için)"""
    t = normalize_tr(text)
    return any(normalize_tr(m) in t for m in _STUCK_MARKERS)


# --------------------------------------------------------------------------- TTS metni
_EMOJI = re.compile("[\U00010000-\U0010ffff☀-➿️]", flags=re.UNICODE)


def clean_for_tts(text: str) -> str:
    """Model markdown/emoji üretse bile sesli okunmaya uygun düz metne çevirir."""
    t = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    t = re.sub(r"https?://\S+", " ", t)
    t = _EMOJI.sub("", t)
    t = re.sub(r"[`*#_>~|]", "", t)
    t = re.sub(r"^\s*[-•]\s+", "", t, flags=re.MULTILINE)
    return re.sub(r"\s+", " ", t).strip()


class SentenceSplitter:
    """Akan metni cümle sınırlarında böler. İlk cümle gecikmeyi azaltmak için daha kısa olabilir."""

    _END = re.compile(r"([.!?…]+[\"')\]]*)(\s+|$)")

    def __init__(self, min_first: int = 8, min_next: int = 18, max_len: int = 220) -> None:
        self.buf = ""
        self.count = 0
        self.min_first, self.min_next, self.max_len = min_first, min_next, max_len

    def _min(self) -> int:
        return self.min_first if self.count == 0 else self.min_next

    def feed(self, delta: str) -> List[str]:
        self.buf += delta
        out: List[str] = []
        while True:
            cut = None
            for m in self._END.finditer(self.buf):
                # Satır sonundaki nokta henüz kesin değil (sonraki parça gelebilir): boşluk şart
                if m.group(2) == "" and m.end() == len(self.buf):
                    break
                if m.end(1) >= self._min():
                    cut = m.end()
                    break
            if cut is None and "\n" in self.buf:
                idx = self.buf.index("\n")
                if idx >= self._min():
                    cut = idx + 1
            if cut is None and len(self.buf) > self.max_len:
                pos = max(self.buf.rfind(",", 0, self.max_len), self.buf.rfind(" ", 0, self.max_len))
                cut = pos + 1 if pos > 40 else self.max_len
            if cut is None:
                break
            sentence, self.buf = self.buf[:cut].strip(), self.buf[cut:]
            if sentence:
                out.append(sentence)
                self.count += 1
        return out

    def flush(self) -> List[str]:
        rest, self.buf = self.buf.strip(), ""
        if rest:
            self.count += 1
            return [rest]
        return []


if __name__ == "__main__":
    assert normalize_tr("İyiyim, ISIRDI!") == "iyiyim ısırdı"
    assert detect_voice_command("Yavaş anlat lütfen").mode == Mode.SLOW
    assert detect_voice_command("Samimi mod olsun").mode == Mode.STREET
    assert detect_voice_command("Özet geç.").mode == Mode.EXAM
    assert detect_voice_command("Beni rahatsız etme").kind == "dnd"
    assert detect_voice_command("Yok, iyiyim", proactive_recent=True).kind == "dismiss"
    assert detect_voice_command("Yok, iyiyim", proactive_recent=False) is None
    assert detect_voice_command("Bu döngü ne yapıyor?") is None
    assert detect_voice_command("Asistan'ı kapat.").kind == "shutdown"
    assert detect_voice_command("Tamam Hoca, kendini kapat artık").kind == "shutdown"
    assert detect_voice_command("Chrome'u kapat") is None
    assert detect_voice_command("Hoca sen neler yapabilirsin?").kind == "help"

    assert wants_selection("Seçtiğim satırları açıklar mısın?") == "selection"
    assert wants_selection("kopyaladığım metni özetle") == "clipboard" and wants_selection("türev nedir") is None
    assert needs_screen("bunu açıklar mısın", None) and needs_screen("şu hataya bak", None)
    assert needs_screen("Ekrandaki bu döngü ne yapıyor?", None)
    assert needs_screen("şunu anlamadım", None)
    assert not needs_screen("Pisagor teoremi nedir?", None)
    assert needs_screen("peki neden?", 20.0)           # kısa takip sorusu, ekran yakın zamanda paylaşıldı
    assert not needs_screen("peki neden?", 300.0)
    assert is_stuck_again("hâlâ anlamadım") and not is_stuck_again("türev nedir")

    assert clean_for_tts("**Merhaba** 😊 `x` kodu ```print(1)``` bak https://a.b") == "Merhaba x kodu bak"

    sp = SentenceSplitter()
    got: List[str] = []
    for chunk in ["Merhaba Yakup", ". Bu döngü 1'den", " 10'a kadar sayıyor. Tamam", " mı? Peki", " devam edelim."]:
        got += sp.feed(chunk)
    got += sp.flush()
    # Kısa cümleler (min_next altı) bir sonrakiyle birleşir: TTS'te kesik kesik konuşmayı önler
    assert got == ["Merhaba Yakup.", "Bu döngü 1'den 10'a kadar sayıyor.", "Tamam mı? Peki devam edelim."], got
    sp2 = SentenceSplitter()
    assert sp2.feed("Örn. kısa") == [] and sp2.flush() == ["Örn. kısa"]
    for q in ("beni görüyor musun", "Şu an ne yapıyorum", "elimdeki ne", "sağa sola bakıyorum görüyor musun",
              "elimi sallıyorum gördün mü elimi", "kameraya bak", "odamda ne var", "nasıl görünüyorum"):
        assert needs_camera(q), q
    for q in ("Bu döngü ne yapıyor", "hareket denklemi nedir", "elimizdeki veri kümesi", "ekranda ne var", "Pisagor teoremi"):
        assert not needs_camera(q), q
    for said, want in (("Yakup", "Yakup"), ("Bana Yakup diyebilirsin.", "Yakup"), ("Benim adım ayşe", "Ayşe"),
                       ("ismim İlker", "İlker"), ("İpek'e hitap et", "İpek"), ("Ayşe Nur", "Ayşe Nur"),
                       ("evet tamam", ""), ("", ""), ("bu çok uzun bir cümle ve isim değil", "")):
        assert extract_name(said) == want, (said, extract_name(said), want)
    print("text_utils testi geçti.")
