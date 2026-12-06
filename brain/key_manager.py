"""ApiKeyManager: round-robin anahtar seçimi, 429/401/5xx durumlarına göre dinlendirme, istemci tarafı hız sınırı.

Dinlenme süreleri (anahtar, model) çiftine göre tutulur: Groq limitleri modele özeldir, bu yüzden bir
anahtarın ana modelde dinlenmesi yedek modelde kullanılamayacağı anlamına gelmez.
401/403: anahtar oturum boyunca tüm modeller için devre dışı kalır.
Loglarda yalnızca anahtarın son 4 karakteri görünür.

Test: ai_tutor klasöründeyken `python -m brain.key_manager`
"""
from __future__ import annotations

import math
import random
import threading
import time
from collections import deque
from typing import Callable, Deque, Dict, List, Optional, Tuple

from utils.logger import get_logger, mask_key

log = get_logger("keys")


class RateLimiter:
    """Kayan pencere: dakikada en fazla `max_per_minute` istek."""

    def __init__(self, max_per_minute: int, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.max = max(1, max_per_minute)
        self._clock = clock
        self._sleep = sleep
        self._stamps: Deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self._lock:
                now = self._clock()
                while self._stamps and now - self._stamps[0] >= 60.0:
                    self._stamps.popleft()
                if len(self._stamps) < self.max:
                    self._stamps.append(now)
                    return
                wait = 60.0 - (now - self._stamps[0])
            self._sleep(min(max(wait, 0.05), 5.0))


class ApiKeyManager:
    def __init__(self, keys: List[str], max_backoff: float = 60.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._keys = list(keys)
        self._clock = clock
        self._max_backoff = max_backoff
        self._lock = threading.Lock()
        self._idx = 0
        self._available_at: Dict[Tuple[str, str], float] = {}
        self._consecutive: Dict[Tuple[str, str], int] = {}
        self._disabled: set = set()

    def usable_count(self) -> int:
        with self._lock:
            return len([k for k in self._keys if k not in self._disabled])

    def keys(self) -> List[str]:
        return list(self._keys)

    def acquire(self, model: str) -> Optional[str]:
        """Sıradaki uygun anahtarı verir; hepsi dinlenmedeyse/devre dışıysa None."""
        with self._lock:
            now = self._clock()
            n = len(self._keys)
            for i in range(n):
                key = self._keys[(self._idx + i) % n]
                if key in self._disabled:
                    continue
                if self._available_at.get((key, model), 0.0) <= now:
                    self._idx = (self._idx + i + 1) % n   # round-robin: bir sonrakinden devam
                    return key
            return None

    def earliest_available(self, model: str) -> float:
        """En erken açılacak anahtara kalan saniye (kullanılabilir anahtar yoksa inf)."""
        with self._lock:
            now = self._clock()
            waits = [max(0.0, self._available_at.get((k, model), 0.0) - now) for k in self._keys if k not in self._disabled]
            return min(waits) if waits else math.inf

    def report_success(self, key: str, model: str) -> None:
        with self._lock:
            self._consecutive[(key, model)] = 0

    def report_rate_limited(self, key: str, model: str, retry_after: Optional[float]) -> float:
        """429: retry-after kadar (yoksa üstel 1,2,4..60 sn + jitter) dinlendirir; süreyi döndürür."""
        with self._lock:
            n = self._consecutive.get((key, model), 0) + 1
            self._consecutive[(key, model)] = n
            if retry_after is not None and retry_after >= 0:
                rest = retry_after + 0.2
            else:
                rest = min(self._max_backoff, 2.0 ** (n - 1)) * random.uniform(0.8, 1.2)
            self._available_at[(key, model)] = self._clock() + rest
        log.warning("Anahtar %s '%s' için %.1f sn dinlendirildi (429).", mask_key(key), model, rest)
        return rest

    def report_auth_error(self, key: str) -> None:
        with self._lock:
            self._disabled.add(key)
        log.error("Anahtar %s geçersiz/yetkisiz (401/403); bu oturumda devre dışı bırakıldı.", mask_key(key))

    def report_failure(self, key: str, model: str, rest: float = 5.0) -> None:
        """5xx / zaman aşımı yeniden denemeleri tükendi: kısa süre dinlendir, sıradakine geç."""
        with self._lock:
            self._available_at[(key, model)] = self._clock() + rest
        log.warning("Anahtar %s '%s' için sunucu hatası verdi; %.0f sn dinlendirildi.", mask_key(key), model, rest)


if __name__ == "__main__":
    fake = [1000.0]
    mgr = ApiKeyManager(["gsk_aaaa1111", "gsk_bbbb2222"], clock=lambda: fake[0])
    m = "model-x"
    # Round-robin
    assert [mgr.acquire(m) for _ in range(4)] == ["gsk_aaaa1111", "gsk_bbbb2222", "gsk_aaaa1111", "gsk_bbbb2222"]
    # İlk anahtar 429 (retry-after=10): sıradaki anahtara geçilir
    mgr.report_rate_limited("gsk_aaaa1111", m, 10)
    assert {mgr.acquire(m) for _ in range(3)} == {"gsk_bbbb2222"}
    # Başka model etkilenmez
    assert mgr.acquire("model-y") is not None
    # İkincisi başlıksız 429: üstel bekleme
    rest = mgr.report_rate_limited("gsk_bbbb2222", m, None)
    assert 0.8 <= rest <= 1.2
    assert mgr.acquire(m) is None
    wait = mgr.earliest_available(m)
    assert 0 < wait <= 1.3, wait
    fake[0] += 1.5
    assert mgr.acquire(m) == "gsk_bbbb2222"
    # Üstel bekleme büyür ve 60 sn'yi aşmaz
    for _ in range(10):
        rest = mgr.report_rate_limited("gsk_bbbb2222", m, None)
    assert rest <= 60 * 1.2
    # Başarı sayaçı sıfırlar
    mgr.report_success("gsk_bbbb2222", m)
    assert mgr.report_rate_limited("gsk_bbbb2222", m, None) <= 1.2
    # 401: tamamen devre dışı
    mgr.report_auth_error("gsk_aaaa1111")
    mgr.report_auth_error("gsk_bbbb2222")
    assert mgr.usable_count() == 0 and mgr.earliest_available(m) == math.inf

    # İstemci tarafı hız sınırlayıcı: 3/dk -> 4. istek bekler
    t = [0.0]
    slept: List[float] = []
    rl = RateLimiter(3, clock=lambda: t[0], sleep=lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)))
    for _ in range(3):
        rl.acquire()
    rl.acquire()
    assert slept and t[0] >= 60.0
    print("key_manager testi geçti.")
