"""Groq (OpenAI uyumlu) istemcisi: akışlı sohbet, vision ve Whisper çağrıları.

Neden httpx: durum kodlarını ve `retry-after` başlığını doğrudan okumak, SSE akışını denetlemek ve
anahtar döndürmeyi kendimiz yönetmek için. Kullanılan uç noktalar (belgelenmiş):
  POST {api_base}/chat/completions        (stream=true -> "data: {...}" SSE satırları, "[DONE]" ile biter)
  POST {api_base}/audio/transcriptions    (multipart: file, model, language, response_format)
  GET  {api_base}/models

Test: ai_tutor klasöründeyken `python -m brain.groq_client` (ağ gerektirmeyen kısımlar sınanır)
"""
from __future__ import annotations

import dataclasses
import json
import math
import re
import threading
import time
from typing import Callable, Iterator, List, Optional

import httpx

from brain.key_manager import ApiKeyManager, RateLimiter
from config import Config, ModelsCfg
from utils.logger import get_logger

log = get_logger("groq")


class GroqError(Exception):
    """Yeniden denemenin anlamsız olduğu API hatası (400, 404, 413 vb.)."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class NetworkError(GroqError):
    """İnternet/DNS/bağlantı hatası."""


class NoKeysError(GroqError):
    """Kullanılabilir API anahtarı yok (hiç tanımlı değil ya da hepsi geçersiz)."""


class AllRestingError(GroqError):
    """Tüm anahtarlar bu model için dinlenmede."""

    def __init__(self, model: str, wait: float) -> None:
        super().__init__(f"'{model}' için tüm anahtarlar dinlenmede ({wait:.0f} sn)")
        self.model = model
        self.wait = wait


NO_IMAGE_NOTE = (" [Not: ekran görüntüsünü okuyan modelin kullanım limiti şu an dolu, bu yüzden ekran sana ulaşmadı. "
                 "Soru ekrandaki bir şeyle ilgiliyse tek cümleyle şunu söyle: 'Ekran okuma limitim şu an dolu; "
                 "yazıyı fareyle seçip \"seçtiğim kısmı açıkla\" de ya da birazdan tekrar sor.' Ekranı görmediğin sürece "
                 "içeriğini uydurma ve ekranı göremediğini genel olarak iddia etme.]")
# Araç çağrısını (function calling) desteklediği bilinen modeller: komut planlayıcı için yedek seçimi
TOOL_MODELS = ("openai/gpt-oss-20b", "openai/gpt-oss-120b", "qwen/qwen3.8-27b", "llama-3.3-70b-versatile",
               "llama-3.1-8b-instant", "minimaxai/minimax-m2.7")


def strip_images(messages: List[dict], note: bool = False) -> List[dict]:
    """Görüntü parçalarını atıp yalnızca metni bırakır (vision erişilemezse metin modeline düşmek için).
    note=True: görüntüsü atılan mesaja 'ekranı göremiyorsun' notu eklenir."""
    out = []
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            text = " ".join(p.get("text", "") for p in content if p.get("type") == "text").strip()
            had_image = any(p.get("type") == "image_url" for p in content)
            out.append({**m, "content": text + (NO_IMAGE_NOTE if note and had_image else "")})
        else:
            out.append(m)
    return out


def _tokens(name: str) -> set:
    return {t for t in re.split(r"[-/._:]+", name.lower()) if t}


def model_kind(model_id: str) -> str:
    """Model kimliğinden tür tahmini: stt | vision | chat | other (isimden bağımsız genel sezgi)."""
    m = model_id.lower()
    if "whisper" in m:
        return "stt"
    if any(x in m for x in ("guard", "tts", "orpheus", "embed", "safeguard", "distil-whisper")):
        return "other"
    if any(x in m for x in ("llama-4", "scout", "maverick", "vision")):
        return "vision"
    return "chat"


# Görüntü (vision) destekli model tercih sırası; hesapta bulunan ilki seçilir. Listede yoksa isimden tahmin edilir.
VISION_PREFERENCE = (
    "meta-llama/llama-4-scout-17b-16e-instruct", "meta-llama/llama-4-maverick-17b-128e-instruct",
    "llama-3.2-90b-vision-preview", "llama-3.2-11b-vision-preview", "llama-3.2-90b-vision", "llama-3.2-11b-vision",
)
_VISION_NAME_RE = re.compile(r"vision|(?:^|[-/_])vl(?:[-_]|$)|pixtral|llama-4|scout|maverick|qwen\d?[-/.]?(?:3\.[5-9]|[4-9])")


def vision_candidates(available: List[str]) -> List[str]:
    """Hesaptaki görüntü destekli modeller, en çok tercih edilenden başlayarak (koruma/tts/stt modelleri hariç)."""
    ordered = [m for pref in VISION_PREFERENCE for m in available if m == pref]
    rest = [m for m in available if m not in ordered and model_kind(m) != "stt"
            and not any(x in m.lower() for x in ("guard", "tts", "orpheus", "embed"))
            and (model_kind(m) == "vision" or _VISION_NAME_RE.search(m.lower()))]
    return ordered + rest


def pick_substitute(missing: str, kind: str, available: List[str]) -> Optional[str]:
    """Aynı türden, adı en çok benzeyen mevcut modeli seçer (Jaccard benzerliği)."""
    candidates = [m for m in available if model_kind(m) == kind]
    if not candidates:
        return None
    want = _tokens(missing)

    def score(m: str) -> float:
        t = _tokens(m)
        return len(want & t) / max(1, len(want | t))

    return max(candidates, key=score)


class GroqClient:
    def __init__(self, cfg: Config, keys: Optional[ApiKeyManager] = None,
                 stop_event: Optional[threading.Event] = None) -> None:
        self.cfg = cfg
        self.models: ModelsCfg = dataclasses.replace(cfg.models)   # doğrulama sonrası etkin adlar
        self.keys = keys or ApiKeyManager(cfg.groq_keys, cfg.groq.max_backoff_seconds)
        self.limiter = RateLimiter(cfg.groq.max_requests_per_minute)
        self.stop_event = stop_event or threading.Event()
        timeout = httpx.Timeout(connect=cfg.groq.connect_timeout, read=cfg.groq.read_timeout, write=15.0, pool=10.0)
        self._http = httpx.Client(timeout=timeout)
        self._no_tools: set = set()       # araç çağrısını desteklemediği görülen modeller

    def close(self) -> None:
        self._http.close()

    # ------------------------------------------------------------------ çekirdek istek döngüsü
    def _execute(self, model: str, build: Callable[[str], httpx.Request], stream: bool = False) -> httpx.Response:
        """Anahtar döndürme + yeniden deneme mantığı. Başarılı (200) yanıtı döndürür."""
        if self.keys.usable_count() == 0:
            raise NoKeysError("Kullanılabilir API anahtarı yok. .env dosyasındaki GROQ_API_KEYS değerini kontrol et.")
        while True:
            key = self.keys.acquire(model)
            if key is None:
                wait = self.keys.earliest_available(model)
                if math.isinf(wait):
                    raise NoKeysError("Tüm API anahtarları geçersiz görünüyor (401/403).")
                raise AllRestingError(model, wait)
            self.limiter.acquire()
            tries = 1 + max(0, self.cfg.groq.max_5xx_retries)
            for attempt in range(tries):
                try:
                    resp = self._http.send(build(key), stream=stream)
                except (httpx.ConnectError, httpx.ConnectTimeout, httpx.NetworkError) as exc:
                    raise NetworkError(f"Ağa bağlanılamadı: {type(exc).__name__}") from exc
                except httpx.TimeoutException:
                    if attempt + 1 < tries:
                        time.sleep(0.5 * (attempt + 1))
                        continue
                    self.keys.report_failure(key, model)
                    break
                except httpx.HTTPError as exc:
                    raise NetworkError(f"HTTP hatası: {type(exc).__name__}") from exc

                status = resp.status_code
                if status == 200:
                    self.keys.report_success(key, model)
                    return resp
                body = self._read_error(resp)
                if status == 429:
                    ra = resp.headers.get("retry-after")
                    try:
                        retry_after = float(ra) if ra is not None else None
                    except ValueError:
                        retry_after = None
                    self.keys.report_rate_limited(key, model, retry_after)
                    break
                if status in (401, 403):
                    self.keys.report_auth_error(key)
                    break
                if status >= 500:
                    if attempt + 1 < tries:
                        time.sleep(0.5 * (attempt + 1))
                        continue
                    self.keys.report_failure(key, model)
                    break
                raise GroqError(f"API hatası {status}: {body[:200]}", status)
            # bu anahtar sonuç vermedi: döngü başına dönüp sıradakini dene

    @staticmethod
    def _read_error(resp: httpx.Response) -> str:
        try:
            resp.read()
            data = resp.json()
            return str(data.get("error", {}).get("message", resp.text))
        except Exception:
            return ""
        finally:
            resp.close()

    def _post_json(self, path: str, payload: dict, stream: bool = False) -> Callable[[str], httpx.Request]:
        url = f"{self.models.api_base}{path}"
        return lambda key: self._http.build_request(
            "POST", url, json=payload, headers={"Authorization": f"Bearer {key}"}
        )

    # ------------------------------------------------------------------ sohbet
    QUIET_WAIT_SECONDS = 3.0     # bundan kısa limit beklemelerinde kullanıcıya hiçbir şey söylenmez
    MAX_WAIT_SECONDS = 8.0       # bundan uzun bekleme gerekiyorsa beklenmez; AllRestingError verilir

    def chat_stream(self, messages: List[dict], vision: bool = False,
                    on_wait: Optional[Callable[[], None]] = None,
                    max_tokens: Optional[int] = None) -> Iterator[str]:
        """Yanıtı parça parça (delta metin) üretir.

        Model sırası: görüntü varsa [vision, chat, chat_fallback], yoksa [chat, chat_fallback]. Bir modelin
        limiti doluysa beklemek yerine sıradakine geçilir; görüntüsüz modele düşülürse mesaja "ekranı şu an
        göremiyorsun" notu eklenir (model görmediği ekranı uydurmasın). Hepsi doluysa ve en kısa bekleme
        MAX_WAIT_SECONDS'tan azsa beklenip yeniden denenir; daha uzunsa AllRestingError verilir.
        """
        m = self.models
        vis = [m.vision] + ([m.vision_fallback] if m.vision_fallback else [])
        order: List[str] = [*vis, m.chat, m.chat_fallback] if vision else [m.chat, m.chat_fallback]
        candidates = list(dict.fromkeys(order))

        def prepared(model: str) -> List[dict]:
            return messages if (vision and model in vis) else strip_images(messages, note=vision)

        waits: List[tuple] = []
        last_error: Optional[GroqError] = None
        for model in candidates:
            try:
                yield from self._stream_one(model, prepared(model), max_tokens)
                return
            except AllRestingError as exc:
                waits.append((exc.wait, model))
                log.warning("%s", exc)
            except NetworkError:
                raise
            except NoKeysError:
                raise
            except GroqError as exc:
                last_error = exc
                log.warning("'%s' modeli başarısız (%s); sıradaki modele geçiliyor.", model, exc)
        if not waits:
            raise last_error or GroqError("Hiçbir model yanıt veremedi.")
        wait, model = min(waits)
        if wait > self.MAX_WAIT_SECONDS:
            raise AllRestingError(model, wait)
        if on_wait is not None and wait > self.QUIET_WAIT_SECONDS:
            on_wait()
        log.info("Tüm modeller limitte; %.1f sn bekleniyor.", wait)
        if self.stop_event.wait(wait + 0.2):
            return
        yield from self._stream_one(model, prepared(model), max_tokens)

    def _stream_one(self, model: str, messages: List[dict], max_tokens: Optional[int]) -> Iterator[str]:
        payload = {
            "model": model,
            "messages": messages,
            "stream": True,
            "temperature": self.cfg.llm.temperature,
            "max_tokens": max_tokens or self.cfg.llm.max_tokens,
        }
        if model.startswith("openai/gpt-oss"):
            payload["reasoning_effort"] = "low"          # sesli sohbette hız önemli: kısa düşünme
        resp = self._execute(model, self._post_json("/chat/completions", payload), stream=True)
        try:
            for line in resp.iter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    delta = json.loads(data)["choices"][0]["delta"].get("content")
                except (ValueError, KeyError, IndexError):
                    continue
                if delta:
                    yield delta
        except httpx.HTTPError as exc:
            raise NetworkError(f"Akış kesildi: {type(exc).__name__}") from exc
        finally:
            resp.close()

    def chat_once(self, messages: List[dict], model: Optional[str] = None, max_tokens: int = 200) -> str:
        """Akışsız tek yanıt (özetleme gibi arka plan işleri için)."""
        model = model or self.models.chat_fallback
        payload = {"model": model, "messages": strip_images(messages), "stream": False,
                   "temperature": 0.3, "max_tokens": max_tokens}
        resp = self._execute(model, self._post_json("/chat/completions", payload))
        try:
            resp.read()
            return str(resp.json()["choices"][0]["message"]["content"]).strip()
        finally:
            resp.close()

    def chat_vision_once(self, messages: List[dict], max_tokens: int = 300) -> str:
        """Görüntülü mesajı (models.vision, yoksa vision_fallback) akışsız yanıtlatır; görüntüler korunur.
        Ekran koordinatı bulma gibi arka plan işleri için."""
        last: Optional[Exception] = None
        for model in [m for m in (self.models.vision, self.models.vision_fallback) if m]:
            payload = {"model": model, "messages": messages, "stream": False, "temperature": 0.1, "max_tokens": max_tokens}
            try:
                resp = self._execute(model, self._post_json("/chat/completions", payload))
            except GroqError as exc:
                last = exc
                continue
            try:
                resp.read()
                return str(resp.json()["choices"][0]["message"]["content"] or "").strip()
            finally:
                resp.close()
        raise last or GroqError("Görüntü destekli model ayarlı değil.")

    def chat_tools(self, messages: List[dict], tools: List[dict], models: Optional[List[str]] = None,
                   max_tokens: int = 400) -> tuple:
        """Araç çağrılı (function calling) akışsız istek. (yanıt mesajı sözlüğü) döndürür.
        Model sırası: [action, action_fallback]; limit/hata olursa sıradakine geçer."""
        order = list(dict.fromkeys(models or [self.models.action, self.models.action_fallback]))
        order = [mdl for mdl in order if mdl not in self._no_tools] or order
        last: Optional[GroqError] = None
        for attempt in range(2):
            waits: List[float] = []
            for model in order:
                payload = {"model": model, "messages": messages, "tools": tools, "tool_choice": "auto",
                           "stream": False, "temperature": 0.1, "max_tokens": max_tokens}
                if model.startswith("openai/gpt-oss"):
                    payload["reasoning_effort"] = "low"
                try:
                    resp = self._execute(model, self._post_json("/chat/completions", payload))
                except (NetworkError, NoKeysError):
                    raise
                except AllRestingError as exc:
                    last = exc
                    waits.append(exc.wait)
                    log.warning("Komut planlayıcı '%s' limitte (%.0f sn); sıradaki deneniyor.", model, exc.wait)
                    continue
                except GroqError as exc:
                    last = exc
                    if "tool" in str(exc).lower() and "not supported" in str(exc).lower():
                        self._no_tools.add(model)             # bu oturumda bir daha deneme
                    log.warning("Komut planlayıcı '%s' başarısız (%s); sıradaki deneniyor.", model, exc)
                    continue
                try:
                    resp.read()
                    return resp.json()["choices"][0]["message"]
                finally:
                    resp.close()
            # Hepsi limitteyse ve bekleme kısaysa (dakikalık limit) bir kez bekleyip yeniden dene
            if attempt == 0 and waits and len(waits) == len(order) and min(waits) <= 8.0:
                if self.stop_event.wait(min(waits) + 0.3):
                    break
                continue
            break
        raise last or GroqError("Komut planlayıcı yanıt veremedi.")

    # ------------------------------------------------------------------ Whisper
    def transcribe(self, wav_bytes: bytes, language: str = "tr", prompt: str = "") -> str:
        """prompt: Whisper'a ipucu kelimeler (uygulama adları gibi özel adların doğru yazılması için)."""
        model = self.models.stt
        url = f"{self.models.api_base}/audio/transcriptions"

        def build(key: str) -> httpx.Request:
            return self._http.build_request(
                "POST", url, headers={"Authorization": f"Bearer {key}"},
                files={"file": ("audio.wav", wav_bytes, "audio/wav")},
                data={"model": model, "language": language, "response_format": "json", "temperature": "0",
                      **({"prompt": prompt} if prompt else {})},
            )

        resp = self._execute(model, build)
        try:
            resp.read()
            return str(resp.json().get("text", "")).strip()
        finally:
            resp.close()

    # ------------------------------------------------------------------ modeller ve bağlantı
    def list_models(self) -> List[str]:
        url = f"{self.models.api_base}/models"
        resp = self._execute("__models__", lambda key: self._http.build_request(
            "GET", url, headers={"Authorization": f"Bearer {key}"}))
        try:
            resp.read()
            return sorted(str(d["id"]) for d in resp.json().get("data", []))
        finally:
            resp.close()

    def verify_models(self) -> List[str]:
        """Config'teki modelleri Groq listesiyle karşılaştırır; eksik olanı aynı türden bir modelle değiştirir.
        Türkçe uyarı mesajlarının listesini döndürür (ağ/anahtar hatasında boş liste)."""
        try:
            available = self.list_models()
        except GroqError as exc:
            log.warning("Model listesi alınamadı (%s); config'teki adlar olduğu gibi kullanılacak.", exc)
            return []
        notes: List[str] = []
        for attr, kind in (("chat", "chat"), ("chat_fallback", "chat"), ("vision", "vision"), ("stt", "stt"),
                           ("action", "chat"), ("action_fallback", "chat"),
                           ("vision_fallback", "vision")):
            name = getattr(self.models, attr)
            if not name or name in available:
                continue
            if attr == "vision_fallback":              # yedek görüntü modeli yoksa sessizce atla
                others = [m for m in vision_candidates(available) if m != self.models.vision]
                self.models.vision_fallback = others[0] if others else ""
                continue
            if attr == "vision":                       # hesaptaki görüntü destekli modellerden tercih sırasına göre
                cands = vision_candidates(available)
                sub = cands[0] if cands else None
            elif attr.startswith("action"):         # planlayıcı: yalnızca araç çağrısı destekleyen modeller
                sub = next((t for t in TOOL_MODELS if t in available), None)
            else:
                sub = pick_substitute(name, kind, available)
            if sub:
                msg = (f"'{name}' modeli Groq'ta artık yok (emekli edilmiş olabilir). "
                       f"Yerine '{sub}' kullanılıyor. config.yaml içindeki models.{attr} değerini güncelle.")
                setattr(self.models, attr, sub)
            else:
                msg = (f"'{name}' modeli Groq'ta yok ve yerine geçecek aynı türde model bulunamadı. "
                       f"config.yaml içindeki models.{attr} değerini düzelt.")
            log.warning(msg)
            notes.append(msg)
        return notes

    def ping(self) -> bool:
        """İnternet/API erişimi var mı (çevrimdışı iyileşme kontrolü için)."""
        try:
            self.list_models()
            return True
        except AllRestingError:
            return True   # ağ var, sadece limit dolu
        except GroqError:
            return False


if __name__ == "__main__":
    # Ağ gerektirmeyen mantık testleri
    msgs = [{"role": "user", "content": [{"type": "text", "text": "bu ne?"},
                                          {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAA"}}]}]
    assert strip_images(msgs)[0]["content"] == "bu ne?"
    avail = ["llama-3.3-70b-versatile", "llama-3.1-8b-instant", "meta-llama/llama-4-maverick-17b-128e-instruct",
             "whisper-large-v3", "whisper-large-v3-turbo", "playai-tts"]
    assert model_kind("playai-tts") == "other" and model_kind("whisper-large-v3") == "stt"
    assert pick_substitute("meta-llama/llama-4-scout-17b-16e-instruct", "vision", avail) == \
        "meta-llama/llama-4-maverick-17b-128e-instruct"
    assert pick_substitute("llama-3.1-8b-instant-eski", "chat", avail) == "llama-3.1-8b-instant"
    # vision yedek havuzu: tercih sırası, sonra isimden tahmin; koruma/ses modelleri asla seçilmez
    assert vision_candidates(avail) == ["meta-llama/llama-4-maverick-17b-128e-instruct"]
    assert vision_candidates(["llama-3.2-11b-vision-preview", "llama-3.2-90b-vision-preview"])[0] == "llama-3.2-90b-vision-preview"
    acct = ["allam-2-7b", "meta-llama/llama-prompt-guard-2-86m", "openai/gpt-oss-120b", "openai/gpt-oss-20b",
            "qwen/qwen3.8-27b", "whisper-large-v3", "canopylabs/orpheus-v1-english"]
    assert vision_candidates(acct) == ["qwen/qwen3.8-27b"] and vision_candidates(["llama-3.3-70b-versatile"]) == []
    scout = "meta-llama/llama-4-scout-17b-16e-instruct"
    assert vision_candidates([*acct, "llama-3.2-11b-vision-preview", scout])[:2] == [scout, "llama-3.2-11b-vision-preview"]
    assert pick_substitute("x", "stt", ["llama-3.3-70b-versatile"]) is None

    # Sahte taşıma katmanıyla 429 -> anahtar değişimi ve SSE akışı
    from config import load_config

    cfg = load_config()
    calls: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers["Authorization"]
        calls.append(auth[-4:])
        if auth.endswith("aaaa"):
            return httpx.Response(429, headers={"retry-after": "30"}, json={"error": {"message": "limit"}})
        body = ('data: {"choices":[{"delta":{"content":"Merhaba "}}]}\n\n'
                'data: {"choices":[{"delta":{"content":"dünya."}}]}\n\n' "data: [DONE]\n\n")
        return httpx.Response(200, content=body.encode("utf-8"), headers={"content-type": "text/event-stream"})

    mgr = ApiKeyManager(["gsk_aaaa", "gsk_bbbb"])
    client = GroqClient(cfg, mgr)
    client._http = httpx.Client(transport=httpx.MockTransport(handler))
    text = "".join(client.chat_stream([{"role": "user", "content": "selam"}]))
    assert text == "Merhaba dünya.", text
    assert calls == ["aaaa", "bbbb"], calls          # ilk anahtar 429 verdi, ikinciye geçildi
    text2 = "".join(client.chat_stream([{"role": "user", "content": "tekrar"}]))
    assert text2 == "Merhaba dünya." and calls[-1] == "bbbb"   # aaaa dinlenmede, atlandı
    print("groq_client testi geçti.")
