"""Tüm worker thread'lerinin tabanı: yakalanmamış istisnada loglar ve en fazla 3 kez yeniden başlatır.

Alt sınıflar setup() / work() / cleanup() yazar. work(), stop_event kurulana kadar çalışmalıdır.
cleanup() her durumda (finally) çağrılır: kamera, ses akışı gibi kaynaklar burada serbest bırakılır.

Test: ai_tutor klasöründeyken `python -m core.worker`
"""
from __future__ import annotations

import threading
from typing import Optional

from core.events import ErrorEvent, EventBus
from utils.logger import get_logger


class Worker(threading.Thread):
    max_restarts = 3

    def __init__(self, name: str, stop_event: threading.Event, bus: Optional[EventBus] = None) -> None:
        super().__init__(name=name, daemon=True)
        self.stop_event = stop_event
        self.bus = bus
        self.log = get_logger(name)

    # --- alt sınıfların dolduracağı kancalar ---
    def setup(self) -> None:
        """Kaynakları hazırlar (her başlatmada çağrılır)."""

    def work(self) -> None:
        raise NotImplementedError

    def cleanup(self) -> None:
        """Kaynakları serbest bırakır (her durumda çağrılır)."""

    # --- çalıştırma döngüsü ---
    def run(self) -> None:
        failures = 0
        while not self.stop_event.is_set():
            try:
                self.setup()
                self.work()
                return  # work() kendiliğinden döndüyse (özellik kapalı vb.) yeniden başlatma
            except Exception:
                failures += 1
                self.log.exception("Worker hata verdi (%d/%d)", failures, self.max_restarts)
                if failures > self.max_restarts:
                    self.log.error("%s en fazla yeniden başlatma sayısını aştı, durduruldu.", self.name)
                    if self.bus is not None:
                        self.bus.publish(ErrorEvent(self.name, f"{self.name} çöktü ve durduruldu.", fatal=True))
                    return
                self.stop_event.wait(1.0 * failures)
            finally:
                try:
                    self.cleanup()
                except Exception:
                    self.log.exception("cleanup sırasında hata")


if __name__ == "__main__":
    import logging

    logging.basicConfig(level=logging.CRITICAL)

    class Flaky(Worker):
        def __init__(self, stop: threading.Event) -> None:
            super().__init__("Flaky", stop)
            self.attempts = 0
            self.cleanups = 0
            self.max_restarts = 3

        def work(self) -> None:
            self.attempts += 1
            if self.attempts < 3:
                raise RuntimeError("deneme hatası")

        def cleanup(self) -> None:
            self.cleanups += 1

    stop = threading.Event()
    w = Flaky(stop)
    w.start()
    w.join(timeout=10)
    assert w.attempts == 3 and w.cleanups == 3, (w.attempts, w.cleanups)

    class AlwaysFails(Worker):
        def work(self) -> None:
            raise RuntimeError("hep hata")

    bus = EventBus()
    q = bus.subscribe("t", ErrorEvent)
    w2 = AlwaysFails("AlwaysFails", stop, bus)
    w2.start()
    w2.join(timeout=15)
    assert not w2.is_alive() and q.get_nowait().fatal
    print("worker testi geçti.")
