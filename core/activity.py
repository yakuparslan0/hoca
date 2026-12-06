"""Klavye/fare etkinliği izleyici (pynput): son girdi zamanını SharedState.last_input_ts'e yazar.

"Boş boş bakma" uyarısı için kullanılır: yüz ekranda + belli bir süredir klavye/fare kullanılmıyor.
Basılan tuşlar veya imleç konumu hiçbir yere kaydedilmez; yalnızca "en son ne zaman girdi oldu" bilgisi tutulur.

Test: ai_tutor klasöründeyken `python -m core.activity`
"""
from __future__ import annotations

import time
from typing import List

from core.shared_state import SharedState
from utils.logger import get_logger

log = get_logger("activity")


class InputActivityMonitor:
    MIN_UPDATE_INTERVAL = 0.25   # fare hareketi çok sık olay üretir; kilidi her olayda almayalım

    def __init__(self, shared: SharedState) -> None:
        self.shared = shared
        self._last_write = 0.0
        self._listeners: List[object] = []

    def touch(self, *_args) -> None:
        now = time.monotonic()
        if now - self._last_write >= self.MIN_UPDATE_INTERVAL:
            self._last_write = now
            self.shared.update(last_input_ts=now)

    def start(self) -> None:
        self.shared.update(last_input_ts=time.monotonic())   # açılışta sayaç sıfırdan başlasın
        try:
            from pynput import keyboard, mouse

            kb = keyboard.Listener(on_press=self.touch)
            ms = mouse.Listener(on_move=self.touch, on_click=self.touch, on_scroll=self.touch)
            for listener in (kb, ms):
                listener.daemon = True
                listener.start()
                self._listeners.append(listener)
        except Exception as exc:
            log.warning("Klavye/fare etkinliği izlenemiyor (%s); 'boş bakma' uyarısı çalışmayacak.", exc)

    def stop(self) -> None:
        for listener in self._listeners:
            try:
                listener.stop()
            except Exception:
                pass
        self._listeners.clear()


if __name__ == "__main__":
    s = SharedState()
    mon = InputActivityMonitor(s)
    mon.touch()
    first = s.get("last_input_ts")
    mon.touch()                       # aralık dolmadan ikinci yazım yapılmaz
    assert s.get("last_input_ts") == first
    time.sleep(0.3)
    mon.touch()
    assert s.get("last_input_ts") > first
    print("activity testi geçti.")
