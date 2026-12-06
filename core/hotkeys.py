"""Global kısayol dinleyici (pynput). Kısayollar config.yaml'dan gelir.

Üretilen olaylar: HotkeyEvent(pause | mode | recalibrate | ptt_down | ptt_up | quit).
Bas-konuş (ptt) tuşu basılı tutulduğunda ptt_down, bırakılınca ptt_up üretilir.

Test: ai_tutor klasöründeyken `python -m core.hotkeys`
"""
from __future__ import annotations

from typing import Dict, FrozenSet, Optional, Set

from config import HotkeysCfg
from core.events import EventBus, HotkeyEvent
from utils.logger import get_logger

log = get_logger("hotkeys")

_MODIFIERS = {"ctrl", "shift", "alt", "cmd"}


def parse_combo(text: str) -> FrozenSet[str]:
    """'ctrl+shift+q' -> frozenset({'ctrl','shift','q'})"""
    parts = [p.strip().lower() for p in text.split("+") if p.strip()]
    aliases = {"control": "ctrl", "win": "cmd", "windows": "cmd", "esc": "esc"}
    return frozenset(aliases.get(p, p) for p in parts)


def normalize_key(key: object) -> Optional[str]:
    """pynput tuş nesnesini ('f8', 'ctrl', 'q' gibi) küçük harfli ada çevirir."""
    name = getattr(key, "name", None)
    if name:
        for mod in ("ctrl", "shift", "alt", "cmd"):
            if name == mod or name.startswith(mod + "_"):
                return mod
        if name == "alt_gr":
            return "alt"
        return name.lower()
    char = getattr(key, "char", None)
    if char:
        # Ctrl basılıyken harfler kontrol karakteri olarak gelir ('\x11' = ctrl+q)
        if len(char) == 1 and 1 <= ord(char) <= 26:
            return chr(ord(char) + 96)
        return char.lower()
    return None


class GlobalHotkeys:
    def __init__(self, cfg: HotkeysCfg, bus: EventBus) -> None:
        self.bus = bus
        self.combos: Dict[str, FrozenSet[str]] = {
            "pause": parse_combo(cfg.pause),
            "mode": parse_combo(cfg.mode),
            "recalibrate": parse_combo(cfg.recalibrate),
            "ptt": parse_combo(cfg.ptt),
            "quit": parse_combo(cfg.quit),
        }
        self._pressed: Set[str] = set()
        self._latched: Set[str] = set()
        self._listener = None

    # Sınanabilir çekirdek mantık
    def handle_press(self, name: Optional[str]) -> None:
        if name is None:
            return
        self._pressed.add(name)
        for action, combo in self.combos.items():
            if name in combo and combo <= self._pressed and action not in self._latched:
                self._latched.add(action)
                self.bus.publish(HotkeyEvent("ptt_down" if action == "ptt" else action))

    def handle_release(self, name: Optional[str]) -> None:
        if name is None:
            return
        self._pressed.discard(name)
        for action, combo in self.combos.items():
            if name in combo and action in self._latched:
                self._latched.discard(action)
                if action == "ptt":
                    self.bus.publish(HotkeyEvent("ptt_up"))

    def start(self) -> None:
        try:
            from pynput import keyboard

            self._listener = keyboard.Listener(
                on_press=lambda k: self.handle_press(normalize_key(k)),
                on_release=lambda k: self.handle_release(normalize_key(k)),
            )
            self._listener.daemon = True
            self._listener.start()
            log.info("Global kısayollar etkin.")
        except Exception as exc:  # izin yok, ekran yok vb.
            log.warning("Global kısayollar başlatılamadı (%s). Kısayollar çalışmayacak.", exc)

    def stop(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass


if __name__ == "__main__":
    from config import load_config

    class FakeKey:
        def __init__(self, name=None, char=None):
            self.name, self.char = name, char

    assert parse_combo("Ctrl+Shift+Q") == frozenset({"ctrl", "shift", "q"})
    assert normalize_key(FakeKey(name="ctrl_l")) == "ctrl"
    assert normalize_key(FakeKey(name="f8")) == "f8"
    assert normalize_key(FakeKey(char="\x11")) == "q"
    assert normalize_key(FakeKey(char="Q")) == "q"

    bus = EventBus()
    q = bus.subscribe("t")
    hk = GlobalHotkeys(load_config().hotkeys, bus)
    hk.handle_press("f8")
    hk.handle_press("f8")  # tuş tekrarı çift olay üretmemeli
    hk.handle_release("f8")
    hk.handle_press("f7")
    hk.handle_release("f7")
    for k in ("ctrl", "shift", "q"):
        hk.handle_press(k)
    names = []
    while not q.empty():
        names.append(q.get_nowait().name)
    assert names == ["pause", "ptt_down", "ptt_up", "quit"], names
    print("hotkeys testi geçti.")
