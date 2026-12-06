"""Sesli komut yönlendirici: cümle bir bilgisayar işlemi gibi görünüyorsa "planlayıcı" modele araç listesiyle
sorar, dönen araç çağrılarını çalıştırır, SONUCU modele geri verir ve istek bitene kadar adım adım sürdürür.

Akış:
  1. fast_path(): "sesi kıs", "şarkıyı durdur", "sonraki şarkı" gibi kalıplar modele gitmeden anında çalışır
  2. looks_like_command(): yerel anahtar kelime kontrolü + az önce komut verildiyse kısa devam cümleleri
     ("Koray Avcı'dan", "tamam şimdi kapat") da komut sayılır. Ders sorularında ekstra API çağrısı yapılmaz.
  3. Ajan döngüsü (en fazla MAX_STEPS adım): model araç çağırır -> çalıştırılır -> sonuç + aktif pencere modele
     döner -> model sıradaki adımı seçer. Tek adımlık isteklerde ikinci model çağrısı yapılmaz.
  4. Yalnızca gerçekten riskli adımda (program/betik çalıştırma, Delete tuşu, terminale yazma) sesli onay istenir;
     "evet" denince kaldığı yerden devam eder.

Test: ai_tutor klasöründeyken `python -m actions.router` (sahte planlayıcıyla)
"""
from __future__ import annotations

import json
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Deque, List, Optional, Tuple

from actions import windows_api as wa
from actions.local_parser import page_target, parse as local_parse
from actions.registry import ActionError, ActionRegistry
from brain.text_utils import normalize_tr, wants_selection
from utils.logger import get_logger

log = get_logger("router")

Call = Tuple[str, dict]            # (ad, argümanlar)
IdCall = Tuple[str, str, dict]     # (çağrı kimliği, ad, argümanlar)

_COMMAND_PATTERNS = [
    r"\baç(?:ar|abilir\w*|sana|ın|ıver\w*|alım)?\b", r"\bkapat\w*", r"\bgeç(?:er|ebilir\w*|sene|iş yap\w*)?\b",
    r"\bbaşlat\w*", r"\bdurdur\w*", r"\bduraklat\w*", r"\boynat\w*", r"\bçal(?:ar|sana|ıver\w*|abilir\w*)?\b",
    r"\bkaydet\w*", r"\bkopyala\w*", r"\byapıştır\w*", r"\bküçült\w*", r"\bbüyüt\w*", r"\bkaydır\w*",
    r"\bses\w*\b", r"\bkıs\w*", r"\byükselt\w*", r"\bsessiz\w*", r"\bhatırlat\w*", r"\bzamanlayıcı\w*", r"\balarm\w*",
    r"\bgeri sayım\w*", r"\bpomodoro\b", r"\bnot al\w*", r"\bnotlarım\w*", r"\bdefter\w*",
    r"\bbugün ne\b.*\b(çalıştık|öğrendik|yaptık)\b", r"\bkilitle\w*", r"\bsekme\w*", r"\bpencere\w*",
    r"\bara\b", r"\barar m\w*", r"\barat\w*", r"\bgoogle\w*", r"\byoutube\w*", r"\byaz\b", r"\byazar m\w*",
    r"\byazsana\b", r"\byazıver\w*", r"\bşarkı\w*", r"\bmüzi\w*", r"\bsonraki\b", r"\bönceki\b",
    r"\bindirilenler\w*", r"\bmasaüstü\w*", r"\bbelgeler\w*", r"\bklasör\w*", r"\bdosya\w*", r"\bsimge durum\w*",
    r"\btam ekran\w*", r"\bbas\b", r"\bbasar m\w*", r"\bbassana\b", r"\btuş\w*", r"\bgeri al\w*", r"\byenile\w*",
    r"\bsite\w*", r"\buygulama\w*", r"\btıkla\w*", r"\bgir\b", r"\bgirer m\w*", r"\bgirsene\b", r"\bgiriver\w*",
    r"\bgit\b", r"\bgider m\w*", r"\bseç\b", r"\bseçer m\w*", r"\bdeğiştir\w*", r"\bçık\b", r"\bçıkar m\w*",
    r"\bedge\w*", r"\bchrome\w*", r"\bspotify\w*", r"\btarayıcı\w*", r"\bindir\b",
]
_COMMAND_RE = re.compile("|".join(_COMMAND_PATTERNS))
# Açıkça ders sorusu olan kısa cümleler komut devamı sayılmaz
_TUTOR_RE = re.compile(r"\b(nedir|ne demek|neden|niye|niçin|nasıl|açıkla\w*|anlat\w*|anlamadım|anlamıyorum|örnek\w*|"
                       r"fark\w*|formül\w*|çöz\w*|özetle\w*|hesapla\w*|kimdir|ne zaman)\b")
_MULTI_STEP_RE = re.compile(r"\b(ve|sonra|ardından|sonrasında|önce|içinden|içine|içinde|oradan|orada|buradan)\b")

_YES = {"evet", "olur", "tamam", "onaylıyorum", "onayla", "yap", "devam", "eminim", "kapat", "çalıştır", "aynen",
        "he", "hı hı", "tabii", "tabi", "onay", "onaylıyom", "evet yap", "bas", "yaz", "sil"}
_NO = {"hayır", "vazgeç", "vazgeçtim", "iptal", "yapma", "dur", "istemiyorum", "boşver", "gerek yok", "yok", "olmaz"}

PLANNER_PROMPT = """Sen {name}'ın bilgisayarını sesli komutla yöneten yardımcısın. İsteği araç çağrılarıyla adım adım yerine getir.
- Yalnızca bilgisayarda bir işlem isteniyorsa araç çağır. Ders/konu sorusu, açıklama isteği ("bunu açıkla", "bu ne
  demek", "ekranda ne görüyorsun") veya sohbetse HİÇBİR araç çağırma, yalnızca NO_ACTION yaz.
- Her araç sonucunda o anki aktif pencere yazar. İstek birden fazla adım içeriyorsa sonucu görünce sıradaki adımı çağır;
  istek tamamlandığında araç çağırmayı bırak ve yalnızca BİTTİ yaz. Aynı adımı tekrarlama.
- Konuşma yazıya dökülürken hatalar olur; adları bağlama göre düzelt ("krom" = Google Chrome, "notebook elem" =
  NotebookLM, "vs kod" = Visual Studio Code, "yutup" = YouTube). Önceki komutlara bak: kısa devam cümleleri
  ("Koray Avcı'dan", "onu kapat") bir önceki komutun devamıdır.
- Şarkı/video açma: play_youtube (müzik / YouTube Music için platform=youtube_music). Site açma: open_website. Arama: web_search.
- AKTİF WEB UYGULAMASI doluysa (NotebookLM, YouTube, ChatGPT, Drive, GitHub...) sayfa içi istekleri ("not defterimden X aç",
  "şuna tıkla", "şu videoyu aç") click_text ile yap; masaüstü uygulaması (Not Defteri vb.) AÇMA. Not Defteri yalnızca
  "Windows not defterini aç" ya da web not uygulaması yokken "boş not defteri aç" denirse açılır.
- "sekmeyi kapat", "bunu kapat" = close_tab (asla alt+f4); tarayıcının tamamı yalnızca "pencereyi/tarayıcıyı kapat" denirse.
- Tarayıcıda sayfadaki bir bağlantıya/düğmeye/karta gitmek: click_text (üzerinde yazan metni ver).
- Bir uygulamanın içindeki işlem: press_keys veya type_text; hedef uygulama aktif değilse "window" parametresini ver.
- Emin olamıyorsan tahminle yanlış iş yapma; araç çağırmadan tek kısa cümleyle neyi kastettiğini sor.
- Silme, biçimlendirme gibi aracı olmayan işleri yapma; tek cümleyle yapamayacağını söyle.
Şu an aktif pencere: {active}
Aktif web uygulaması: {web}
Açık pencereler: {windows}"""


@dataclass
class Run:
    text: str
    messages: List[dict]
    queue: List[IdCall] = field(default_factory=list)      # modelin son verdiği, henüz çalışmamış çağrılar
    results: List[Tuple[bool, str]] = field(default_factory=list)
    steps: int = 0
    local: bool = False          # yerel çözücüyle çıkarıldı: model çağrılmaz, ilk başarısızlıkta durur


@dataclass
class Pending:
    run: Run
    question: str
    expires: float


class ActionRouter:
    CONFIRM_SECONDS = 30.0
    FOLLOWUP_SECONDS = 45.0        # son komuttan sonra bu süre içindeki kısa cümleler komut devamı sayılır
    MAX_STEPS = 6                  # tek istekte en fazla model çağrısı
    MAX_ACTIONS = 8

    def __init__(self, registry: ActionRegistry, plan_fn: Callable[[List[dict], List[dict]], dict],
                 user_name: str = "", windows_fn: Optional[Callable[[], list]] = None,
                 active_fn: Optional[Callable[[], object]] = None, confirm_risky: bool = True,
                 context_cb: Optional[Callable[[str, str], None]] = None) -> None:
        self.registry = registry
        self.plan_fn = plan_fn          # (mesajlar, araçlar) -> OpenAI uyumlu yanıt mesajı sözlüğü
        self.user_name = user_name
        self.windows_fn = windows_fn or (lambda: [])
        self.active_fn = active_fn or (lambda: None)
        self.confirm_risky = confirm_risky
        self.context_cb = context_cb          # (web_uygulaması, ön_plan_başlığı) -> SharedState'e yazmak için
        self.active_web_context = ""          # son görülen web uygulaması (ör. "notebooklm"); web dışına geçince boşalır
        self._ctx_ts = -1e9
        self.pending: Optional[Pending] = None
        self.history: Deque[Tuple[float, str, str]] = deque(maxlen=4)   # (zaman, kullanıcı, cevap)
        self.last_command_ts = -1e9

    # ------------------------------------------------------------------ pencere / web bağlamı
    def web_context(self) -> str:
        """Ön plandaki pencere bir tarayıcıda açık web uygulamasıysa anahtarını ("notebooklm"...) döndürür, yoksa "".
        Sayfa yüklenirken başlık geçici olarak bilinmiyorsa son bağlam 20 sn boyunca korunur."""
        try:
            win = self.active_fn()
        except Exception:
            win = None
        now = time.monotonic()
        key = wa.web_app_of(win) if win is not None else ""
        if key:
            self.active_web_context, self._ctx_ts = key, now
        elif win is not None and getattr(win, "exe", "") in wa.BROWSER_EXES and now - self._ctx_ts < 20.0:
            key = self.active_web_context
        elif win is not None:
            self.active_web_context = ""
        if self.context_cb is not None:
            try:
                self.context_cb(key, (win.title[:80] if win is not None else ""))
            except Exception:
                pass
        return key

    def _guard(self, name: str, args: dict, text: str) -> Tuple[str, dict]:
        """Planlayıcı/yerel çözücü yanlış eylem seçtiyse bağlama göre düzeltir (masaüstü Not Defteri, Alt+F4)."""
        t = normalize_tr(text)
        ctx = self.web_context()
        if name == "open" and ctx and re.search(r"\bnot ?defter\w*|\bnotepad\b", normalize_tr(str(args.get("name", "")))) \
                and not re.search(r"\bwindows\b|\bnotepad\b", t):
            target = page_target(text)
            if target:
                return "click_text", {"text": target}
            raise ActionError("Sayfada neye tıklamamı istediğini anlayamadım.")
        tab_intent = re.search(r"\bsekme\w*|\b(?:bunu|şunu) kapat", t) and not re.search(r"\bpencere\w*|\btarayıcı\w*|\bbrowser\b", t)
        if tab_intent:
            keys = str(args.get("keys", "")).lower().replace(" ", "")
            closes_all = (name == "press_keys" and keys == "alt+f4") or \
                         (name == "window_control" and args.get("action") == "close" and args.get("whole"))
            if closes_all:
                try:
                    win = self.active_fn()
                except Exception:
                    win = None
                if win is not None and getattr(win, "exe", "") in wa.BROWSER_EXES:
                    return "close_tab", {}
        return name, args

    # ------------------------------------------------------------------ yerel ön kontrol
    def looks_like_command(self, text: str) -> bool:
        t = normalize_tr(text)
        if local_parse(text, self.fast_path) is not None:
            return True
        if wants_selection(text) or _TUTOR_RE.search(t):      # "seçtiğim yeri oku", "bunu açıkla": ders akışı
            return False
        if _COMMAND_RE.search(t):
            return True
        recent = time.monotonic() - self.last_command_ts < self.FOLLOWUP_SECONDS
        return recent and 0 < len(t.split()) <= 7

    @staticmethod
    def fast_path(text: str) -> Optional[Call]:
        """Modele sormadan çalıştırılabilecek kesin kalıplar (yalnızca kısa cümlelerde)."""
        t = normalize_tr(text)
        words = t.split()
        if not words or len(words) > 5:
            return None
        if re.search(r"\bses\w*", t) or words[0] in ("kıs", "yükselt"):
            steps = 5 if "biraz" in words or "azıcık" in words else 15 if words and set(words) & {"çok", "iyice", "baya", "bayağı"} else 8
            if re.search(r"\b(sessize|sustur\w*)\b", t) or re.search(r"\bses\w*\s+kapat\w*", t):
                return "media", {"action": "mute"}
            if re.search(r"\b(kıs\w*|azalt\w*|düşür\w*|indir\w*)\b", t):
                return "media", {"action": "volume_down", "steps": steps}
            if re.search(r"\b(aç\w*|yükselt\w*|arttır\w*|artır\w*|çıkar\w*)\b", t):
                return "media", {"action": "volume_up", "steps": steps}
            return None
        media_word = bool(re.search(r"\b(şarkı\w*|müzi\w*|video\w*|parça\w*)\b", t))
        if re.search(r"\bsonraki\b", t) and (media_word or len(words) <= 2):
            return "media", {"action": "next"}
        if media_word and re.search(r"\b(geç\w*|değiştir\w*|atla\w*)\b", t):
            return "media", {"action": "next"}
        if re.search(r"\bönceki\b", t) and (media_word or len(words) <= 2):
            return "media", {"action": "previous"}
        if re.search(r"\b(durdur\w*|duraklat\w*|devam et\w*|devam ettir\w*)\b", t) and (media_word or len(words) <= 2):
            return "media", {"action": "play_pause"}
        return None

    # ------------------------------------------------------------------ onay akışı
    def has_pending(self) -> bool:
        if self.pending and time.monotonic() > self.pending.expires:
            self.pending = None
        return self.pending is not None

    def handle_confirmation(self, text: str) -> Optional[str]:
        """Bekleyen onay varsa 'evet/hayır' cevabını işler. Cevap evet/hayır değilse onayı iptal edip None döner."""
        if not self.has_pending():
            return None
        t = normalize_tr(text)
        words = set(t.split())
        pending, self.pending = self.pending, None
        if t in _NO or words & {w for w in _NO if " " not in w}:
            return self._remember(pending.run.text, "Tamam, vazgeçtim.")
        if t in _YES or (len(words) <= 5 and words & {w for w in _YES if " " not in w}):
            return self._remember(pending.run.text, self._loop(pending.run, first_confirmed=True) or "Tamam.")
        log.info("Onay bekleniyordu ama cevap evet/hayır değildi; işlem iptal edildi.")
        return None

    # ------------------------------------------------------------------ planlama ve çalıştırma
    def _state(self) -> str:
        try:
            active = self.active_fn()
            return active.label[:80] if active else "bilinmiyor"
        except Exception:
            return "bilinmiyor"

    def _messages(self, text: str) -> List[dict]:
        try:
            win_text = "; ".join(w.label[:70] for w in self.windows_fn()[:15]) or "bilinmiyor"
        except Exception:
            win_text = "bilinmiyor"
        system = PLANNER_PROMPT.format(name=self.user_name, active=self._state(), windows=win_text,
                                       web=self.web_context() or "yok")
        msgs: List[dict] = [{"role": "system", "content": system}]
        now = time.monotonic()
        for ts, user, reply in self.history:                 # yakın geçmişteki komutlar: devam cümleleri için bağlam
            if now - ts < 180:
                msgs.append({"role": "user", "content": user})
                msgs.append({"role": "assistant", "content": reply})
        msgs.append({"role": "user", "content": text})
        return msgs

    def _remember(self, text: str, reply: str) -> str:
        self.history.append((time.monotonic(), text, reply))
        self.last_command_ts = time.monotonic()
        return reply

    def handle(self, text: str) -> Optional[str]:
        """Komutsa sesli cevabı döndürür; ders sorusuysa (NO_ACTION) None döner. Ağ hataları yukarı iletilir."""
        fast = self.fast_path(text)
        if fast is not None:
            ok, msg = self.registry.run_ex(fast[0], fast[1])
            return self._remember(text, msg)
        local = local_parse(text, self.fast_path, self.web_context())
        if local:                                            # modele sormadan: anında, limitten bağımsız
            log.info("Yerel çözüm: %s", [c[0] for c in local])
            run = Run(text, [], queue=[(f"L{i}", n, a) for i, (n, a) in enumerate(local)], local=True)
            return self._remember(text, self._loop(run) or "Tamam.")
        reply = self._loop(Run(text, self._messages(text)))
        return None if reply is None else self._remember(text, reply)

    def _wants_more(self, run: Run) -> bool:
        if run.results and not run.results[-1][0]:
            return True                                      # son adım başarısız: model başka yol denesin
        t = normalize_tr(run.text)
        return bool(_MULTI_STEP_RE.search(t)) or len(t.split()) > 8

    def _loop(self, run: Run, first_confirmed: bool = False) -> Optional[str]:
        tools = self.registry.tools()
        while True:
            # 1) Modelin verdiği çağrıları çalıştır
            while run.queue:
                call_id, name, raw_args = run.queue[0]
                try:
                    args = self.registry.clean_args(name, raw_args)
                    name, args = self._guard(name, args, run.text)
                    args = self.registry.clean_args(name, args)
                except ActionError as exc:
                    run.queue.pop(0)
                    self._tool_result(run, call_id, name, False, str(exc))
                    continue
                if self.confirm_risky and not first_confirmed:
                    question = self.registry.risk_question(name, args)
                    if question:
                        self.pending = Pending(run, question, time.monotonic() + self.CONFIRM_SECONDS)
                        return question
                first_confirmed = False
                run.queue.pop(0)
                ok, msg = self.registry.run_ex(name, args)
                self._tool_result(run, call_id, name, ok, msg)
                if run.local and not ok:
                    run.queue.clear()                        # yerel planda bir adım olmadıysa sonrakileri yapma
                    return self._summary(run)
                if len(run.results) >= self.MAX_ACTIONS:
                    return self._summary(run)
            # 2) Devam etmeli miyiz?
            if run.local:
                return self._summary(run)
            if run.results and (run.steps >= self.MAX_STEPS or not self._wants_more(run)):
                return self._summary(run)
            if run.steps >= self.MAX_STEPS:
                return self._summary(run) if run.results else None
            # 3) Modele sor
            message = self.plan_fn(run.messages, tools)
            run.steps += 1
            text, calls = parse_tool_calls(message)
            if not calls:
                if run.results:
                    return self._summary(run)
                if not text.strip() or "NO_ACTION" in text.upper():
                    return None
                return _clean_reply(text)
            run.messages.append({"role": "assistant", "content": text or "", "tool_calls": message.get("tool_calls")})
            run.queue = calls

    def _tool_result(self, run: Run, call_id: str, name: str, ok: bool, msg: str) -> None:
        run.results.append((ok, msg))
        time.sleep(0.15 if run.local else 0.25)              # pencere/odak değişimi otursun
        content = f"{'TAMAM' if ok else 'BAŞARISIZ'}: {msg} [Aktif pencere: {self._state()}]"
        run.messages.append({"role": "tool", "tool_call_id": call_id, "name": name, "content": content})

    @staticmethod
    def _summary(run: Run) -> str:
        """Kısa sesli sonuç: başarısız adım varsa onu, yoksa son adımın cümlesini söyler."""
        failed = [m for ok, m in run.results if not ok]
        done = [m for ok, m in run.results if ok]
        if failed and done:
            return f"{done[-1]} Ama şurada takıldım: {failed[-1]}"
        if failed:
            return failed[-1]
        return done[-1] if done else "Tamam."


def _clean_reply(text: str) -> str:
    text = re.sub(r"\b(NO_ACTION|BİTTİ)\b", "", text).strip()
    return text[:240] or "Tamam."


def parse_tool_calls(message: dict) -> Tuple[str, List[IdCall]]:
    """OpenAI uyumlu yanıt mesajından (metin, [(kimlik, ad, argümanlar)]) çıkarır."""
    text = str(message.get("content") or "")
    calls: List[IdCall] = []
    for i, tc in enumerate(message.get("tool_calls") or []):
        fn = tc.get("function") or {}
        name = fn.get("name")
        raw = fn.get("arguments") or "{}"
        try:
            args = json.loads(raw) if isinstance(raw, str) else dict(raw)
        except (ValueError, TypeError):
            args = {}
        if name:
            calls.append((str(tc.get("id") or f"call_{i}"), name, args if isinstance(args, dict) else {}))
    return text, calls


if __name__ == "__main__":
    from actions.registry import ActionSpec

    r0 = ActionRouter(ActionRegistry(), lambda m, t: {})
    assert r0.looks_like_command("Chrome'u açar mısın") and r0.looks_like_command("Koray Avcı'dan bir şarkı çal")
    assert r0.looks_like_command("25 dakika sonra mola vermemi hatırlat") and r0.looks_like_command("bunu not al")
    assert r0.looks_like_command("NotebookLM'in içine gir") and r0.looks_like_command("şuna tıkla")
    assert not r0.looks_like_command("Bu konuyu açıklar mısın?") and not r0.looks_like_command("Pisagor teoremi nedir")
    assert not r0.looks_like_command("Koray Avcı'dan")
    r0.last_command_ts = time.monotonic()                  # az önce komut verildi: kısa devam cümlesi komut sayılır
    assert r0.looks_like_command("Koray Avcı'dan") and not r0.looks_like_command("peki türev nedir")
    F = ActionRouter.fast_path
    assert F("sesi biraz kıs") == ("media", {"action": "volume_down", "steps": 5})
    assert F("sesi çok aç") == ("media", {"action": "volume_up", "steps": 15})
    assert F("sesi kapat") == ("media", {"action": "mute"})
    assert F("şarkıyı durdur") == ("media", {"action": "play_pause"}) and F("sonraki şarkı")[1]["action"] == "next"
    assert F("şarkıyı değiştir") == ("media", {"action": "next"}) and F("durdur") == ("media", {"action": "play_pause"})
    assert F("Chrome'u aç") is None and F("YouTube'u aç sesi kıs ve sonraki şarkıya geç") is None

    ran: List[str] = []
    reg = ActionRegistry()
    reg.register(ActionSpec("click_text", "", lambda text, window="": ran.append(f"click:{text}") or "Tıkladım.",
                            {"text": {"type": "string"}, "window": {"type": "string"}}, ["text"]))
    reg.register(ActionSpec("close_tab", "", lambda window="": ran.append("close_tab") or "Sekmeyi kapattım.",
                            {"window": {"type": "string"}}))
    reg.register(ActionSpec("press_keys", "", lambda keys, times=1: ran.append(f"keys:{keys}") or "Bastım.",
                            {"keys": {"type": "string"}, "times": {"type": "number"}}, ["keys"]))
    reg.register(ActionSpec("window_control", "", lambda action, name="", whole=False: ran.append(f"wc:{action}:{whole}") or "Tamam.",
                            {"action": {"type": "string"}, "name": {"type": "string"}, "whole": {"type": "boolean"}}, ["action"]))
    reg.register(ActionSpec("open", "", lambda name: ran.append(f"open:{name}") or f"{name} açıldı.",
                            {"name": {"type": "string"}}, ["name"]))
    reg.register(ActionSpec("open_app", "", lambda name: ran.append(f"open:{name}") or f"{name} açıldı.",
                            {"name": {"type": "string"}}, ["name"]))
    reg.register(ActionSpec("type_text", "", lambda text: ran.append(f"type:{text}") or "Yazdım.",
                            {"text": {"type": "string"}}, ["text"]))
    reg.register(ActionSpec("open_file", "", lambda name: ran.append(f"file:{name}") or "Açılıyor.",
                            {"name": {"type": "string"}}, ["name"],
                            risk=lambda a: "Bu bir program. Onaylıyor musun?" if a["name"].endswith(".exe") else None))
    reg.register(ActionSpec("media", "", lambda action, steps=1: ran.append(f"media:{action}") or "Sesi kıstım.",
                            {"action": {"type": "string"}, "steps": {"type": "number"}}, ["action"]))

    def tc(name, args, cid="c1"):
        return {"content": None, "tool_calls": [{"id": cid, "type": "function",
                                                 "function": {"name": name, "arguments": json.dumps(args)}}]}

    script: List[dict] = []
    seen: List[List[dict]] = []

    def plan(messages, tools):
        seen.append([dict(m) for m in messages])
        return script.pop(0)

    router = ActionRouter(reg, plan)
    # Tek adım: ikinci model çağrısı yapılmaz
    script[:] = [tc("open_app", {"name": "Google Chrome"})]
    assert router.handle("Chrome'u çalıştır") == "Google Chrome açıldı." and not script and len(seen) == 1
    # Çok adım: sonuç modele geri verilir, model sıradaki adımı seçer, BİTTİ deyince durur
    script[:] = [tc("open_app", {"name": "Not Defteri"}), tc("type_text", {"text": "merhaba"}, "c2"), {"content": "BİTTİ"}]
    seen.clear()
    assert router.handle("Not defterini çalıştır ve merhaba yaz") == "Yazdım."
    assert ran[-2:] == ["open:Not Defteri", "type:merhaba"] and len(seen) == 3
    assert seen[1][-1]["role"] == "tool" and seen[1][-1]["content"].startswith("TAMAM: Not Defteri açıldı.")
    assert any(m["content"] == "Chrome'u çalıştır" for m in seen[0])         # önceki komut bağlam olarak gitti
    # Ders sorusu
    script[:] = [{"content": "NO_ACTION"}]
    assert router.handle("konuyu açar mısın") is None
    # Bilinmeyen araç: hata modele döner, model vazgeçer
    script[:] = [tc("format_disk", {}), {"content": "BİTTİ"}]
    assert "bilmiyorum" in router.handle("diski biçimlendir ve kapat")
    # Riskli adım: onay iste, 'evet' ile kaldığı yerden devam et
    n = len(ran)
    script[:] = [tc("open_file", {"name": "kurulum.exe"})]
    q = router.handle("kurulum dosyasını çalıştır")
    assert q == "Bu bir program. Onaylıyor musun?" and router.has_pending() and len(ran) == n
    assert router.handle_confirmation("Evet onaylıyorum") == "Açılıyor." and ran[-1] == "file:kurulum.exe"
    script[:] = [tc("open_file", {"name": "kurulum.exe"})]
    router.handle("kurulum dosyasını çalıştır")
    assert router.handle_confirmation("hayır vazgeç") == "Tamam, vazgeçtim." and len(ran) == n + 1
    script[:] = [tc("open_file", {"name": "kurulum.exe"})]
    router.handle("kurulum dosyasını çalıştır")
    assert router.handle_confirmation("türev nedir") is None and not router.has_pending()
    # Hızlı yol: model çağrılmaz
    seen.clear()
    assert router.handle("sesi biraz kıs") == "Sesi kıstım." and not seen

    # ---- bağlam: ön plandaki pencere web uygulaması mı?
    state = {"win": wa.WindowInfo(1, "Fizik - NotebookLM - Google Chrome", "chrome")}
    published: List[Tuple[str, str]] = []
    cr = ActionRouter(reg, plan, active_fn=lambda: state["win"], context_cb=lambda w, t: published.append((w, t)))
    assert cr.web_context() == "notebooklm" and published[-1][0] == "notebooklm"
    for title, want in (("Müzik - YouTube Music - Google Chrome", "youtube_music"), ("(2) YouTube - Microsoft Edge", "youtube"),
                        ("ChatGPT - Google Chrome", "chatgpt"), ("Drive'ım - Google Drive - Google Chrome", "google_drive"),
                        ("repo · GitHub - Google Chrome", "github")):
        state["win"] = wa.WindowInfo(1, title, "chrome" if "Chrome" in title else "msedge")
        assert cr.web_context() == want, (title, cr.web_context())
    state["win"] = wa.WindowInfo(2, "Belge1 - Not Defteri", "notepad")
    assert cr.web_context() == "" and cr.active_web_context == ""
    state["win"] = wa.WindowInfo(1, "Yeni Sekme - Google Chrome", "chrome")
    assert cr.web_context() == ""                                   # tarayıcı ama bilinen web uygulaması yok
    state["win"] = wa.WindowInfo(1, "Fizik - NotebookLM - Google Chrome", "chrome")
    ran.clear()
    assert cr.handle("not defterimden Fizik aç") == "Tıkladım." and ran == ["click:Fizik"]       # Notepad AÇILMAZ
    ran.clear()
    state["win"] = wa.WindowInfo(2, "Belge1 - Not Defteri", "notepad")
    cr.handle("not defterimden Fizik aç")
    assert not any(r.startswith("click") for r in ran)                    # web bağlamı yok: sayfa tıklaması yok
    ran.clear()
    state["win"] = wa.WindowInfo(1, "Fizik - NotebookLM - Google Chrome", "chrome")
    assert cr.handle("Windows not defterini aç") == "Not Defteri açıldı." and ran == ["open:Not Defteri"]
    # planlayıcı yine de Not Defteri açmaya kalkarsa bağlam koruması sayfa tıklamasına çevirir
    ran.clear()
    script[:] = [tc("open", {"name": "Not Defteri"}), {"content": "BİTTİ"}]
    cr.handle("not defterim içinden Biyoloji dersini seç ve aç")
    assert ran and ran[0].startswith("click:Biyoloji") and not any(r.startswith("open:") for r in ran), ran
    # sekme kapatma: planlayıcı alt+f4 / whole seçse bile ön plan tarayıcıysa yalnızca sekme kapanır
    for call in (tc("press_keys", {"keys": "alt+f4"}), tc("window_control", {"action": "close", "whole": True})):
        ran.clear()
        script[:] = [call, {"content": "BİTTİ"}]
        assert cr.handle("bu sekmeyi kapat sonra bekle") == "Sekmeyi kapattım." and ran == ["close_tab"], ran
    ran.clear()
    script[:] = [tc("window_control", {"action": "close", "whole": True}), {"content": "BİTTİ"}]
    cr.handle("tarayıcıyı kapat ve bekle")                                   # açıkça tarayıcı denince tamamı kapanabilir
    assert ran == ["wc:close:True"], ran
    ran.clear()
    state["win"] = wa.WindowInfo(3, "Belge1 - Word", "winword")
    script[:] = [tc("press_keys", {"keys": "alt+f4"}), {"content": "BİTTİ"}]
    cr.handle("bu sekmeyi kapat sonra bekle")                                # tarayıcı değil: koruma dokunmaz
    assert ran == ["keys:alt+f4"], ran
    print("router testi geçti.")
