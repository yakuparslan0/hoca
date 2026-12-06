"""Yerel komut çözücü: sık kullanılan Türkçe komutları MODELE SORMADAN eylem çağrılarına çevirir.

Neden: her komut için büyük bir model çağrısı yapmak hem yavaş hem de Groq dakikalık limitini (TPM) dolduruyordu.
Burada çözülebilen komutlar anında çalışır; çözülemeyenler (None) eskisi gibi modele gider.

Desteklenen kalıplar (cümlede "ve", "sonra", "ardından" ile art arda da yazılabilir):
  aç ........ "Chrome'u aç", "YouTube'u aç", "indirilenler klasörünü aç"
  kapat ..... "sekmeyi kapat" (yalnızca sekme), "pencereyi kapat", "Chrome'u kapat", "Spotify'ı kapat"
  geç ....... "Discord'a geç", "sonraki sekmeye geç"
  çal/ara ... "YouTube'da Koray Avcı çal", "Google'da türev ara", "X yaz" (imlecin olduğu yere)
  tuşlar .... "kopyala", "yapıştır", "yeni sekme aç", "yenile", "geri git", "enter'a bas", "aşağı kaydır"
  diğer ..... "ekranı kilitle", "pencereyi küçült", "25 dakika sonra hatırlat", "not al", "tıkla"

Test: ai_tutor klasöründeyken `python -m actions.local_parser`
"""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

from actions.windows_api import NOTE_WEB_APPS
from brain.text_utils import normalize_tr

Call = Tuple[str, dict]

_FILLERS = {"hoca", "hocam", "lütfen", "şimdi", "bana", "benim", "için", "bir", "bi", "tamam", "peki", "hadi", "haydi",
            "yakup", "sen", "bak", "şey", "yani", "da", "de", "ya", "ki", "rica", "ederim", "etsem"}
_POLITE = {"mısın", "misin", "musun", "müsün", "mi", "mı", "mu", "mü", "sana", "sene", "ver", "verir", "bakalım",
           "etsen", "edebilir", "eder", "yapar", "yapabilir", "yapsana", "olur", "olurmu", "mısınız", "misiniz"}
_SEP_RE = re.compile(r"\s*(?:,|\bve sonra\b|\bardından\b|\bsonrasında\b|\bondan sonra\b|\bdaha sonra\b|\bsonra\b)\s*")


def _fm(tok: str, pattern: str) -> bool:
    return re.fullmatch(pattern, tok) is not None


_V_OPEN = r"aç(?:ar|sana|sene|ıver\w*|abilir\w*|alım|ın|arsan|arsın|ıyor)?"
_V_CLOSE = r"kapa(?:t\w*|)"
_V_SWITCH = r"geç(?:er|ebilir\w*|sene|iver\w*|elim|sin|iş)?"
_V_SEARCH = r"ara(?:r|sana|sene|t\w*|yabilir\w*|ştır\w*)?"
_V_PLAY = r"(?:çal(?:ar|sana|sene|ıver\w*|abilir\w*|alım)?|oynat\w*)"
_V_TYPE = r"yaz(?:ar|sana|sene|ıver\w*|abilir\w*)?"
_V_CLICK = r"tıkla\w*"
_V_PRESS = r"bas(?:ar|sana|sene|abilir\w*)?"
_KEYNAMES = {"enter": "enter", "entır": "enter", "giriş": "enter", "escape": "esc", "esc": "esc", "boşluk": "space",
             "space": "space", "tab": "tab", "sekme": "tab", "delete": "delete", "sil": "delete", "silme": "delete",
             "backspace": "backspace", "f5": "f5", "kontrol": "ctrl", "ctrl": "ctrl", "alt": "alt", "shift": "shift"}
_FOLDER_WORDS = {"masaüstü", "masaüstünü", "belgeler", "belgelerim", "indirilenler", "indirilenleri", "resimler",
                 "müzik", "müziklerim", "videolar", "videolarım"}
_OTHER_VERBS = {"çalıştır", "çalıştırır", "başlat", "başlatır", "sil", "indir", "gönder", "paylaş", "kur", "yükle", "güncelle",
                "çevir", "hesapla", "çöz", "göster", "oku", "bul", "gir", "girer", "git", "gider"}
_NUM_WORDS = {"bir": 1, "iki": 2, "üç": 3, "dört": 4, "beş": 5, "altı": 6, "yedi": 7, "sekiz": 8, "dokuz": 9, "on": 10,
              "onbeş": 15, "yirmi": 20, "otuz": 30, "kırk": 40, "elli": 50, "altmış": 60}


def _clean_tokens(raw: str) -> List[Tuple[str, str]]:
    """(orijinal, normalize) çiftleri; kesme işaretinden sonraki ek atılır ("Chrome'u" -> "Chrome")."""
    raw = re.sub(r"['’`´]\w*", "", raw)
    out = []
    for r in raw.split():
        n = normalize_tr(r)
        if n:
            out.append((re.sub(r"[^\w\-.]", "", r), n))
    return out


def _strip_edges(toks: List[Tuple[str, str]]) -> List[Tuple[str, str]]:
    while toks and (toks[0][1] in _FILLERS):
        toks = toks[1:]
    while toks and (toks[-1][1] in _FILLERS or toks[-1][1] in _POLITE):
        toks = toks[:-1]
    return toks


def _obj(toks: List[Tuple[str, str]], drop=()) -> str:
    return " ".join(o for o, n in toks if n not in drop and n not in _FILLERS).strip()


def page_target(raw: str) -> str:
    """'not defterimden Fizik aç' -> 'Fizik': sayfa içinde tıklanacak yazı (not/defter/fiil kelimeleri atılır)."""
    toks = _strip_edges(_clean_tokens(raw))
    keep = [o for o, n in toks
            if not re.fullmatch(r"not|notlar\w*|defter\w*|windows|notepad|benim|bana|boş|içinden|içindeki|içinde|ve|ile|şu|şunu|bunu|bu|oradan", n)
            and not _fm(n, _V_OPEN) and n not in _FILLERS and n not in _POLITE]
    return " ".join(keep).strip()


_YTM_ROOT = r"youtube (?:music|müzi\w*)"


# --------------------------------------------------------------------------- hatırlatıcı
def _parse_reminder(text: str) -> Optional[Call]:
    t = normalize_tr(text)
    if not re.search(r"\b(hatırlat\w*|zamanlayıcı\w*|alarm\w*|geri sayım\w*)", t):
        return None
    m = re.search(r"(\d+(?:[.,]\d+)?|yarım|\w+)\s*(dakika\w*|dk|saniye\w*|sn|saat\w*)", t)
    if not m:
        return None
    num = m.group(1)
    if num == "yarım":
        value = 0.5
    elif re.fullmatch(r"\d+(?:[.,]\d+)?", num):
        value = float(num.replace(",", "."))
    elif num in _NUM_WORDS:
        value = float(_NUM_WORDS[num])
    else:
        return None
    unit = m.group(2)
    minutes = value * 60 if unit.startswith("saat") else value / 60 if unit.startswith(("saniye", "sn")) else value
    rest = (t[:m.start()] + " " + t[m.end():])
    rest = re.sub(r"\b(sonra|hatırlat\w*|zamanlayıcı\w*|alarm\w*|geri sayım\w*|kur\w*|ayarla\w*|bana|beni|bir)\b", " ", rest)
    msg = re.sub(r"\s+", " ", rest).strip()
    return "set_reminder", ({"minutes": minutes, "message": msg} if msg else {"minutes": minutes})


# --------------------------------------------------------------------------- tek cümlecik
def parse_clause(clause: str, fast_path=None, context: str = "") -> Optional[List[Call]]:
    """context: ön plandaki web uygulamasının anahtarı ("notebooklm", "youtube"...; yoksa "")."""
    raw = clause.strip()
    if not raw:
        return None
    if fast_path is not None:
        fp = fast_path(raw)
        if fp is not None:
            return [fp]
    toks = _strip_edges(_clean_tokens(raw))
    if not toks:
        return None
    norm = " ".join(n for _, n in toks)
    words = [n for _, n in toks]

    # ---- sabit kalıplar
    if re.fullmatch(r"(?:ekranı |bilgisayarı )?kilitle\w*|ekranı kilitle\w*", norm):
        return [("lock_screen", {})]
    if re.search(r"\bhatırlatma\w* (iptal|sil|kaldır)", norm) or re.search(r"\b(alarm\w*|zamanlayıcı\w*) (iptal|kapat)", norm):
        return [("cancel_reminders", {})]
    open_verb = any(_fm(w, _V_OPEN) for w in words)
    if open_verb and re.search(r"\bwindows\b.*\bnot defter\w*|\bnotepad\b", norm):      # yalnızca açıkça istenirse
        return [("open", {"name": "Not Defteri"})]
    if open_verb and re.search(r"\bboş\b.*\bnot defter\w*", norm):
        return None if context in NOTE_WEB_APPS else [("open", {"name": "Not Defteri"})]
    if re.search(r"\b(notlarım\w*|ders defter\w*|defter\w*)\b", norm) and open_verb:
        if context:                                    # web uygulamasındayız: sayfa içi işlem, masaüstü uygulaması değil
            target = page_target(raw)
            if target:
                return [("click_text", {"text": target})]
            if context in NOTE_WEB_APPS:
                return None
        return [("open_notes", {})]
    if re.search(r"\bbugün (ne|neler) (çalıştık|öğrendik|yaptık)\b", norm) or re.search(r"\bbugünü (tekrar|özetle)", norm):
        return [("review_today", {})]
    if re.search(r"\bgüncelleme\w*", norm) and re.search(r"\b(kontrol|bak|aç|göster|denetle)\w*", norm):
        return [("open", {"name": "windows güncelleme"})]                     # sistem erişimi: izin sorusu açma aşamasında
    if re.search(r"\bnot al\w*", norm) or re.search(r"\bnot (et|düş)\w*", norm) or "not alsana" in norm:
        text = re.sub(r"\b(not|al\w*|et\w*|düş\w*|şunu|bunu|onu|şu|bu|diye)\b", " ", norm)
        text = re.sub(r"\s+", " ", text).strip()
        return [("take_note", {"text": text} if text else {})]
    if re.fullmatch(r"(?:yeni )?sekme(?:yi)? (?:aç\w*|oluştur\w*)|yeni sekme", norm):
        return [("press_keys", {"keys": "ctrl+t"})]
    if re.search(r"\b(sonraki|diğer|yan) sekme", norm):
        return [("press_keys", {"keys": "ctrl+tab"})]
    if re.search(r"\bönceki sekme", norm):
        return [("press_keys", {"keys": "ctrl+shift+tab"})]
    if re.fullmatch(r"(?:sayfa\w*|sekme\w*|bunu|şunu)? ?yenile\w*|sayfayı yenile|f5", norm):
        return [("press_keys", {"keys": "f5"})]
    if re.fullmatch(r"geri (?:git|dön|gel)\w*|bir önceki sayfa\w*|önceki sayfa\w*", norm):
        return [("press_keys", {"keys": "alt+left"})]
    if re.fullmatch(r"(?:hepsini|tümünü|hepsi|tüm\w*) seç\w*", norm):
        return [("press_keys", {"keys": "ctrl+a"})]
    if re.fullmatch(r"(?:bunu |şunu |onu |seçileni |seçtiğimi )?kopyala\w*", norm):
        return [("press_keys", {"keys": "ctrl+c"})]
    if re.fullmatch(r"(?:bunu |şunu |onu |buraya )?yapıştır\w*", norm):
        return [("press_keys", {"keys": "ctrl+v"})]
    if re.fullmatch(r"(?:son işlemi |bunu |şunu )?geri al\w*", norm):
        return [("press_keys", {"keys": "ctrl+z"})]
    if re.fullmatch(r"(?:bunu |dosyayı |şunu )?kaydet\w*", norm):
        return [("press_keys", {"keys": "ctrl+s"})]
    if re.fullmatch(r"tam ekran(?: yap\w*| ol\w*)?|(?:pencereyi |bunu )?(?:büyüt\w*|ekranı kapla\w*)", norm):
        return [("window_control", {"action": "maximize"})]
    if re.fullmatch(r"(?:pencereyi |bunu |şunu )?(?:küçült\w*|simge durumuna (?:küçült\w*|al\w*|getir\w*))", norm):
        return [("window_control", {"action": "minimize"})]
    if re.fullmatch(r"(?:pencereyi |bunu )?eski (?:boyut\w*|haline\w*)\w*|pencereyi (?:eski )?(?:boyuta )?getir\w*", norm):
        return [("window_control", {"action": "restore"})]
    if re.fullmatch(r"masaüstüne (?:geç\w*|git\w*|dön\w*)|masaüstünü göster\w*", norm):
        return [("press_keys", {"keys": "cmd+d"})]
    m = re.fullmatch(r"(?:sayfayı |ekranı |biraz |bir miktar |aşağı |yukarı |)*(aşağı|yukarı|alt|üst)\w*(?: kaydır\w*| in\w*| çık\w*)?", norm)
    if re.search(r"\bkaydır\w*|\başağı in\w*", norm) and re.search(r"\b(aşağı|yukarı|alt|üst)", norm):
        down = bool(re.search(r"\b(aşağı|alt)", norm))
        return [("scroll", {"direction": "down" if down else "up", "amount": 10 if "çok" in words else 5})]

    # ---- fiile göre
    vi = None
    for i in range(len(toks) - 1, -1, -1):
        w = toks[i][1]
        if any(_fm(w, p) for p in (_V_OPEN, _V_CLOSE, _V_SWITCH, _V_SEARCH, _V_PLAY, _V_TYPE, _V_CLICK, _V_PRESS)):
            vi = i
            break
    if vi is None:
        return None
    verb = toks[vi][1]
    _ALL = (_V_OPEN, _V_CLOSE, _V_SWITCH, _V_SEARCH, _V_PLAY, _V_TYPE, _V_CLICK, _V_PRESS)
    if any(w == "ve" or w in _OTHER_VERBS or any(_fm(w, p) for p in _ALL) for w in words[:vi]):
        return None                                   # cümlede birden fazla iş var, yerelde çözmeye çalışma
    pre = toks[:vi]                                   # fiilden önceki kelimeler = nesne
    post = [t for t in toks[vi + 1:] if t[1] not in _POLITE]
    pre = _strip_edges(pre)
    if post and _V_PLAY and not any(_fm(verb, p) for p in (_V_TYPE, _V_PRESS)):
        # "çal Koray Avcı" gibi fiilden sonra gelen nesne
        if not pre:
            pre = post
    obj_norm = " ".join(n for _, n in pre)

    # kapat
    if _fm(verb, _V_CLOSE):
        if re.search(r"\bsekme", obj_norm):
            return [("close_tab", {})]
        if re.fullmatch(r"(?:tarayıcı\w*|browser\w*)", obj_norm):           # tüm tarayıcı yalnızca açıkça istenince
            return [("window_control", {"action": "close", "name": "tarayıcı", "whole": True})]
        if re.search(r"\bsesi?\b|\bsessiz", obj_norm):
            return None
        if not pre or obj_norm in {"bunu", "şunu", "onu", "bu", "şu", "o"}:
            return [("window_control", {"action": "close"})]
        if re.fullmatch(r"(?:bu |şu |açık |aktif |etkin |mevcut )?pencere\w*", obj_norm):
            return [("window_control", {"action": "close", "whole": True})]
        name = _obj(pre, drop={"programı", "uygulamayı", "uygulaması", "sekmesini", "pencereyi", "sitesini", "siteyi"})
        return [("window_control", {"action": "close", "name": name})] if name else None

    # aç
    if _fm(verb, _V_OPEN):
        if re.search(r"\byeni (sekme|pencere)", obj_norm):
            return [("press_keys", {"keys": "ctrl+t" if "sekme" in obj_norm else "ctrl+n"})]
        m = re.match(_YTM_ROOT + r" (.+)", obj_norm)
        if m:                                            # "YouTube Music'te lofi aç"
            q = _obj(pre, drop={"youtube", "music", "müzik", "müzikte", "müziği"})
            if q:
                return [("play_youtube", {"query": q, "platform": "youtube_music"})]
        name = _obj(pre, drop={"programı", "uygulamayı", "uygulaması", "sitesini", "siteyi", "sitesi", "sayfasını",
                               "sayfasına", "sayfayı", "uygulamasını"})
        if not name or name in {"bunu", "şunu", "onu", "konuyu", "soruyu", "kodu", "hatayı", "bölümü", "kısmı", "yeri"} \
                or re.search(r"\b(şarkı\w*|müzi\w*|video\w*)\b", name):
            return None
        if re.search(r"\b(youtube\w*|yutup\w*)\b.*\b(da|de|dan|den)\b", " ".join(n for _, n in pre)) and len(pre) > 2:
            q = _obj(pre, drop={"youtube", "youtubeda", "youtubede", "youtubedan", "yutupta", "yutuptan", "da", "de", "dan", "den"})
            return [("play_youtube", {"query": q})] if q else None
        return [("open", {"name": name})]

    # geç
    if _fm(verb, _V_SWITCH):
        name = _obj(pre, drop={"pencereye", "pencereyi", "uygulamaya"})
        return [("switch_window", {"name": name})] if name else None

    # ara
    if _fm(verb, _V_SEARCH):
        site = "youtube" if re.search(r"\b(youtube\w*|yutup\w*)\b", obj_norm) else "google"
        music = bool(re.search(_YTM_ROOT + r"|\bmusic\b", obj_norm))
        q = _obj(pre, drop={"youtube", "youtubeda", "youtubede", "yutupta", "google", "googleda", "googlede", "internette",
                            "da", "de", "dan", "den", "arama", "yap", "yapar", "bul", "bulur", "için", "music", "müzik",
                            "müzikte"} if music else
                 {"youtube", "youtubeda", "youtubede", "yutupta", "google", "googleda", "googlede", "internette",
                  "da", "de", "dan", "den", "arama", "yap", "yapar", "bul", "bulur", "için"})
        if music:
            return [("web_search", {"query": q, "platform": "youtube_music"})] if q else None
        return [("web_search", {"query": q, "site": site})] if q else None

    # çal
    if _fm(verb, _V_PLAY):
        if re.search(r"\bspotify", obj_norm):
            return None
        music = bool(re.search(r"\bmusic\b|\bmüzi\w*", obj_norm))          # "YouTube Music" ya da "müzik" vurgusu
        q = _obj(pre, drop={"youtube", "youtubeda", "youtubede", "youtubedan", "yutupta", "yutuptan", "da", "de", "dan", "den",
                            "müzik", "müziği", "müzikte", "music", "şarkı", "şarkıyı", "şarkısını", "parça", "parçayı", "video",
                            "videoyu", "bir"})
        if not q:
            return [("media", {"action": "play_pause"})]
        return [("play_youtube", {"query": q, "platform": "youtube_music"} if music else {"query": q})]

    # yaz
    if _fm(verb, _V_TYPE):
        text = " ".join(o for o, n in pre if n not in {"şunu", "bunu", "onu", "şöyle", "diye"}).strip()
        if not text or len(text) > 200:
            return None
        return [("type_text", {"text": text})]

    # tıkla
    if _fm(verb, _V_CLICK):
        t = _obj(pre, drop={"yazısına", "yazısı", "butonuna", "düğmesine", "linkine", "bağlantısına", "bağlantıya",
                            "yazıya", "kısmına", "videosuna", "başlığına", "üzerine", "bu", "şu"})
        return [("click_text", {"text": t})] if t else None

    # bas
    if _fm(verb, _V_PRESS):
        keys = []
        for _, n in pre:
            if n in {"tuşuna", "tuşu", "tuşa", "tuşlarına", "ve"}:
                continue
            k = _KEYNAMES.get(n) or (n if len(n) == 1 else None)
            if k is None:
                return None
            keys.append(k)
        return [("press_keys", {"keys": "+".join(keys)})] if keys else None
    return None


def parse(text: str, fast_path=None, context: str = "") -> Optional[List[Call]]:
    """Komutun tamamını yerelde çözebilirse [(eylem, argümanlar)...], çözemezse None.
    context: ön plandaki web uygulaması anahtarı (ActionRouter.web_context); sayfa içi işlemleri ayırt etmek için."""
    raw = text.strip()
    if not raw:
        return None
    if re.search(r"\b(açıkla\w*|anlat(?:ır|sana|sene|abilir\w*|ın|alım)?|özetle\w*|çöz\w*|neden|niye|nasıl|örnek\w*|hesapla\w*)\b", normalize_tr(raw)):
        return None                                   # ders sorusu: modele/ders akışına bırak
    rem = _parse_reminder(raw)
    if rem is not None:
        return [rem]
    calls: List[Call] = []
    for seg in _SEP_RE.split(raw):
        if not seg.strip():
            continue
        got = None
        if re.search(r"\bve\b", normalize_tr(seg)):
            # "Chrome'u aç ve YouTube'da lofi çal": " ve " ile böl; her parça kendi başına çözülürse kabul et
            parts = re.split(r"\s+ve\s+", seg.strip(), flags=re.IGNORECASE)
            got = []
            for p in parts:
                sub = parse_clause(p, fast_path, context)
                if sub is None:
                    got = None
                    break
                got += sub
        if got is None:
            got = parse_clause(seg, fast_path, context)
        if got is None:
            return None
        calls += got
    return _tidy(calls) or None


def _tidy(calls: List[Call]) -> List[Call]:
    """Gereksiz adımları sadeleştirir: siteyi açıp hemen aynı sitede arama yapılıyorsa ilk adım atılır."""
    out: List[Call] = []
    for i, (name, args) in enumerate(calls):
        nxt = calls[i + 1] if i + 1 < len(calls) else None
        if name == "open" and nxt and nxt[0] in ("play_youtube", "web_search") \
                and re.match(r"(youtube|yutup)", normalize_tr(args.get("name", ""))):
            continue
        out.append((name, args))
    return out


if __name__ == "__main__":
    from actions.router import ActionRouter

    P = lambda s: parse(s, ActionRouter.fast_path)      # noqa: E731
    PC = lambda s, c: parse(s, ActionRouter.fast_path, c)  # noqa: E731
    YTM = {"platform": "youtube_music"}
    cases = {
        "Sekmeyi kapat": [("close_tab", {})],
        "şu sekmeyi kapatır mısın": [("close_tab", {})],
        "Pencereyi kapat": [("window_control", {"action": "close", "whole": True})],
        "Chrome'u kapat": [("window_control", {"action": "close", "name": "Chrome"})],
        "Spotify'ı kapat": [("window_control", {"action": "close", "name": "Spotify"})],
        "Chrome'u aç": [("open", {"name": "Chrome"})],
        "YouTube'u aç": [("open", {"name": "YouTube"})],
        "İndirilenler klasörünü aç": [("open", {"name": "İndirilenler klasörünü"})],
        "Discord'a geç": [("switch_window", {"name": "Discord"})],
        "YouTube'da Koray Avcı çal": [("play_youtube", {"query": "Koray Avcı"})],
        "Koray Avcı'dan bir şarkı çal": [("play_youtube", {"query": "Koray Avcı"})],
        "Google'da türev nedir ara": [("web_search", {"query": "türev nedir", "site": "google"})],
        "YouTube'da integral konu anlatımı ara": [("web_search", {"query": "integral konu anlatımı", "site": "youtube"})],
        "Chrome'u aç ve YouTube'da lofi çal": [("open", {"name": "Chrome"}), ("play_youtube", {"query": "lofi"})],
        "YouTube'u aç sonra Koray Avcı çal": [("play_youtube", {"query": "Koray Avcı"})],
        "yeni sekme aç": [("press_keys", {"keys": "ctrl+t"})],
        "sayfayı yenile": [("press_keys", {"keys": "f5"})],
        "geri git": [("press_keys", {"keys": "alt+left"})],
        "Enter'a bas": [("press_keys", {"keys": "enter"})],
        "aşağı kaydır": [("scroll", {"direction": "down", "amount": 5})],
        "ekranı kilitle": [("lock_screen", {})],
        "25 dakika sonra mola vermemi hatırlat": [("set_reminder", {"minutes": 25.0, "message": "mola vermemi"})],
        "pencereyi küçült": [("window_control", {"action": "minimize"})],
        "merhaba dünya yaz": [("type_text", {"text": "merhaba dünya"})],
        "bunu not al": [("take_note", {})],
        "sesi kıs": [("media", {"action": "volume_down", "steps": 8})],
        "Başka bir şarkı aç": None,
        "Türev nedir": None,
        "Bu konuyu açıklar mısın": None,
        "bu kodu açıkla": None,
        "NotebookLM'in içine gir": None,
        # YouTube Music ayrımı
        "YouTube Music'te Koray Avcı çal": [("play_youtube", {"query": "Koray Avcı", **YTM})],
        "YouTube Music'te lofi aç": [("play_youtube", {"query": "lofi", **YTM})],
        "YouTube Music'te Sezen Aksu ara": [("web_search", {"query": "Sezen Aksu", **YTM})],
        "YouTube Music aç": [("open", {"name": "YouTube Music"})],
        "Sezen Aksu müzik çal": [("play_youtube", {"query": "Sezen Aksu", **YTM})],
        "müzik çal": [("media", {"action": "play_pause"})],
        # sekme / pencere
        "bu sekmeyi kapat": [("close_tab", {})],
        "bunu kapat": [("window_control", {"action": "close"})],
        "tarayıcıyı kapat": [("window_control", {"action": "close", "name": "tarayıcı", "whole": True})],
        # bağlamsız not defteri
        "not defterimden Fizik aç": [("open_notes", {})],
        "Windows not defterini aç": [("open", {"name": "Not Defteri"})],
        "boş not defteri aç": [("open", {"name": "Not Defteri"})],
        # sistem erişimi
        "Windows güncellemelerini kontrol et": [("open", {"name": "windows güncelleme"})],
        "güncellemelere bakar mısın": [("open", {"name": "windows güncelleme"})],
        "Wi-Fi ayarlarını aç": [("open", {"name": "Wi-Fi ayarlarını"})],
        "Bluetooth ayarlarını aç": [("open", {"name": "Bluetooth ayarlarını"})],
        "görev yöneticisini aç": [("open", {"name": "görev yöneticisini"})],
    }
    ctx_cases = {
        ("not defterimden Fizik aç", "notebooklm"): [("click_text", {"text": "Fizik"})],
        ("not defterimden Matematik 1 aç", "notebooklm"): [("click_text", {"text": "Matematik 1"})],
        ("Fizik not defterimi aç", "youtube"): [("click_text", {"text": "Fizik"})],
        ("Windows not defterini aç", "notebooklm"): [("open", {"name": "Not Defteri"})],
        ("boş not defteri aç", "notebooklm"): None,
        ("boş not defteri aç", "youtube"): [("open", {"name": "Not Defteri"})],
        ("not defterimi aç", "notebooklm"): None,
        ("not defterimi aç", "youtube"): [("open_notes", {})],
        ("Fizik'e tıkla", "notebooklm"): [("click_text", {"text": "Fizik"})],
        ("bu sekmeyi kapat", "chatgpt"): [("close_tab", {})],
    }
    bad = 0
    for (text, ctx), want in ctx_cases.items():
        got = PC(text, ctx)
        if got != want:
            bad += 1
            print("HATA:", text, f"[{ctx}]", "->", got, "beklenen:", want)
    assert not bad, f"{bad} bağlam testi başarısız"
    bad = 0
    for text, want in cases.items():
        got = P(text)
        if got != want:
            bad += 1
            print("HATA:", text, "->", got, "beklenen:", want)
    assert not bad, f"{bad} test başarısız"
    print("local_parser testi geçti.")
