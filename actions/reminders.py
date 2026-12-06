"""Sesli hatırlatıcılar / zamanlayıcılar ("25 dakika sonra mola vermemi hatırlat").

Süresi dolan hatırlatma `due` kuyruğuna düşer; BrainWorker boşta olduğunda (konuşmayı bölmeden) seslendirir.

Test: ai_tutor klasöründeyken `python -m actions.reminders`
"""
from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from typing import List


@dataclass
class Reminder:
    due_at: float          # time.monotonic()
    message: str
    timer: threading.Timer


class Reminders:
    MAX_MINUTES = 24 * 60

    def __init__(self) -> None:
        self.due: "queue.Queue[str]" = queue.Queue()
        self._items: List[Reminder] = []
        self._lock = threading.Lock()

    def add(self, minutes: float, message: str) -> float:
        minutes = max(0.05, min(float(minutes), self.MAX_MINUTES))
        seconds = minutes * 60.0
        rem: Reminder

        def fire() -> None:
            with self._lock:
                if rem in self._items:
                    self._items.remove(rem)
            self.due.put(message)

        timer = threading.Timer(seconds, fire)
        timer.daemon = True
        rem = Reminder(time.monotonic() + seconds, message, timer)
        with self._lock:
            self._items.append(rem)
        timer.start()
        return minutes

    def pending(self) -> List[Reminder]:
        with self._lock:
            return sorted(self._items, key=lambda r: r.due_at)

    def cancel_all(self) -> int:
        with self._lock:
            items, self._items = self._items, []
        for r in items:
            r.timer.cancel()
        return len(items)


if __name__ == "__main__":
    r = Reminders()
    r.add(0.05, "test")                       # 3 sn
    r.add(10, "uzun")
    assert len(r.pending()) == 2 and r.pending()[0].message == "test"
    assert r.due.get(timeout=5) == "test"
    assert r.cancel_all() == 1 and not r.pending()
    print("reminders testi geçti.")
