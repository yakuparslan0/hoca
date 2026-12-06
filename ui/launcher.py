"""Başlangıç Kontrol Paneli (sade, mat koyu tema, Tkinter): asistan başlamadan önce ayarlar burada seçilir.

İki sütunlu yerleşim:
  Sol  - Kullanıcı adı, kişilik modu, ses karakteri + konuşma hızı, kamera analizi / proaktif uyarı anahtarları
  Sağ  - Avatar Stüdyosu: canlı önizleme; gövde, gözlük, başlık ve renk teması seçimi

Tasarım: mat antrasit katmanlar (#0F1115 / #161920 / #222631), kırık beyaz metin, soğuk gri ikincil metin ve tek bir
vurgu rengi (#3B82F6; yalnızca "Asistanı Başlat" düğmesinde). "Asistanı Başlat" pencereyi kapatır ve seçimleri
`config.save_settings` ile config.yaml'a yazılacak sözlük olarak döndürür (pencere başka yolla kapatılırsa None döner
ve uygulama hiç başlamaz). Önizleme, asıl avatarla aynı `AvatarRenderer`'ı ve aynı piksel-başına-alfa kenarını kullanır.

Kapanışta Tk'ya bağlı tüm nesneler ana thread'de yok edilir (bkz. Launcher._close): PyGame/Worker thread'leri
başladıktan sonra başka thread'de GC ile silinirse 'Tcl_AsyncDelete' çökmesi olur.

Test: ai_tutor klasöründeyken `python -m ui.launcher --selftest` (pencereyi göstermeden dener);
paneli gerçekten açmak için `python -m ui.launcher`.
"""
from __future__ import annotations

import gc
import math
import os
import sys
import threading
import time
import tkinter as tk
from tkinter import font as tkfont
from typing import Callable, Dict, Optional, Sequence, Tuple

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

from brain.prompts import PERSONA_LABELS
from config import (AVATAR_BODIES, AVATAR_GLASSES, AVATAR_HEADWEAR, AVATAR_THEMES, PERSONAS, TTS_VOICES, Config)
from core.shared_state import AvatarState, Mode, SharedState
from output.avatar import (BODY_LABELS, GLASSES_LABELS, HEADWEAR_LABELS, THEME_LABELS, AvatarRenderer, AvatarStyle)

# --- renk paleti: mat antrasit, tek vurgu rengi
BG, CARD, LINE = "#0F1115", "#161920", "#222631"
FIELD, FIELD_HOVER, SELECTED, SELECTED_LINE = "#1C2029", "#222732", "#2A303C", "#4B5563"
TXT, MUTED = "#F3F4F6", "#9CA3AF"
SILVER, ACCENT, ACCENT_HOVER = "#E5E7EB", "#3B82F6", "#2563EB"
PREVIEW_BG = (22, 25, 32)          # = CARD

PERSONA_HINTS = {
    "SAMIMI": "Sıcak, arkadaş gibi, sade anlatım. Önce ipucu verir.",
    "ESPRILI": "Anlatımın arasına zekice espriler ve yaratıcı benzetmeler katar.",
    "TEKNIK": "Net, mühendislik ve akademik terimlere hakim, doğrudan bilgi odaklı.",
    "OGRETICI": "Cevabı hemen vermez; önce ipucu ve yönlendirici soru ile düşündürür.",
    "SINAV": "Sıfır ipucu: doğrudan doğru cevap, kısa gerekçe ve sık yapılan hata.",
}
VOICE_LABELS = {"tr-TR-EmelNeural": "Kadın (Emel)", "tr-TR-AhmetNeural": "Erkek (Ahmet)"}
PREVIEW_STATES = (("Boşta", AvatarState.IDLE), ("Dinliyor", AvatarState.LISTENING),
                  ("Düşünüyor", AvatarState.THINKING), ("Konuşuyor", AvatarState.SPEAKING))
MAX_NAME_LEN = 24


def speed_text(v: int) -> str:
    return "Normal" if v == 0 else f"{v:+d}%"


def _hex(c: Tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % c


class ChipGroup:
    """Tek seçimli, düz düğme görünümlü seçenek grubu."""

    def __init__(self, parent: tk.Widget, options: Sequence[Tuple[str, str]], value: str,
                 on_change: Optional[Callable[[str], None]], cols: int, font, pad: Tuple[int, int]) -> None:
        self.frame = tk.Frame(parent, bg=parent["bg"])
        self.value = value
        self._on_change = on_change
        self._chips: Dict[str, tk.Label] = {}
        for i, (key, label) in enumerate(options):
            lb = tk.Label(self.frame, text=label, font=font, bg=FIELD, fg=MUTED, padx=pad[0], pady=pad[1], cursor="hand2",
                          highlightthickness=1, highlightbackground=LINE)
            lb.grid(row=i // cols, column=i % cols, sticky="ew", padx=2, pady=2)
            lb.bind("<Button-1>", lambda _e, k=key: self.set(k))
            lb.bind("<Enter>", lambda _e, k=key: self._paint(hover=k))
            lb.bind("<Leave>", lambda _e: self._paint())
            self._chips[key] = lb
        for c in range(cols):
            self.frame.columnconfigure(c, weight=1, uniform="chip")
        self._paint()

    def _paint(self, hover: Optional[str] = None) -> None:
        for key, lb in self._chips.items():
            if key == self.value:
                lb.configure(bg=SELECTED, fg=TXT, highlightbackground=SELECTED_LINE)
            else:
                lb.configure(bg=FIELD_HOVER if key == hover else FIELD, fg=TXT if key == hover else MUTED,
                             highlightbackground=LINE)

    def set(self, key: str) -> None:
        if key not in self._chips:
            return
        self.value = key
        self._paint()
        if self._on_change:
            self._on_change(key)


class Toggle(tk.Canvas):
    """Açık/Kapalı anahtarı (açıkken gümüş)."""

    def __init__(self, parent: tk.Widget, value: bool, sc: float, on_change: Optional[Callable[[bool], None]] = None) -> None:
        self.w, self.h = int(44 * sc), int(24 * sc)
        super().__init__(parent, width=self.w, height=self.h, bg=parent["bg"], highlightthickness=0, cursor="hand2")
        self.value = value
        self._on_change = on_change
        self.bind("<Button-1>", lambda _e: self.set(not self.value))
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        w, h, r = self.w, self.h, self.h // 2
        col = SILVER if self.value else "#2B303B"
        self.create_oval(0, 0, h, h, fill=col, outline=col)
        self.create_oval(w - h, 0, w, h, fill=col, outline=col)
        self.create_rectangle(r, 0, w - r, h, fill=col, outline=col)
        pad = max(3, h // 7)
        kx = w - h + pad if self.value else pad
        self.create_oval(kx, pad, kx + h - 2 * pad, h - pad, fill=BG if self.value else "#6B7280", outline="")

    def set(self, value: bool) -> None:
        self.value = bool(value)
        self._draw()
        if self._on_change:
            self._on_change(self.value)


class Slider(tk.Canvas):
    """Tamsayı aralıklı yatay kaydırıcı (iz + gümüş dolgu + kol)."""

    def __init__(self, parent: tk.Widget, lo: int, hi: int, value: int, sc: float,
                 on_change: Optional[Callable[[int], None]] = None) -> None:
        self.h = int(26 * sc)
        super().__init__(parent, height=self.h, bg=parent["bg"], highlightthickness=0, cursor="hand2")
        self.lo, self.hi, self.value, self._on_change = lo, hi, int(value), on_change
        self._pad = int(10 * sc)
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Button-1>", self._drag)
        self.bind("<B1-Motion>", self._drag)

    def get(self) -> int:
        return self.value

    def set(self, value: int) -> None:
        self.value = max(self.lo, min(self.hi, int(round(value))))
        self._draw()
        if self._on_change:
            self._on_change(self.value)

    def _x(self, v: int) -> float:
        w = max(1, self.winfo_width() - 2 * self._pad)
        return self._pad + w * (v - self.lo) / (self.hi - self.lo)

    def _drag(self, e) -> None:
        w = max(1, self.winfo_width() - 2 * self._pad)
        self.set(self.lo + (e.x - self._pad) / w * (self.hi - self.lo))

    def _draw(self) -> None:
        self.delete("all")
        cy, th = self.h / 2, max(3, self.h // 8)
        x0, x1, xv, zero = self._x(self.lo), self._x(self.hi), self._x(self.value), self._x(0)
        self.create_line(x0, cy, x1, cy, width=th, fill="#2B303B", capstyle="round")
        self.create_line(zero, cy, xv, cy, width=th, fill=SILVER, capstyle="round")
        self.create_line(zero, cy - th * 1.8, zero, cy + th * 1.8, width=1, fill=MUTED)         # 0 işareti
        r = self.h * 0.30
        self.create_oval(xv - r, cy - r, xv + r, cy + r, fill=TXT, outline=BG, width=2)


class Launcher:
    def __init__(self, cfg: Config, hidden: bool = False) -> None:
        self.cfg = cfg
        self.result: Optional[dict] = None
        self._closed = False
        self._after_id: Optional[str] = None
        self.root = tk.Tk()
        self.root.title("Hoca — Başlangıç Paneli")
        self.root.configure(bg=BG)
        try:
            self.sc = max(1.0, min(2.5, float(self.root.winfo_fpixels("1i")) / 96.0))
        except Exception:
            self.sc = 1.0
        sc = self.sc
        self.f_title = tkfont.Font(family="Segoe UI Semibold", size=17)
        self.f_head = tkfont.Font(family="Segoe UI Semibold", size=10)
        self.f_body = tkfont.Font(family="Segoe UI", size=10)
        self.f_small = tkfont.Font(family="Segoe UI", size=9)
        self.f_btn = tkfont.Font(family="Segoe UI Semibold", size=12)
        w, h = int(1060 * sc), int(740 * sc)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        w, h = min(w, sw - 40), min(h, sh - 90)
        self.root.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}")
        self.root.minsize(int(900 * sc), int(640 * sc))
        self.root.protocol("WM_DELETE_WINDOW", self._cancel)
        self.root.bind("<Escape>", lambda _e: self._cancel())

        # --- durum değişkenleri (config'ten başlar)
        self.persona = cfg.app.persona
        self.voice = cfg.tts.voice
        self.rate = cfg.tts.rate_pct
        self.camera_on = cfg.camera.enabled
        self.proactive_on = cfg.proactive.enabled
        self.style = AvatarStyle.from_cfg(cfg.avatar)
        self.preview_state = AvatarState.IDLE
        self._renderer: Optional[AvatarRenderer] = None
        self._pg = None
        self._img = None
        self._last = time.monotonic()
        self._snap = SharedState(Mode.STREET).snapshot()
        self._ticks = 0

        self._build(sc)
        self._init_preview()
        if hidden:
            self.root.withdraw()
        self._tick()

    # ------------------------------------------------------------------ arayüz kurulumu
    def _card(self, parent: tk.Widget, title: str, subtitle: str = "") -> tk.Frame:
        sc = self.sc
        outer = tk.Frame(parent, bg=CARD, highlightthickness=1, highlightbackground=LINE)
        outer.pack(fill="x", pady=int(5 * sc))
        tk.Label(outer, text=title, font=self.f_head, bg=CARD, fg=TXT, anchor="w").pack(
            fill="x", padx=int(16 * sc), pady=(int(11 * sc), 0))
        if subtitle:
            tk.Label(outer, text=subtitle, font=self.f_small, bg=CARD, fg=MUTED, anchor="w").pack(fill="x", padx=int(16 * sc))
        body = tk.Frame(outer, bg=CARD)
        body.pack(fill="x", padx=int(13 * sc), pady=(int(6 * sc), int(11 * sc)))
        return body

    def _build(self, sc: float) -> None:
        px = lambda n: int(n * sc)       # noqa: E731
        head = tk.Frame(self.root, bg=BG)
        head.pack(fill="x", padx=px(32), pady=(px(22), px(4)))
        tk.Label(head, text="Hoca", font=self.f_title, bg=BG, fg=TXT).pack(side="left")
        tk.Label(head, text="   Başlangıç ayarları", font=self.f_body, bg=BG, fg=MUTED).pack(side="left", pady=(px(6), 0))

        footer = tk.Frame(self.root, bg=BG)
        footer.pack(side="bottom", fill="x", padx=px(32), pady=(px(8), px(20)))
        self.start_btn = tk.Label(footer, text="Asistanı Başlat", font=self.f_btn, bg=ACCENT, fg="#FFFFFF", cursor="hand2",
                                  pady=px(11))
        self.start_btn.pack(fill="x")
        self.start_btn.bind("<Button-1>", lambda _e: self._start())
        self.start_btn.bind("<Enter>", lambda _e: self.start_btn.configure(bg=ACCENT_HOVER))
        self.start_btn.bind("<Leave>", lambda _e: self.start_btn.configure(bg=ACCENT))
        tk.Label(footer, text="Seçimler config.yaml dosyasına kaydedilir.", font=self.f_small, bg=BG, fg=MUTED).pack(
            pady=(px(5), 0))

        cols = tk.Frame(self.root, bg=BG)
        cols.pack(fill="both", expand=True, padx=px(28), pady=px(2))
        cols.columnconfigure(0, weight=11, uniform="col")
        cols.columnconfigure(1, weight=9, uniform="col")
        cols.rowconfigure(0, weight=1)
        left = tk.Frame(cols, bg=BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(px(4), px(8)))
        right = tk.Frame(cols, bg=BG)
        right.grid(row=0, column=1, sticky="nsew", padx=(px(8), px(4)))
        self._build_general(left, sc)
        self._build_avatar(right, sc)

    def _build_general(self, parent: tk.Frame, sc: float) -> None:
        px = lambda n: int(n * sc)       # noqa: E731
        body = self._card(parent, "Kullanıcı Adı", "Asistan sana bu adla hitap eder. Boş bırakırsan ilk açılışta sorar.")
        self.name_entry = tk.Entry(body, font=self.f_body, bg=FIELD, fg=TXT, insertbackground=TXT, relief="flat", bd=0,
                                   highlightthickness=1, highlightbackground=LINE, highlightcolor=SELECTED_LINE)
        self.name_entry.insert(0, self.cfg.app.user_name)
        self.name_entry.pack(fill="x", ipady=px(6), padx=px(2))

        body = self._card(parent, "Kişilik")
        self.persona_chips = ChipGroup(body, [(k, PERSONA_LABELS[k]) for k in PERSONAS], self.persona,
                                       self._on_persona, 3, self.f_small, (px(6), px(6)))
        self.persona_chips.frame.pack(fill="x")
        self.persona_hint = tk.Label(body, text=PERSONA_HINTS[self.persona], font=self.f_small, bg=CARD, fg=MUTED,
                                     anchor="w")
        self.persona_hint.pack(fill="x", padx=px(3), pady=(px(5), 0))

        body = self._card(parent, "Ses")
        voices = [(v, VOICE_LABELS[v]) for v in TTS_VOICES]
        if self.voice not in VOICE_LABELS:                       # config'te özel bir ses varsa onu da göster
            voices.append((self.voice, self.voice))
        self.voice_chips = ChipGroup(body, voices, self.voice, self._on_voice, len(voices), self.f_small, (px(6), px(6)))
        self.voice_chips.frame.pack(fill="x")
        row = tk.Frame(body, bg=CARD)
        row.pack(fill="x", pady=(px(8), 0), padx=px(3))
        tk.Label(row, text="Konuşma hızı", font=self.f_small, bg=CARD, fg=MUTED).pack(side="left")
        self.rate_label = tk.Label(row, text=speed_text(self.rate), font=self.f_head, bg=CARD, fg=TXT, width=8, anchor="e")
        self.rate_label.pack(side="right")
        self.rate_scale = Slider(body, -20, 30, self.rate, sc, self._on_rate)
        self.rate_scale.pack(fill="x", padx=px(3))

        body = self._card(parent, "Özellikler")
        self.camera_toggle = self._toggle_row(body, "Kamera Duygu/Dikkat Analizi",
                                              "Yüz ifadesi yalnızca bu bilgisayarda analiz edilir.",
                                              self.camera_on, lambda v: setattr(self, "camera_on", v), sc)
        self.proactive_toggle = self._toggle_row(body, "Proaktif Uyarılar",
                                                 "Takılma, dikkat dağınıklığı ve yorgunlukta asistan kendiliğinden konuşur.",
                                                 self.proactive_on, lambda v: setattr(self, "proactive_on", v), sc)

    def _toggle_row(self, parent: tk.Frame, title: str, desc: str, value: bool, cb, sc: float) -> Toggle:
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=int(3 * sc), padx=int(3 * sc))
        text = tk.Frame(row, bg=CARD)
        text.pack(side="left", fill="x", expand=True)
        tk.Label(text, text=title, font=self.f_body, bg=CARD, fg=TXT, anchor="w").pack(fill="x")
        tk.Label(text, text=desc, font=self.f_small, bg=CARD, fg=MUTED, anchor="w", justify="left",
                 wraplength=int(430 * sc)).pack(fill="x")
        tg = Toggle(row, value, sc, cb)
        tg.pack(side="right", padx=(int(10 * sc), 0))
        return tg

    def _option_row(self, parent: tk.Frame, label: str, options, value: str, key: str, cols: int, sc: float) -> ChipGroup:
        tk.Label(parent, text=label, font=self.f_small, bg=CARD, fg=MUTED, anchor="w").pack(
            fill="x", padx=int(3 * sc), pady=(int(6 * sc), 0))
        group = ChipGroup(parent, options, value, lambda v, k=key: self._set_style(**{k: v}), cols, self.f_small,
                          (int((2 if cols >= 5 else 4) * sc), int(5 * sc)))
        group.frame.pack(fill="x")
        return group

    def _build_avatar(self, parent: tk.Frame, sc: float) -> None:
        px = lambda n: int(n * sc)       # noqa: E731
        body = self._card(parent, "Avatar Stüdyosu", "Varsayılan: minimal AI Küresi. Gözler fare imlecini izler.")
        self.preview_size = px(176)
        self.preview_label = tk.Label(body, bg=_hex(PREVIEW_BG), width=self.preview_size, height=self.preview_size,
                                      bd=0, highlightthickness=0, text="", compound="center", fg=MUTED)
        self.preview_label.configure(width=self.preview_size, height=self.preview_size)
        self.preview_label.pack(pady=(px(2), px(4)))
        self.state_chips = ChipGroup(body, [(a.value, n) for n, a in PREVIEW_STATES], self.preview_state.value,
                                     self._on_preview_state, 4, self.f_small, (px(3), px(4)))
        self.state_chips.frame.pack(fill="x", pady=(0, px(2)))
        self.body_chips = self._option_row(body, "Gövde", [(k, BODY_LABELS[k]) for k in AVATAR_BODIES], self.style.body,
                                           "body", 4, sc)
        self.glasses_chips = self._option_row(body, "Gözlük", [(k, GLASSES_LABELS[k]) for k in AVATAR_GLASSES],
                                              self.style.glasses, "glasses", 4, sc)
        self.headwear_chips = self._option_row(body, "Başlık", [(k, HEADWEAR_LABELS[k]) for k in AVATAR_HEADWEAR],
                                               self.style.headwear, "headwear", 5, sc)
        self.theme_chips = self._option_row(body, "Renk teması", [(k, THEME_LABELS[k]) for k in AVATAR_THEMES],
                                            self.style.theme, "theme", 4, sc)

    # ------------------------------------------------------------------ olaylar
    def _on_persona(self, key: str) -> None:
        self.persona = key
        self.persona_hint.configure(text=PERSONA_HINTS[key])

    def _on_voice(self, key: str) -> None:
        self.voice = key

    def _on_rate(self, value: int) -> None:
        self.rate = int(value)
        self.rate_label.configure(text=speed_text(self.rate))

    def _on_preview_state(self, key: str) -> None:
        self.preview_state = AvatarState(key)

    def _set_style(self, **changes) -> None:
        d = dict(body=self.style.body, glasses=self.style.glasses, headwear=self.style.headwear, theme=self.style.theme)
        d.update(changes)
        self.style = AvatarStyle(**d).valid()
        if self._renderer is not None:
            self._renderer.set_style(self.style)

    def user_name(self) -> str:
        return " ".join(self.name_entry.get().split())[:MAX_NAME_LEN]

    def settings(self) -> dict:
        """Seçimleri config.yaml bölümleri biçiminde döndürür (config.save_settings'in beklediği)."""
        return {
            "app": {"persona": self.persona, "user_name": self.user_name()},
            "tts": {"voice": self.voice, "rate_pct": int(self.rate_scale.get())},
            "camera": {"enabled": bool(self.camera_on)},
            "proactive": {"enabled": bool(self.proactive_on)},
            "avatar": {"body": self.style.body, "glasses": self.style.glasses,
                       "headwear": self.style.headwear, "theme": self.style.theme},
        }

    def _start(self) -> None:
        self.result = self.settings()
        self._close()

    def _cancel(self) -> None:
        self.result = None
        self._close()

    def _close(self) -> None:
        """Pencereyi ANA THREAD'de, Tk'ya bağlı hiçbir nesne sonradan başka thread'de çöp toplanmayacak şekilde kapatır.

        Tkinter nesneleri (PhotoImage, Font, widget'lar, Tcl yorumlayıcısı) başka bir thread'de GC ile silinirse
        'Tcl_AsyncDelete: async handler deleted by the wrong thread' ile çökülür; PyGame/Worker thread'leri
        başladıktan sonra bu gerçekten olur. Bu yüzden: zamanlayıcıyı iptal et, görselleri bırak, widget'ları yık,
        referansları sil ve gc.collect() ile hepsini burada (ana thread) yok et."""
        if self._closed:
            return
        self._closed = True
        root = self.root
        try:
            if self._after_id is not None:
                root.after_cancel(self._after_id)
        except Exception:
            pass
        try:
            self.preview_label.configure(image="")              # PhotoImage kullanımda değilken, Tcl canlıyken silinsin
        except Exception:
            pass
        self._img = self._renderer = self._pg = self._snap = None
        gc.collect()
        try:
            for child in list(root.winfo_children()):
                child.destroy()
            root.update_idletasks()
            root.destroy()
        except Exception:
            pass
        keep = {"result", "cfg", "_closed"}
        for name in list(vars(self)):                           # widget, Font, ChipGroup, Toggle, Slider... referansları
            if name not in keep:
                setattr(self, name, None)
        del root
        gc.collect()
        gc.collect()                                            # döngüsel referanslar için ikinci tur

    # ------------------------------------------------------------------ canlı önizleme
    def _init_preview(self) -> None:
        try:
            import pygame

            pygame.font.init()
            self._pg = pygame
            self._renderer = AvatarRenderer(pygame, self.preview_size, self.style, self.cfg.avatar.ssaa)
        except Exception as exc:                                  # pygame yoksa panel yine de çalışır
            self._pg = None
            self.preview_label.configure(text=f"Önizleme kullanılamıyor\n({exc})", width=0, height=0)

    def _tick(self) -> None:
        try:
            if self._closed or not self.root.winfo_exists():
                return
        except (tk.TclError, AttributeError):
            return
        now = time.monotonic()
        dt, self._last = min(now - self._last, 0.1), now
        if self._renderer is not None and self._pg is not None:
            self._draw_preview(now, dt)
        self._ticks += 1
        self._after_id = self.root.after(33, self._tick)

    def _draw_preview(self, now: float, dt: float) -> None:
        import numpy as np

        snap = self._snap
        snap.avatar_state = self.preview_state
        snap.voice_level = abs(math.sin(now * 9.0)) * 0.7 if self.preview_state == AvatarState.SPEAKING else 0.0
        snap.mic_level = abs(math.sin(now * 5.0)) * 0.6 if self.preview_state == AvatarState.LISTENING else 0.0
        try:
            px_, py_ = self.root.winfo_pointerxy()
            cx = self.preview_label.winfo_rootx() + self.preview_size / 2
            cy = self.preview_label.winfo_rooty() + self.preview_size * 0.47
            look = (px_ - cx, py_ - cy)
        except tk.TclError:
            look = None
        self._renderer.render(snap, now, dt, look)
        n = self.preview_size             # asıl pencerede olduğu gibi piksel başına alfa; kart rengine harmanlanır
        px = np.frombuffer(self._renderer.premultiplied_bgra(), dtype=np.uint8).reshape(n, n, 4).astype(np.float32)
        a = px[..., 3:4] / 255.0
        rgb = px[..., 2::-1] + np.array(PREVIEW_BG, dtype=np.float32) * (1.0 - a)
        data = np.clip(rgb, 0, 255).astype(np.uint8).tobytes()
        self._img = tk.PhotoImage(data=b"P6 %d %d 255\n" % (n, n) + data, format="PPM")
        self.preview_label.configure(image=self._img)


def run_launcher(cfg: Config) -> Optional[dict]:
    """Paneli açar ve kapanana kadar bekler. 'Asistanı Başlat' -> ayar sözlüğü, aksi halde None."""
    app = Launcher(cfg)
    app.root.mainloop()
    result = app.result
    app._close()                  # pencere başka yolla kapandıysa da Tk nesneleri burada (ana thread) temizlenir
    del app
    gc.collect()
    return result


def thread_safety_selftest(cfg: Config, rounds: int = 4) -> None:
    """Paneli açıp kapatır; ardından başka thread'lerde GC/PyGame çalışırken Tcl_AsyncDelete hatası olmamalı.

    Kapanıştan sonra bir arka plan thread'i sürekli gc.collect() çağırırken Tk nesneleri hâlâ yaşıyorsa
    'main thread is not in main loop' / Tcl_AsyncDelete çıkar."""
    errors: list = []
    stop = threading.Event()

    def worker() -> None:                                    # Worker/PyGame thread'lerini taklit eder
        try:
            import pygame

            pygame.font.init()
            junk = []
            while not stop.is_set():
                junk.append([object() for _ in range(2000)])
                if len(junk) > 20:
                    junk.clear()
                gc.collect()
                time.sleep(0.002)
        except Exception as exc:                               # pragma: no cover
            errors.append(exc)

    for _ in range(rounds):
        app = Launcher(cfg, hidden=True)
        for _i in range(4):
            app._draw_preview(time.monotonic(), 0.033)           # PhotoImage + pygame yüzeyleri oluşsun
        app.root.update()
        t = threading.Thread(target=worker, daemon=True)
        t.start()
        app._start()                                             # "Asistanı Başlat" ile aynı yol
        assert app.result is not None
        del app                                                  # bilerek gc.collect() YOK: temizliği _close yapmış olmalı
        time.sleep(0.15)                                         # arka plan thread'i GC çalıştırırken Tk ölü olmalı
        stop.set()
        t.join(timeout=2)
        stop.clear()
    assert not errors, errors


if __name__ == "__main__":
    from config import load_config

    conf = load_config()
    if "--selftest" in sys.argv:
        app = Launcher(conf, hidden=True)
        base = app.settings()
        assert base["app"]["persona"] == conf.app.persona and base["tts"]["voice"] == conf.tts.voice
        assert base["app"]["user_name"] == conf.app.user_name.strip()
        app.name_entry.delete(0, "end")
        app.name_entry.insert(0, "  Ayşe   Nur  ")
        app.persona_chips.set("TEKNIK")
        app.voice_chips.set("tr-TR-AhmetNeural")
        app.rate_scale.set(-15)
        app.camera_toggle.set(False)
        app.proactive_toggle.set(False)
        app.body_chips.set("robot")
        app.glasses_chips.set("sunglasses")
        app.headwear_chips.set("antenna")
        app.theme_chips.set("purple_neon")
        got = app.settings()
        assert got == {
            "app": {"persona": "TEKNIK", "user_name": "Ayşe Nur"}, "tts": {"voice": "tr-TR-AhmetNeural", "rate_pct": -15},
            "camera": {"enabled": False}, "proactive": {"enabled": False},
            "avatar": {"body": "robot", "glasses": "sunglasses", "headwear": "antenna", "theme": "purple_neon"},
        }, got
        from config import save_settings                     # çıktı gerçekten config'e yazılabilir olmalı
        import tempfile
        from pathlib import Path

        for state in (a for _, a in PREVIEW_STATES):
            app.state_chips.set(state.value)
            for _ in range(3):
                app._draw_preview(time.monotonic(), 0.033)
        assert app._img is not None and app.preview_label.cget("image")
        app.name_entry.delete(0, "end")                      # boş ad geçerli: asistan ilk açılışta sorar
        assert app.settings()["app"]["user_name"] == ""
        app.name_entry.insert(0, "x" * 80)
        assert len(app.settings()["app"]["user_name"]) == MAX_NAME_LEN
        app.name_entry.delete(0, "end")
        app.name_entry.insert(0, "Ayşe Nur")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td) / "c.yaml"
            tmp.write_bytes(b"app:\r\n  user_name: T\r\n")
            save_settings(got, tmp)
            from config import load_config as _lc

            back = _lc(tmp)
            assert back.app.persona == "TEKNIK" and back.app.user_name == "Ayşe Nur" and back.avatar.body == "robot"
            assert not back.camera.enabled
            save_settings({"app": {"user_name": ""}}, tmp)
            assert _lc(tmp).app.user_name == ""
        app._start()
        assert app.result == got and app.root is None          # Tk nesneleri bırakıldı
        thread_safety_selftest(conf)
        print("launcher testi geçti.")
    else:
        print("Seçilen ayarlar:", run_launcher(conf))
