"""BrainWorker: STT -> yerel komut / ekran kararı -> akışlı LLM -> cümle cümle TTS hattı ve proaktif akışlar.

Gizlilik: ağa yalnızca ses parçası (döküm için), soru metni ve soru anındaki ekran görüntüsü gider.
Kamera kareleri bu modüle hiç gelmez. Ekran görüntüleri ve ses loglanmaz.

Test: ai_tutor klasöründeyken `python -m brain.brain_worker` (sahte istemciyle uçtan uca akış)
"""
from __future__ import annotations

import base64
import queue
import random
import threading
import time
from types import SimpleNamespace
from typing import Callable, Iterator, List, Optional

from brain import prompts
from brain.groq_client import AllRestingError, GroqClient, GroqError, NetworkError, NoKeysError
from brain.memory import ConversationMemory
from brain.stt import Transcriber
from brain.text_utils import (
    SentenceSplitter, clean_for_tts, detect_voice_command, extract_name, is_stuck_again, needs_camera, needs_screen,
    wants_selection,
)
from config import Config
from core.events import (
    CalibrationDone, DoNotDisturb, ErrorEvent, EventBus, HotkeyEvent, NetworkRestored, ProactiveFeedback, ProactiveTrigger,
    SpeakRequest, SpeechStarted, TurnFinished, UtteranceReady,
)
from core.shared_state import AvatarState, Mode, SharedState
from core.worker import Worker
from sensors.screen import ScreenCapture, Shot, hamming

_MODE_ORDER = [Mode.SLOW, Mode.STREET, Mode.EXAM]


class BrainWorker(Worker):
    def __init__(self, cfg: Config, bus: EventBus, shared: SharedState, stop_event: threading.Event,
                 client: GroqClient, stt: Transcriber, screen: ScreenCapture, memory: ConversationMemory,
                 actions=None, notebook=None, reminders=None, selection_fn=None) -> None:
        super().__init__("BrainWorker", stop_event, bus)
        self.selection_fn = selection_fn    # (copy: bool) -> ekranda seçili / panodaki metin (yoksa None)
        self.actions = actions          # actions.router.ActionRouter: sesli bilgisayar komutları (yoksa None)
        self.notebook = notebook        # brain.notebook.Notebook: ders defteri (yoksa None)
        self.reminders = reminders      # actions.reminders.Reminders: süresi dolan hatırlatmalar
        self.cfg = cfg
        self.shared = shared
        self.client = client
        self.stt = stt
        self.screen = screen
        self.memory = memory
        raw_name = cfg.app.user_name.strip()
        self.name_ = raw_name or prompts.DEFAULT_ADDRESS          # ad boşsa ilk açılışta sorulur
        self._name_known = bool(raw_name)
        self._ask_name_at: Optional[float] = None
        self._name_tries = 0
        shared.update(user_name=raw_name)
        self._prefetch: Optional[tuple] = None          # (zaman, Shot): konuşma başlarken alınan ekran
        self._last_sent_hash: Optional[int] = None
        self._last_sent_ts: Optional[float] = None
        self._warned_no_keys = False
        self._last_ping = 0.0

    # ------------------------------------------------------------------ yaşam döngüsü
    def work(self) -> None:
        q = self.bus.subscribe("brain", SpeechStarted, UtteranceReady, ProactiveTrigger, HotkeyEvent, CalibrationDone)
        self._startup_checks()
        if not self._name_known:           # kalibrasyon bitince (ya da kamera yoksa kısa süre sonra) adı sor
            self._ask_name_at = time.monotonic() + (25.0 if self.cfg.camera.enabled else 2.5)
        while not self.stop_event.is_set():
            try:
                ev = q.get(timeout=0.25)
            except queue.Empty:
                self._idle_tick()
                continue
            if isinstance(ev, SpeechStarted):
                self._prefetch_screen()
                if ev.barge_in and self.cfg.audio.barge_in_filler:
                    self._barge_in_filler(ev.turn_id)
            elif isinstance(ev, CalibrationDone):
                if not self._name_known:
                    self._ask_name_at = time.monotonic() + 3.5      # "Tamamdır, hazırım!" bitsin
            elif isinstance(ev, UtteranceReady):
                self._guarded(self._handle_utterance, ev)
            elif isinstance(ev, ProactiveTrigger):
                self._guarded(self._handle_proactive, ev)
            elif isinstance(ev, HotkeyEvent) and ev.name == "mode":
                self._cycle_mode()

    def _guarded(self, fn: Callable, ev) -> None:
        """Bir turdaki beklenmedik hata worker'ı düşürmesin; tur kapatılır."""
        try:
            fn(ev)
        except Exception:
            self.log.exception("Tur işlenirken beklenmeyen hata")
            self.bus.publish(TurnFinished(ev.turn_id))

    def _startup_checks(self) -> None:
        if self.client.keys.usable_count() == 0:
            self.log.error("GROQ_API_KEYS boş. .env dosyasına anahtar ekle (bkz. README).")
            self.shared.update(status_text="API anahtarı yok")
            return
        try:
            for note in self.client.verify_models():
                self.log.warning(note)
        except Exception:
            self.log.exception("Model doğrulaması başarısız")

    def _idle_tick(self) -> None:
        """Boşta: süresi dolan hatırlatmaları söyle; çevrimdışıyken 10 sn'de bir bağlantıyı yeniden dene."""
        self._speak_due_reminders()
        self._maybe_ask_name()
        if not self.shared.get("offline"):
            return
        now = time.monotonic()
        if now - self._last_ping < 10.0:
            return
        self._last_ping = now
        if self.client.ping():
            self.log.info("Bağlantı geri geldi.")
            self.bus.publish(NetworkRestored())

    # ------------------------------------------------------------------ insansı barge-in tepkisi, ad öğrenme
    def _barge_in_filler(self, turn: int) -> None:
        """Gerçek bir insan sesiyle araya girildi: mekanik susmak yerine kısa bir 'dinliyorum' tepkisi (aynı turda)."""
        self.bus.publish(SpeakRequest(random.choice(prompts.BARGE_IN_FILLERS), turn, rate_pct=self._rate_pct()))

    def _maybe_ask_name(self) -> None:
        if self._name_known or self._ask_name_at is None or time.monotonic() < self._ask_name_at:
            return
        snap = self.shared.snapshot()
        if snap.paused or snap.offline or snap.avatar_state != AvatarState.IDLE or snap.bubble_text:
            return
        self._ask_name_at = None
        self.shared.update(awaiting_name=True)
        self._say_and_end(self.shared.bump_turn(), prompts.NAME_QUESTION)

    def _set_name(self, name: str) -> None:
        self.name_, self._name_known = name, True
        self.cfg.app.user_name = name
        self.shared.update(user_name=name, awaiting_name=False)
        if self.actions is not None:
            self.actions.user_name = name
        try:
            from config import save_settings

            save_settings({"app": {"user_name": name}}, self.cfg.config_path)
        except Exception as exc:
            self.log.warning("Kullanıcı adı config.yaml'a yazılamadı (%s); bu oturumda geçerli.", exc)

    def _learn_name(self, text: str, turn: int) -> None:
        name = extract_name(text)
        if name:
            self._set_name(name)
            self._say_and_end(turn, prompts.NAME_THANKS.format(name=name))
            return
        self._name_tries += 1
        if self._name_tries < 2:
            self._say_and_end(turn, prompts.NAME_RETRY)
        else:
            self.shared.update(awaiting_name=False)
            self._name_known = True                     # vazgeç: "dostum" ile devam
            self._say_and_end(turn, prompts.NAME_GIVE_UP)

    def _answer_from_camera(self, text: str, turn: int, t0: float) -> None:
        """'Beni görüyor musun', 'elimdeki ne': ekran yerine KAMERANIN son karesi görüntü modeline gider."""
        snap = self.shared.snapshot()
        age = time.monotonic() - snap.camera_frame_ts
        if not snap.latest_camera_frame or age > 5.0:
            self._say_and_end(turn, "Kameram şu an kapalı ya da görüntü alamıyorum, o yüzden seni göremiyorum.")
            return
        self.log.info("Kamera sorusu: son kare görüntü modeline gönderiliyor (%d KB, %.1f sn önce).",
                      len(snap.latest_camera_frame) // 1024, age)
        frame = SimpleNamespace(b64=base64.b64encode(snap.latest_camera_frame).decode("ascii"))
        system = prompts.build_system_prompt(self.name_, snap.mode, False, "camera", persona=self.cfg.app.persona)
        messages = self._build_messages(system, text, frame)
        spoken = self._stream_reply(messages, turn, vision=True, t0=t0, max_tokens=self.cfg.llm.max_tokens)
        if spoken:
            self.memory.add_turn(text, spoken)
            self.memory.compress_async(self._summarize)

    def _speak_due_reminders(self) -> None:
        if self.reminders is None or self.reminders.due.empty():
            return
        snap = self.shared.snapshot()
        if snap.paused or snap.avatar_state not in (AvatarState.IDLE, AvatarState.ERROR):
            return                                   # konuşmayı/dinlemeyi bölme; boşa çıkınca söylenir
        try:
            message = self.reminders.due.get_nowait()
        except queue.Empty:
            return
        turn = self.shared.bump_turn()
        self._say_and_end(turn, f"{self.name_}, hatırlatma zamanı: {message}", offline_only=snap.offline)

    # ------------------------------------------------------------------ ekran
    def _prefetch_screen(self) -> None:
        """Konuşma başlar başlamaz ekran görüntüsü alınır (soru bitene kadar gecikme olmasın)."""
        now = time.monotonic()
        if self._prefetch and now - self._prefetch[0] < 2.0:
            return
        shot = self.screen.capture()
        self._prefetch = (now, shot) if shot else None

    def _screen_age(self) -> Optional[float]:
        return None if self._last_sent_ts is None else time.monotonic() - self._last_sent_ts

    def _decide_image(self, text: str):
        """(gönderilecek_shot | None, ekran_degismedi_mi)"""
        # always_send: ekran değiştiyse her soruda güncel görüntü gider. Ekran değişmediyse ve soru ekrana
        # atıf yapmıyorsa görüntü tekrar gönderilmez (görüntü başına ~2000 token; Groq dakikalık limiti için).
        always = self.cfg.screen.always_send
        refers = needs_screen(text, self._screen_age(), self.cfg.screen.reuse_window_seconds)
        if not always and not refers:
            return None, False
        now = time.monotonic()
        shot: Optional[Shot] = None
        if self._prefetch and now - self._prefetch[0] < 30.0:
            shot = self._prefetch[1]
        if shot is None:
            shot = self.screen.capture()
        self._prefetch = None
        if shot is None:
            return None, False
        same = not (always and refers) and (
            self._last_sent_hash is not None and self._last_sent_ts is not None
            and now - self._last_sent_ts <= self.cfg.screen.reuse_window_seconds
            and hamming(shot.dhash, self._last_sent_hash) <= self.cfg.screen.dhash_distance
        )
        if same:
            self._last_sent_ts = now   # aynı konu sürüyor: pencereyi uzat, görüntüyü tekrar gönderme
            return None, True
        self._last_sent_hash, self._last_sent_ts = shot.dhash, now
        return shot, False

    # ------------------------------------------------------------------ konuşma çıktısı
    def _rate_pct(self) -> int:
        m = self.cfg.modes
        base = {Mode.SLOW: m.slow_rate_pct, Mode.STREET: m.street_rate_pct, Mode.EXAM: m.exam_rate_pct}[
            self.shared.get("mode")]
        return max(-50, min(100, base + self.cfg.tts.rate_pct))      # + panelden seçilen kullanıcı hızı

    def _say(self, turn: int, text: str, offline_only: bool = False) -> None:
        text = clean_for_tts(text)
        if text:
            self.bus.publish(SpeakRequest(text, turn, rate_pct=self._rate_pct(), offline_only=offline_only))

    def _end_speech(self, turn: int) -> None:
        self.bus.publish(SpeakRequest("", turn, is_last=True))

    def _say_and_end(self, turn: int, text: str, offline_only: bool = False) -> None:
        self._say(turn, text, offline_only)
        self._end_speech(turn)

    def _current(self, turn: int) -> bool:
        return self.shared.get("current_turn") == turn

    # ------------------------------------------------------------------ akış A: sesli soru
    def _handle_utterance(self, ev: UtteranceReady) -> None:
        turn = ev.turn_id
        if not self._current(turn):
            return                                   # araya girildi, bu tur eski
        if self.shared.get("offline"):
            self.bus.publish(TurnFinished(turn))
            return
        t0 = time.monotonic()
        try:
            text = self.stt.transcribe(ev.pcm, ev.sample_rate)
        except NetworkError:
            self._go_offline(turn)
            return
        if not text or not self._current(turn):
            self.bus.publish(TurnFinished(turn))
            return
        self.log.info("Soru alındı (%d karakter, STT %.1f sn).", len(text), time.monotonic() - t0)
        self.log.debug("Soru: %s", text)

        if self.shared.get("awaiting_name"):                       # "Sana nasıl hitap edeyim?" sorusunun cevabı
            self._learn_name(text, turn)
            return

        # Bekleyen "emin misin?" sorusuna cevap mı?
        if self.actions is not None and self.actions.has_pending():
            reply = self.actions.handle_confirmation(text)
            if reply is not None:
                self._say_and_end(turn, reply)
                return

        proactive_recent = (time.monotonic() - self.shared.get("last_proactive_ts")) <= self.cfg.proactive.feedback_window
        cmd = detect_voice_command(text, proactive_recent)
        if cmd is not None:
            self._run_command(cmd, turn)
            return

        if needs_camera(text):
            self._answer_from_camera(text, turn, t0)
            return

        # Bilgisayar komutu mu? (uygulama aç, pencereye geç, sesi kıs, hatırlat, not al...)
        if self.actions is not None and self.actions.looks_like_command(text):
            try:
                reply = self.actions.handle(text)
            except NetworkError:
                self._go_offline(turn)
                return
            except NoKeysError:
                self._no_keys(turn, None)
                return
            except AllRestingError as exc:              # komut modellerinin limiti dolu
                self.log.warning("%s", exc)
                reply = prompts.limit_message(exc.wait)
            except Exception as exc:                    # planlayıcı hatası: normal ders akışıyla devam
                self.log.warning("Komut planlanamadı (%s); soru olarak cevaplanacak.", exc)
                reply = None
            if reply is not None:
                if self._current(turn):
                    self._say_and_end(turn, reply)
                else:
                    self.bus.publish(TurnFinished(turn))
                return                                  # komutlar ders hafızasına yazılmaz (model taklit etmesin)

        # "Seçtiğim kısmı açıkla": seçili metin birebir alınır (görüntüden okumaya göre kesin ve ucuz)
        selection = self._selected_text(text)
        user_text = text
        if selection:
            shot, unchanged = None, False
            user_text = f"{text}\n\n[{self.name_}'ın ekranda seçtiği metin]:\n«{selection}»"
        else:
            hint = " ekrandaki" if wants_selection(text) else ""     # seçim alınamadıysa ekrana bak
            shot, unchanged = self._decide_image(text + hint)
        explicit = is_stuck_again(text)
        screen_flag = "selection" if selection else "attached" if shot else ("unchanged" if unchanged else "none")
        mode: Mode = self.shared.get("mode")
        messages = self._build_messages(
            prompts.build_system_prompt(self.name_, mode, explicit, screen_flag,
                                        camera_note=prompts.camera_note(self.shared.snapshot(), self.name_),
                                        persona=self.cfg.app.persona,
                                        emotion=prompts.emotion_context(self.shared.snapshot(), self.name_,
                                                                        self.cfg.app.persona)),
            user_text, shot,
        )
        spoken = self._stream_reply(messages, turn, vision=shot is not None, t0=t0,
                                    max_tokens=self.cfg.llm.max_tokens)
        if spoken:
            self.memory.add_turn(text, spoken, screen_shared=shot is not None)
            self.memory.compress_async(self._summarize)
            if self.notebook is not None:
                self.notebook.add_qa(text, spoken, screen=shot is not None)

    def _selected_text(self, text: str) -> str:
        kind = wants_selection(text) if self.selection_fn is not None else None
        if kind is None:
            return ""
        try:
            return (self.selection_fn(copy=(kind == "selection")) or "").strip()
        except Exception as exc:
            self.log.warning("Seçili metin alınamadı: %s", exc)
            return ""

    def _build_messages(self, system: str, user_text: str, shot: Optional[Shot]) -> List[dict]:
        msgs: List[dict] = [{"role": "system", "content": system}]
        if self.memory.summary:
            msgs.append({"role": "system", "content": f"Önceki konuşmanın kısa özeti: {self.memory.summary}"})
        msgs.extend(self.memory.messages())
        if shot is not None:
            msgs.append({"role": "user", "content": [
                {"type": "text", "text": user_text},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{shot.b64}"}},
            ]})
        else:
            msgs.append({"role": "user", "content": user_text})
        return msgs

    def _stream_reply(self, messages: List[dict], turn: int, vision: bool, t0: float, max_tokens: int,
                      fallback: Optional[str] = None, go_offline: bool = True) -> str:
        """LLM akışını cümlelere böler, biter bitmez TTS'e yollar. Seslendirilen metni döndürür."""
        splitter = SentenceSplitter()
        spoken: List[str] = []
        first_logged = False
        limit_msg: Optional[str] = None

        def emit(sentences: List[str]) -> None:
            nonlocal first_logged
            for s in sentences:
                self._say(turn, s)
                spoken.append(s)
                if not first_logged:
                    first_logged = True
                    self.log.info("İlk cümle TTS'e %.2f sn'de gönderildi.", time.monotonic() - t0)

        try:
            for delta in self.client.chat_stream(
                messages, vision=vision, max_tokens=max_tokens,
                on_wait=lambda: self._say(turn, prompts.rate_wait_message()),
            ):
                if not self._current(turn):
                    self.log.info("Araya girildi; üretim iptal edildi.")
                    return " ".join(spoken)           # TurnFinished'ı yeni tur yönetir
                emit(splitter.feed(delta))
            emit(splitter.flush())
        except NetworkError:
            if go_offline and not spoken:
                self._go_offline(turn)
                return ""
            self.log.warning("Ağ hatası; yanıt yarıda kaldı.")
        except NoKeysError:
            if not spoken:
                self._no_keys(turn, fallback)
                return ""
        except AllRestingError as exc:
            self.log.warning("%s", exc)
            limit_msg = prompts.limit_message(exc.wait)
        except GroqError as exc:
            self.log.warning("LLM hatası: %s", exc)

        if not spoken:
            if self._current(turn):
                self._say_and_end(turn, fallback or limit_msg or prompts.GENERIC_ERROR_MESSAGE)
            return fallback or ""
        self._end_speech(turn)
        return " ".join(spoken)

    def _summarize(self, text: str) -> str:
        return self.client.chat_once([
            {"role": "system", "content": "Aşağıdaki öğretmen-öğrenci konuşmasını, konuşulan konuları ve kullanıcının "
                                          "takıldığı yerleri koruyarak en fazla 80 kelimelik tek paragraf Türkçe özetle."},
            {"role": "user", "content": text},
        ], max_tokens=200)

    # ------------------------------------------------------------------ yerel komutlar
    def _run_command(self, cmd, turn: int) -> None:
        name = self.name_
        if cmd.kind == "mode":
            self.shared.update(mode=cmd.mode)
            self._say_and_end(turn, prompts.MODE_ANNOUNCE[cmd.mode].format(name=name))
        elif cmd.kind == "dnd":
            minutes = self.cfg.proactive.dnd_minutes
            self.bus.publish(DoNotDisturb(minutes))
            self._say_and_end(turn, f"Tamam {name}, {int(minutes)} dakika boyunca seni rahatsız etmeyeceğim.")
        elif cmd.kind == "dismiss":
            self.bus.publish(ProactiveFeedback())
            self._say_and_end(turn, "Tamam, rahat bırakıyorum. İhtiyacın olursa seslen.")
        elif cmd.kind == "help":
            self._say_and_end(turn, prompts.HELP_MESSAGE)
        elif cmd.kind == "shutdown":
            self.log.info("Sesli kapatma komutu alındı.")
            self._say_and_end(turn, f"Tamam {name}, görüşürüz! İyi çalışmalar.", offline_only=self.shared.get("offline"))
            threading.Thread(target=self._shutdown_after_goodbye, args=(turn,), daemon=True,
                             name="ShutdownAfterGoodbye").start()

    def _shutdown_after_goodbye(self, turn: int, max_wait: float = 8.0) -> None:
        """Veda cümlesi bitince (ya da en fazla max_wait sn sonra) tüm uygulamayı kapatır."""
        start = time.monotonic()
        spoke = False
        while not self.stop_event.is_set():
            elapsed = time.monotonic() - start
            if elapsed > max_wait:
                break
            if self.shared.get("avatar_state") == AvatarState.SPEAKING:
                spoke = True
            elif spoke or elapsed > 4.0:        # veda bitti (ya da ses hiç çalınamadı)
                break
            time.sleep(0.1)
        time.sleep(0.3)
        self.stop_event.set()

    def _cycle_mode(self) -> None:
        cur: Mode = self.shared.get("mode")
        new = _MODE_ORDER[(_MODE_ORDER.index(cur) + 1) % len(_MODE_ORDER)]
        self.shared.update(mode=new)
        turn = self.shared.bump_turn()
        self._say_and_end(turn, prompts.MODE_ANNOUNCE[new].format(name=self.name_))

    # ------------------------------------------------------------------ akış B/C/D: proaktif
    def _handle_proactive(self, ev: ProactiveTrigger) -> None:
        turn, kind = ev.turn_id, ev.kind
        if not self._current(turn):
            return
        fallback = prompts.proactive_fallback(kind, self.name_)
        mode: Mode = self.shared.get("mode")
        system = prompts.build_proactive_prompt(
            kind, self.name_, mode, persona=self.cfg.app.persona,
            emotion=prompts.emotion_context(self.shared.snapshot(), self.name_, self.cfg.app.persona))
        shot = None
        if kind in ("confusion", "idle"):
            shot = self.screen.capture()              # tetik anındaki ekran
            if shot is not None:
                self._last_sent_hash, self._last_sent_ts = shot.dhash, time.monotonic()
        messages: List[dict] = [{"role": "system", "content": system}]
        if self.memory.summary:
            messages.append({"role": "system", "content": f"Önceki konuşmanın kısa özeti: {self.memory.summary}"})
        messages.extend(self.memory.messages()[-4:])
        if shot is not None:
            messages.append({"role": "user", "content": [
                {"type": "text", "text": "Lütfen tek cümlelik nazik sorunu sor."},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{shot.b64}"}},
            ]})
        else:
            messages.append({"role": "user", "content": "Lütfen tek cümlelik mesajını söyle."})
        # API erişilemezse sabit yedek cümle seslendirilir (proaktifte çevrimdışı moda geçilmez).
        spoken = self._stream_reply(messages, turn, vision=shot is not None, t0=time.monotonic(),
                                    max_tokens=self.cfg.llm.proactive_max_tokens, fallback=fallback, go_offline=False)
        if spoken:
            self.memory.add_assistant_only(spoken)

    # ------------------------------------------------------------------ çevrimdışı / anahtar yok
    def _go_offline(self, turn: int) -> None:
        self.log.warning("İnternet bağlantısı yok; çevrimdışı moda geçildi, 10 sn'de bir denenecek.")
        self.bus.publish(ErrorEvent("BrainWorker", "bağlantı yok", offline=True))
        self._last_ping = time.monotonic()
        self.shared.update(offline=True)
        self._say_and_end(turn, prompts.OFFLINE_MESSAGE, offline_only=True)

    def _no_keys(self, turn: int, fallback: Optional[str]) -> None:
        if not self._warned_no_keys:
            self._warned_no_keys = True
            self._say_and_end(turn, prompts.NO_KEYS_MESSAGE, offline_only=True)
        else:
            self.bus.publish(TurnFinished(turn))


if __name__ == "__main__":
    # Sahte istemci/STT/ekranla uçtan uca akış testi (ağ, mikrofon ve ekran gerekmez).
    from config import load_config

    cfg = load_config()
    cfg.app.user_name = "Yakup"

    class FakeClient:
        def __init__(self):
            self.keys = type("K", (), {"usable_count": lambda self: 1})()
            self.calls: List[dict] = []
            self.mode = "ok"

        def verify_models(self):
            return []

        def ping(self):
            return True

        def chat_stream(self, messages, vision=False, on_wait=None, max_tokens=None) -> Iterator[str]:
            self.calls.append({"vision": vision, "n": len(messages)})
            self.last_messages = messages
            if self.mode == "net":
                raise NetworkError("yok")
            for part in ["Ekranda bir for döngüsü var. ", "Bir'den ona kadar sayıyor. ", "Buraya kadar tamam mı?"]:
                yield part

        def chat_once(self, messages, model=None, max_tokens=200):
            return "özet"

    class FakeStt:
        text = "Ekrandaki bu döngü ne yapıyor?"

        def transcribe(self, pcm, sr):
            return self.text

    class FakeScreen:
        n = 0

        def capture(self):
            FakeScreen.n += 1
            return Shot("QUJD", 0b1010, (10, 10), 3)

    bus, shared, stop = EventBus(), SharedState(Mode.STREET), threading.Event()
    out_q = bus.subscribe("test", SpeakRequest, TurnFinished, ErrorEvent, DoNotDisturb)
    client = FakeClient()
    w = BrainWorker(cfg, bus, shared, stop, client, FakeStt(), FakeScreen(), ConversationMemory(10))
    w._startup_checks()

    def drain() -> list:
        items = []
        while not out_q.empty():
            items.append(out_q.get_nowait())
        return items

    # 1) Ekrana atıf yapan soru -> vision + cümle cümle SpeakRequest + son işaret
    turn = shared.bump_turn()
    w._handle_utterance(UtteranceReady(turn, b"\x00\x00" * 16000, 16000))
    items = drain()
    texts = [i.text for i in items if isinstance(i, SpeakRequest) and i.text]
    assert client.calls[-1]["vision"] is True
    assert texts == ["Ekranda bir for döngüsü var.", "Bir'den ona kadar sayıyor.", "Buraya kadar tamam mı?"], texts
    assert items[-1].is_last and items[-1].turn_id == turn

    # 2) Aynı ekran, aynı konu: görüntü tekrar gönderilmez
    turn = shared.bump_turn()
    w._handle_utterance(UtteranceReady(turn, b"\x00\x00" * 16000, 16000))
    drain()
    assert client.calls[-1]["vision"] is False

    # 3) Sesli komut LLM'e gitmeden yerelde yakalanır
    FakeStt.text = "Yavaş anlat"
    n_calls = len(client.calls)
    turn = shared.bump_turn()
    w._handle_utterance(UtteranceReady(turn, b"\x00\x00" * 16000, 16000))
    assert shared.get("mode") == Mode.SLOW and len(client.calls) == n_calls
    assert any(isinstance(i, SpeakRequest) and "tane tane" in i.text for i in drain())

    # 4) Barge-in: tur değişince üretim durur
    FakeStt.text = "Pisagor teoremi nedir?"
    turn = shared.bump_turn()
    orig = client.chat_stream

    def stream_with_interrupt(*a, **k):
        it = orig(*a, **k)
        yield next(it)
        shared.bump_turn()   # kullanıcı araya girdi
        yield from it

    client.chat_stream = stream_with_interrupt
    w._handle_utterance(UtteranceReady(turn, b"\x00\x00" * 16000, 16000))
    spoken_after = [i for i in drain() if isinstance(i, SpeakRequest) and i.text]
    assert len(spoken_after) <= 1, spoken_after
    client.chat_stream = orig

    # 5) Ağ yoksa çevrimdışı uyarısı
    client.mode = "net"
    turn = shared.bump_turn()
    w._handle_utterance(UtteranceReady(turn, b"\x00\x00" * 16000, 16000))
    items = drain()
    assert any(isinstance(i, ErrorEvent) and i.offline for i in items)
    assert any(isinstance(i, SpeakRequest) and i.offline_only for i in items)
    shared.update(offline=False)

    # 6) Proaktif akış: API yoksa sabit yedek cümle
    turn = shared.bump_turn()
    w._handle_proactive(ProactiveTrigger("confusion", turn))
    items = drain()
    assert any(isinstance(i, SpeakRequest) and i.text == "Hey Yakup, oraya biraz kilitlendin sanki, takıldığın bir yer mi var?"
               for i in items), items

    # 7) Kamera sorusu: ekran DEĞİL, kameranın son karesi görüntü modeline gider
    import tempfile
    from pathlib import Path

    client.mode = "ok"
    shared.update(offline=False)
    FakeStt.text = "Beni görüyor musun?"
    screens_before = FakeScreen.n
    shared.update(latest_camera_frame=b"\xff\xd8CAMFRAME", camera_frame_ts=time.monotonic(), camera_ok=True)
    turn = shared.bump_turn()
    w._handle_utterance(UtteranceReady(turn, b"\x00\x00" * 16000, 16000))
    drain()
    parts = client.last_messages[-1]["content"]
    assert client.calls[-1]["vision"] is True and FakeScreen.n == screens_before
    assert base64.b64encode(b"\xff\xd8CAMFRAME").decode() in parts[1]["image_url"]["url"]
    assert "KAMERASINDAN" in client.last_messages[0]["content"]
    shared.update(latest_camera_frame=b"", camera_frame_ts=0.0)          # kamera yok: uydurma yok
    turn = shared.bump_turn()
    n_calls = len(client.calls)
    w._handle_utterance(UtteranceReady(turn, b"\x00\x00" * 16000, 16000))
    _d = drain()
    assert len(client.calls) == n_calls and any("göremiyorum" in i.text for i in _d if isinstance(i, SpeakRequest)), (len(client.calls), n_calls, _d)

    # 8) Araya girme: kısa insansı tepki (aynı turda, son işaretsiz)
    turn = shared.bump_turn()
    w._barge_in_filler(turn)
    fl = [i for i in drain() if isinstance(i, SpeakRequest)]
    assert len(fl) == 1 and fl[0].text in prompts.BARGE_IN_FILLERS and not fl[0].is_last and fl[0].turn_id == turn

    # 9) Kullanıcı adı boşsa: ilk açılışta sor, cevabı kaydet (config + SharedState), sonra o adla hitap et
    tmp_yaml = Path(tempfile.mkdtemp()) / "c.yaml"
    tmp_yaml.write_bytes(b"app:\r\n  user_name: ''\r\n")
    cfg2 = load_config()
    cfg2.app.user_name, cfg2.config_path = "", tmp_yaml
    shared2 = SharedState(Mode.STREET)
    out2 = bus.subscribe("test2", SpeakRequest, TurnFinished)
    w2 = BrainWorker(cfg2, bus, shared2, stop, client, FakeStt(), FakeScreen(), ConversationMemory(10))
    assert w2.name_ == prompts.DEFAULT_ADDRESS and not w2._name_known
    w2._ask_name_at = time.monotonic() - 1
    shared2.set_state(AvatarState.SPEAKING)
    w2._maybe_ask_name()                                                 # konuşurken sorma
    assert out2.empty()
    shared2.set_state(AvatarState.IDLE)
    w2._maybe_ask_name()
    asked = []
    while not out2.empty():
        asked.append(out2.get_nowait())
    assert any(isinstance(i, SpeakRequest) and i.text == prompts.NAME_QUESTION for i in asked) and shared2.get("awaiting_name")
    FakeStt.text = "Bana Ayşe diyebilirsin"
    turn = shared2.bump_turn()
    w2._handle_utterance(UtteranceReady(turn, b"\x00\x00" * 16000, 16000))
    assert w2.name_ == "Ayşe" and shared2.get("user_name") == "Ayşe" and not shared2.get("awaiting_name")
    assert load_config(tmp_yaml).app.user_name == "Ayşe" and b"\r\n" in tmp_yaml.read_bytes()
    assert "Ayşe" in prompts.build_system_prompt(w2.name_, Mode.STREET)
    print("brain_worker testi geçti.")
