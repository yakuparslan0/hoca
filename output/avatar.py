"""Özelleştirilebilir asistan avatarı (PyGame, tamamen prosedürel çizim, harici görsel dosyası yok).

Varsayılan: minimal, fütüristik neon AI Küresi (holistik göz). Başlangıç panelindeki Avatar Stüdyosu'ndan şunlar seçilir:
  Gövde: AI Küresi, Robotik Kafa, Minimalist Baykuş, Sevimli Maskot
  Gözlük: Cyber Vizör, Yuvarlak Gözlük, Güneş Gözlüğü      Başlık: Kulaklık, Mezuniyet Kepi, Anten, Şapka
  Renk teması: Siber Mavi, Zümrüt Yeşili, Mor Neon, Altın Turuncu

Pürüzsüz çizim: tüm şekiller `ssaa` kat büyük sanal bir yüzeye çizilir, sonra `smoothscale` ile hedef boyuta
küçültülür (süper-örnekleme anti-aliasing). Gözler fare imlecini takip eder; durumlara göre animasyon:
  IDLE: nefes/halka     LISTENING: ses seviyesiyle halka dalgaları   THINKING: yukarı bakış, yörünge noktaları
  SPEAKING: gaga/ağız/ses çubukları + halka dalgaları (asistan sesiyle senkron)
  PROACTIVE: "?" balonu PAUSED: uyur (Zzz)   ERROR: "!" balonu   CALIBRATING: ilerleme halkası

Pencere: 260x260 çerçevesiz, sağ alt köşede, her zaman üstte, sol tuşla sürüklenebilir. Windows'ta ctypes ile
WS_EX_LAYERED uygulanır: önce piksel başına alfa (UpdateLayeredWindow, `avatar.per_pixel_alpha`), olmazsa renk
anahtarı (siyah = saydam). Diğer platformlarda atlanır.
`AvatarRenderer` pencereden bağımsızdır; başlangıç panelindeki canlı önizleme de aynı sınıfı kullanır.

Test: ai_tutor klasöründeyken `python -m output.avatar` (saf testler + çizim matrisi, ardından durumları gezen pencere;
pencere olmadan: `python -m output.avatar --no-window`)
"""
from __future__ import annotations

import math
import os
import random
import sys
import threading
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from config import AVATAR_BODIES, AVATAR_GLASSES, AVATAR_HEADWEAR, AVATAR_THEMES, AvatarCfg, Config
from core.events import EventBus, HotkeyEvent
from core.shared_state import AvatarState, Mode, SharedData, SharedState
from utils.logger import get_logger

log = get_logger("avatar")

IS_WIN = sys.platform == "win32"
KEY = (0, 0, 0)  # saydam renk anahtarı (çizimde saf siyah kullanılmaz)

Color = Tuple[int, int, int]
Point = Tuple[float, float]

WHITE = (255, 255, 255)
BEAK = (250, 176, 60)
BEAK_DARK = (196, 116, 30)
MOUTH_IN = (112, 30, 52)
TASSEL = (246, 196, 64)
METAL_DARK = (44, 50, 68)


@dataclass(frozen=True)
class Palette:
    primary: Color    # ana neon renk
    light: Color      # açık ton (parlama, göz bebeği)
    dark: Color       # koyu ton (gövde)
    deep: Color       # en koyu ton (göz yuvası, ekran)


THEMES: Dict[str, Palette] = {
    "cyber_blue": Palette((60, 170, 255), (160, 224, 255), (14, 40, 88), (7, 16, 38)),
    "emerald": Palette((40, 214, 150), (160, 255, 214), (10, 62, 48), (5, 28, 24)),
    "purple_neon": Palette((180, 92, 255), (228, 176, 255), (46, 18, 88), (22, 9, 44)),
    "gold_orange": Palette((255, 170, 40), (255, 218, 140), (84, 46, 10), (40, 20, 6)),
}

# Seçenek etiketleri (başlangıç paneli kullanır); anahtarlar config.py'deki AVATAR_* ile aynıdır
BODY_LABELS = {"orb": "AI Küresi", "robot": "Robotik Kafa", "owl": "Minimalist Baykuş", "mascot": "Sevimli Maskot"}
GLASSES_LABELS = {"none": "Yok", "visor": "Cyber Vizör", "round": "Yuvarlak Gözlük", "sunglasses": "Güneş Gözlüğü"}
HEADWEAR_LABELS = {"none": "Yok", "headphones": "Kulaklık", "cap": "Mezuniyet Kepi", "antenna": "Anten", "hat": "Şapka"}
THEME_LABELS = {"cyber_blue": "Siber Mavi", "emerald": "Zümrüt Yeşili", "purple_neon": "Mor Neon",
                "gold_orange": "Altın Turuncu"}


@dataclass(frozen=True)
class AvatarStyle:
    body: str = "orb"
    glasses: str = "none"
    headwear: str = "none"
    theme: str = "cyber_blue"

    @staticmethod
    def from_cfg(cfg: AvatarCfg) -> "AvatarStyle":
        return AvatarStyle(cfg.body, cfg.glasses, cfg.headwear, cfg.theme)

    def valid(self) -> "AvatarStyle":
        return AvatarStyle(
            self.body if self.body in AVATAR_BODIES else "orb",
            self.glasses if self.glasses in AVATAR_GLASSES else "none",
            self.headwear if self.headwear in AVATAR_HEADWEAR else "none",
            self.theme if self.theme in AVATAR_THEMES else "cyber_blue",
        )


ERROR_COLOR = (240, 70, 70)
PAUSED_COLOR = (140, 142, 158)


def mul(c: Color, k: float) -> Color:
    return (max(1, min(255, int(c[0] * k))), max(1, min(255, int(c[1] * k))), max(1, min(255, int(c[2] * k))))


def lerp_color(a: Color, b: Color, t: float) -> Color:
    t = max(0.0, min(1.0, t))
    return (int(a[0] + (b[0] - a[0]) * t), int(a[1] + (b[1] - a[1]) * t), int(a[2] + (b[2] - a[2]) * t))


def lighten(c: Color, t: float) -> Color:
    return lerp_color(c, WHITE, t)


def proactive_envelope(since: float) -> float:
    """İki kez yumuşak parlama (0,6 sn periyot), sonra sabit orta parlaklık."""
    if since < 1.2:
        return 0.35 + 0.65 * max(0.0, math.sin(since * math.pi / 0.6))
    return 0.55


def ellipse_points(cx: float, cy: float, rx: float, ry: float, angle_deg: float = 0.0, n: int = 28) -> List[Point]:
    """Döndürülmüş elips çokgeni (pygame elipsleri döndüremez)."""
    a = math.radians(angle_deg)
    ca, sa = math.cos(a), math.sin(a)
    pts = []
    for i in range(n):
        t = 2 * math.pi * i / n
        x, y = rx * math.cos(t), ry * math.sin(t)
        pts.append((cx + x * ca - y * sa, cy + x * sa + y * ca))
    return pts


def arc_points(cx: float, cy: float, rx: float, ry: float, a0: float, a1: float, n: int = 16) -> List[Point]:
    """Derece cinsinden (ekran yönünde, saat yönü) elips yayı noktaları."""
    return [(cx + rx * math.cos(math.radians(a0 + (a1 - a0) * i / n)),
             cy + ry * math.sin(math.radians(a0 + (a1 - a0) * i / n))) for i in range(n + 1)]


def look_offset(dx: float, dy: float, max_r: float) -> Point:
    """Bakış yönünü (dx, dy) göz bebeği kaydırmasına çevirir (uzaklık arttıkça doyuma ulaşır)."""
    dist = math.hypot(dx, dy)
    if dist < 1e-6:
        return 0.0, 0.0
    k = max_r * min(1.0, dist / 300.0) / dist
    return dx * k, dy * k


# --------------------------------------------------------------------------- Windows yardımcıları
def _win_work_area() -> Optional[Tuple[int, int, int, int]]:
    if not IS_WIN:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        rect = wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)  # SPI_GETWORKAREA
        return rect.left, rect.top, rect.right, rect.bottom
    except Exception:
        return None


class WindowTools:
    """Pencere konumu/üstte tutma/saydamlık/imleç. Windows dışında no-op'a yakın davranır."""

    def __init__(self) -> None:
        self.hwnd: Optional[int] = None
        self._sdl_window = None

    def attach(self, pygame_module) -> None:
        try:
            if IS_WIN:
                self.hwnd = int(pygame_module.display.get_wm_info()["window"])
            else:
                from pygame._sdl2.video import Window  # pygame 2: deneysel ama yaygın

                self._sdl_window = Window.from_display_module()
        except Exception as exc:
            log.info("Pencere araçları kullanılamıyor (%s); sürükleme/üstte tutma kısıtlı olabilir.", exc)

    def make_transparent_topmost(self, color_key: bool = True) -> None:
        """Pencereyi katmanlı + her zaman üstte yapar. color_key=True: siyah = saydam (SetLayeredWindowAttributes);
        False: yalnızca WS_EX_LAYERED (içerik UpdateLayeredWindow ile verilir)."""
        if not (IS_WIN and self.hwnd):
            return
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.GetWindowLongW.restype = ctypes.c_long
            user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
            user32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_ubyte, wintypes.DWORD]
            GWL_EXSTYLE, WS_EX_LAYERED, WS_EX_TOOLWINDOW, LWA_COLORKEY = -20, 0x00080000, 0x00000080, 0x1
            ex = user32.GetWindowLongW(self.hwnd, GWL_EXSTYLE)
            # önce katmanlı biti sıfırlanır: UpdateLayeredWindow'dan renk anahtarına geri dönüş de çalışsın
            user32.SetWindowLongW(self.hwnd, GWL_EXSTYLE, (ex & ~WS_EX_LAYERED) | WS_EX_TOOLWINDOW)
            user32.SetWindowLongW(self.hwnd, GWL_EXSTYLE, (ex | WS_EX_LAYERED | WS_EX_TOOLWINDOW))
            if color_key:
                colorref = KEY[0] | (KEY[1] << 8) | (KEY[2] << 16)
                user32.SetLayeredWindowAttributes(self.hwnd, colorref, 0, LWA_COLORKEY)
            self.keep_on_top()
        except Exception as exc:
            log.warning("Saydam pencere ayarlanamadı: %s", exc)

    def keep_on_top(self) -> None:
        if not (IS_WIN and self.hwnd):
            return
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int, wintypes.UINT]
            # HWND_TOPMOST=-1; SWP_NOMOVE|SWP_NOSIZE|SWP_NOACTIVATE
            user32.SetWindowPos(self.hwnd, wintypes.HWND(-1), 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0010)
        except Exception:
            pass

    def get_pos(self) -> Optional[Tuple[int, int]]:
        try:
            if IS_WIN and self.hwnd:
                import ctypes
                from ctypes import wintypes

                rect = wintypes.RECT()
                ctypes.windll.user32.GetWindowRect(self.hwnd, ctypes.byref(rect))
                return rect.left, rect.top
            if self._sdl_window is not None:
                return tuple(self._sdl_window.position)  # type: ignore[return-value]
        except Exception:
            pass
        return None

    def set_pos(self, x: int, y: int) -> None:
        try:
            if IS_WIN and self.hwnd:
                import ctypes
                from ctypes import wintypes

                user32 = ctypes.windll.user32
                user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                                ctypes.c_int, ctypes.c_int, wintypes.UINT]
                # SWP_NOSIZE|SWP_NOZORDER|SWP_NOACTIVATE
                user32.SetWindowPos(self.hwnd, None, int(x), int(y), 0, 0, 0x0001 | 0x0004 | 0x0010)
            elif self._sdl_window is not None:
                self._sdl_window.position = (int(x), int(y))
        except Exception:
            pass

    @staticmethod
    def cursor_pos() -> Optional[Tuple[int, int]]:
        """Ekran koordinatında fare imleci (yalnızca Windows; diğerlerinde None)."""
        if not IS_WIN:
            return None
        try:
            import ctypes
            from ctypes import wintypes

            pt = wintypes.POINT()
            if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
                return pt.x, pt.y
        except Exception:
            pass
        return None


class LayeredPresenter:
    """Piksel başına alfa: kare, 32-bit önceden-çarpılmış BGRA DIB olarak UpdateLayeredWindow ile gösterilir.
    Kenarlar masaüstüyle doğru harmanlanır (renk anahtarındaki koyu halka olmaz). Hata olursa present() False döner."""

    def __init__(self, hwnd: int, size: int) -> None:
        import ctypes
        from ctypes import POINTER, Structure, byref, c_long, c_ubyte, c_uint, c_ulong, c_ushort, c_void_p

        class BITMAPINFOHEADER(Structure):
            _fields_ = [("biSize", c_ulong), ("biWidth", c_long), ("biHeight", c_long), ("biPlanes", c_ushort),
                        ("biBitCount", c_ushort), ("biCompression", c_ulong), ("biSizeImage", c_ulong),
                        ("biXPelsPerMeter", c_long), ("biYPelsPerMeter", c_long), ("biClrUsed", c_ulong),
                        ("biClrImportant", c_ulong)]

        class POINT(Structure):
            _fields_ = [("x", c_long), ("y", c_long)]

        class SIZE(Structure):
            _fields_ = [("cx", c_long), ("cy", c_long)]

        class BLENDFUNCTION(Structure):
            _fields_ = [("BlendOp", c_ubyte), ("BlendFlags", c_ubyte), ("SourceConstantAlpha", c_ubyte),
                        ("AlphaFormat", c_ubyte)]

        user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
        user32.GetDC.argtypes, user32.GetDC.restype = [c_void_p], c_void_p
        user32.ReleaseDC.argtypes = [c_void_p, c_void_p]
        gdi32.CreateCompatibleDC.argtypes, gdi32.CreateCompatibleDC.restype = [c_void_p], c_void_p
        gdi32.CreateDIBSection.argtypes = [c_void_p, POINTER(BITMAPINFOHEADER), c_uint, POINTER(c_void_p), c_void_p, c_uint]
        gdi32.CreateDIBSection.restype = c_void_p
        gdi32.SelectObject.argtypes, gdi32.SelectObject.restype = [c_void_p, c_void_p], c_void_p
        gdi32.DeleteObject.argtypes = [c_void_p]
        gdi32.DeleteDC.argtypes = [c_void_p]
        user32.UpdateLayeredWindow.argtypes = [c_void_p, c_void_p, POINTER(POINT), POINTER(SIZE), c_void_p,
                                               POINTER(POINT), c_ulong, POINTER(BLENDFUNCTION), c_ulong]
        self._ctypes, self._user32, self._gdi32 = ctypes, user32, gdi32
        self.hwnd, self.size = hwnd, size
        self._screen_dc = user32.GetDC(None)
        self._mem_dc = gdi32.CreateCompatibleDC(self._screen_dc)
        header = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), size, -size, 1, 32, 0, 0, 0, 0, 0, 0)  # üstten alta
        self._bits = c_void_p()
        self._bmp = gdi32.CreateDIBSection(self._screen_dc, byref(header), 0, byref(self._bits), None, 0)
        if not self._bmp or not self._bits:
            raise OSError("DIB oluşturulamadı")
        self._old = gdi32.SelectObject(self._mem_dc, self._bmp)
        self._pt0, self._sz = POINT(0, 0), SIZE(size, size)
        self._blend = BLENDFUNCTION(0, 0, 255, 1)         # AC_SRC_OVER, kaynak kanal alfası (AC_SRC_ALPHA)
        self._byref = byref

    def present(self, bgra: bytes) -> bool:
        try:
            self._ctypes.memmove(self._bits, bgra, len(bgra))
            # pptDst=None: pencere konumu korunur; ULW_ALPHA = 2
            return bool(self._user32.UpdateLayeredWindow(self.hwnd, self._screen_dc, None, self._byref(self._sz), self._mem_dc,
                                                         self._byref(self._pt0), 0, self._byref(self._blend), 2))
        except Exception:
            return False

    def close(self) -> None:
        try:
            self._gdi32.SelectObject(self._mem_dc, self._old)
            self._gdi32.DeleteObject(self._bmp)
            self._gdi32.DeleteDC(self._mem_dc)
            self._user32.ReleaseDC(None, self._screen_dc)
        except Exception:
            pass


# --------------------------------------------------------------------------- çizici
class AvatarRenderer:
    """Pencereden bağımsız çizici: render() her çağrıda `size`x`size` yüzey döndürür (KEY arka plan).

    Tüm çizim BASE=260 birimlik koordinatlarda yazılmıştır; `ssaa` kat büyük sanal yüzeye çizilir ve
    smoothscale ile küçültülür.
    """

    BASE = 260.0

    def __init__(self, pg, size: int, style: AvatarStyle, ssaa: int = 3) -> None:
        self._pg = pg
        self.size = size
        self.ssaa = max(1, min(4, int(ssaa)))
        self.S = size * self.ssaa
        self.k = self.S / self.BASE
        self.style = style.valid()
        self.pal = THEMES[self.style.theme]
        if not pg.font.get_init():
            pg.font.init()
        self._hi = pg.Surface((self.S, self.S))
        self._lo = pg.Surface((size, size))
        self._alpha_lo = pg.Surface((size, size), pg.SRCALPHA, 32)
        fonts = "segoeui,arial,dejavusans"
        self._small_font = pg.font.SysFont(fonts, max(10, int(16 * self.k)), bold=True)
        self._big_font = pg.font.SysFont(fonts, max(14, int(28 * self.k)), bold=True)
        self._text_font = pg.font.SysFont(fonts, max(10, int(12.5 * self.k)), bold=True)
        self.accent: Color = self.pal.primary
        self._dy = 0.0
        self._look: Point = (0.0, 0.0)
        self._mouth = 0.0
        self._wing = 0.0
        self._open = 1.0
        self._spin = 0.0
        self._pulses: List[float] = []
        self._last_pulse = 0.0
        self._next_blink = 2.0
        self._blink_until = 0.0
        self._surf = self._hi

    def set_style(self, style: AvatarStyle) -> None:
        self.style = style.valid()
        self.pal = THEMES[self.style.theme]

    # ------------------------------------------------------------------ çizim ilkelleri
    def P(self, x: float, y: float) -> Tuple[int, int]:
        return int(round(x * self.k)), int(round((y + self._dy) * self.k))

    def R(self, x: float, y: float, w: float, h: float) -> Tuple[int, int, int, int]:
        px, py = self.P(x, y)
        return px, py, max(1, int(round(w * self.k))), max(1, int(round(h * self.k)))

    def L(self, v: float) -> int:
        return max(1, int(round(v * self.k)))

    def circle(self, col: Color, x: float, y: float, r: float, width: float = 0) -> None:
        self._pg.draw.circle(self._surf, col, self.P(x, y), self.L(r), self.L(width) if width else 0)

    def ellipse(self, col: Color, x: float, y: float, w: float, h: float, width: float = 0) -> None:
        self._pg.draw.ellipse(self._surf, col, self.R(x, y, w, h), self.L(width) if width else 0)

    def ell_c(self, col: Color, cx: float, cy: float, rx: float, ry: float, width: float = 0) -> None:
        self.ellipse(col, cx - rx, cy - ry, 2 * rx, 2 * ry, width)

    def rrect(self, col: Color, x: float, y: float, w: float, h: float, r: float, width: float = 0) -> None:
        self._pg.draw.rect(self._surf, col, self.R(x, y, w, h), self.L(width) if width else 0,
                           border_radius=self.L(r))

    def poly(self, col: Color, pts: Sequence[Point], width: float = 0) -> None:
        self._pg.draw.polygon(self._surf, col, [self.P(x, y) for x, y in pts], self.L(width) if width else 0)

    def line(self, col: Color, a: Point, b: Point, width: float = 2) -> None:
        w = self.L(width)
        pa, pb = self.P(*a), self.P(*b)
        self._pg.draw.line(self._surf, col, pa, pb, w)
        if w >= 4:                                   # yuvarlak uçlar
            self._pg.draw.circle(self._surf, col, pa, w // 2)
            self._pg.draw.circle(self._surf, col, pb, w // 2)

    def lines(self, col: Color, pts: Sequence[Point], width: float = 2) -> None:
        if len(pts) < 2:
            return
        w = self.L(width)
        ps = [self.P(x, y) for x, y in pts]
        self._pg.draw.lines(self._surf, col, False, ps, w)
        if w >= 4:                                   # kalın çizgide eklem boşluklarını yuvarlakla kapat
            for p in ps:
                self._pg.draw.circle(self._surf, col, p, w // 2)

    def grad_ellipse(self, cx: float, cy: float, rx: float, ry: float, outer: Color, inner: Color,
                     hl: Point = (-0.3, -0.35), steps: int = 14) -> None:
        """Işık noktası (hl) yönüne kayan, eş merkezli elipslerle radyal degrade."""
        for i in range(steps):
            t = i / (steps - 1)
            s = 1.0 - 0.8 * t
            self.ell_c(lerp_color(outer, inner, t), cx + hl[0] * rx * t * 0.6, cy + hl[1] * ry * t * 0.6, rx * s, ry * s)

    # ------------------------------------------------------------------ animasyon durumu
    def _update_motion(self, s: SharedData, now: float, dt: float, look_vec: Optional[Point]) -> None:
        state = s.avatar_state
        k = 1.0 - math.exp(-dt / 0.08) if dt > 0 else 1.0

        if state == AvatarState.SPEAKING:
            target_dy = -3.0 * s.voice_level + 1.5 * math.sin(now * 5)
        elif state == AvatarState.PAUSED:
            target_dy = 2.0 + math.sin(now * 1.0)
        elif state == AvatarState.PROACTIVE:
            target_dy = -2.5 * abs(math.sin(now * 5))
        else:
            target_dy = 2.0 * math.sin(now * 1.6)
        self._dy += (target_dy - self._dy) * k

        if state == AvatarState.THINKING:
            target = (6.0 + 1.5 * math.sin(now * 1.3), -6.0)
        elif state == AvatarState.LISTENING:
            target = (-2.0, 1.0)
        elif state == AvatarState.CALIBRATING:
            target = (0.0, 2.0)
        elif look_vec is not None:
            target = look_offset(look_vec[0], look_vec[1], 6.5)      # fare imlecini takip
        else:
            target = (3.0 * math.sin(now * 0.4), 1.0)
        self._look = (self._look[0] + (target[0] - self._look[0]) * k,
                      self._look[1] + (target[1] - self._look[1]) * k)

        mouth_target = min(1.0, s.voice_level * 1.8) if state == AvatarState.SPEAKING else 0.0
        km = 1.0 - math.exp(-dt / 0.04) if dt > 0 else 1.0
        self._mouth += (mouth_target - self._mouth) * km
        if state == AvatarState.PROACTIVE:
            wing_target = 0.75 + 0.25 * math.sin(now * 9)
        elif state == AvatarState.SPEAKING:
            wing_target = 0.25 + 0.35 * s.voice_level + 0.1 * math.sin(now * 4)
        else:
            wing_target = 0.0
        self._wing += (wing_target - self._wing) * k

        if now >= self._next_blink:
            self._blink_until = now + 0.14
            self._next_blink = now + random.uniform(2.5, 5.5)
        if state == AvatarState.PAUSED:
            open_target = 0.06
        elif now < self._blink_until:
            open_target = abs((self._blink_until - now) / 0.14 - 0.5) * 2.0 * 0.9 + 0.06   # V biçimli kırpma
        elif state in (AvatarState.LISTENING, AvatarState.PROACTIVE):
            open_target = 1.1
        else:
            open_target = 1.0
        self._open += (open_target - self._open) * (1.0 - math.exp(-dt / 0.03) if dt > 0 else 1.0)

        spin_speed = {AvatarState.THINKING: 260.0, AvatarState.CALIBRATING: 120.0, AvatarState.PAUSED: 6.0,
                      AvatarState.SPEAKING: 70.0 + 80.0 * s.voice_level, AvatarState.LISTENING: 55.0}.get(state, 28.0)
        self._spin = (self._spin + spin_speed * dt) % 360.0

        # ses dalgası halkaları: konuşurken asistan sesi, dinlerken mikrofon seviyesiyle tetiklenir
        level = s.voice_level if state == AvatarState.SPEAKING else s.mic_level if state == AvatarState.LISTENING else 0.0
        self._pulses = [a + dt / 0.9 for a in self._pulses if a + dt / 0.9 < 1.0]
        if level > 0.1 and now - self._last_pulse > max(0.16, 0.5 - 0.4 * level):
            self._pulses.append(0.0)
            self._last_pulse = now

        accent_target = {AvatarState.ERROR: ERROR_COLOR,
                         AvatarState.PAUSED: lerp_color(self.pal.primary, PAUSED_COLOR, 0.75),
                         AvatarState.CALIBRATING: lighten(self.pal.primary, 0.55)}.get(state, self.pal.primary)
        kc = 1.0 - math.exp(-dt / 0.1) if dt > 0 else 1.0
        self.accent = lerp_color(self.accent, accent_target, kc)

    # ------------------------------------------------------------------ ortak parçalar
    def _eye(self, cx: float, cy: float, r: float, sclera: Color, iris: Color, pupil: Color,
             pupil_ratio: float = 0.55, rim: Optional[Color] = None, glint: bool = True) -> None:
        """Genel göz: açıklığa (blink) göre basılan elips + imleci izleyen göz bebeği."""
        op = max(0.0, min(1.2, self._open))
        sc = r / 19.0
        if op < 0.16:                                        # kapalı göz: kavisli çizgi
            self.lines(rim or pupil, arc_points(cx, cy - r * 0.25, r * 0.62, r * 0.4, 25, 155, 10), max(2.5, r * 0.16))
            return
        h = r * min(op, 1.08)
        self.ell_c(sclera, cx, cy, r, h)
        px, py = cx + self._look[0] * sc, cy + self._look[1] * sc * min(1.0, op)
        pr = min(r * pupil_ratio, h - 1.5)
        self.ell_c(iris, px, py, pr * 1.0, pr)
        self.ell_c(pupil, px, py, pr * 0.55, pr * 0.55)
        if glint and op > 0.5:
            self.circle(WHITE, px - pr * 0.35, py - pr * 0.4, max(1.2, pr * 0.24))
        if rim:
            self.ell_c(rim, cx, cy, r, h, max(1.5, r * 0.12))

    def _brows(self, geo: dict, state: AvatarState, now: float, col: Color) -> None:
        (lx, ly, lr), (rx, ry, rr) = geo["eyes"][0], geo["eyes"][1]
        y = ly - lr - 9
        if state == AvatarState.THINKING:
            la, lb, ra, rb = (lx - lr, y + 2), (lx + lr, y - 2), (rx - rr, y - 8), (rx + rr, y - 2)
        elif state == AvatarState.ERROR:
            la, lb, ra, rb = (lx - lr, y + 3), (lx + lr, y - 4), (rx - rr, y - 4), (rx + rr, y + 3)
        elif state == AvatarState.PROACTIVE:
            lift = 4 + 2 * math.sin(now * 6)
            la, lb, ra, rb = (lx - lr, y - lift), (lx + lr, y - lift - 3), (rx - rr, y - lift - 3), (rx + rr, y - lift)
        elif state == AvatarState.LISTENING:
            la, lb, ra, rb = (lx - lr, y - 2), (lx + lr, y - 5), (rx - rr, y - 5), (rx + rr, y - 2)
        elif state == AvatarState.PAUSED:
            la, lb, ra, rb = (lx - lr, y + 4), (lx + lr, y + 4), (rx - rr, y + 4), (rx + rr, y + 4)
        else:
            la, lb, ra, rb = (lx - lr, y), (lx + lr, y - 3), (rx - rr, y - 3), (rx + rr, y)
        self.line(col, la, lb, 3.5)
        self.line(col, ra, rb, 3.5)

    # ------------------------------------------------------------------ gövdeler
    def _body_orb(self, s: SharedData, now: float) -> dict:
        p, acc = self.pal, self.accent
        cx, cy, R = 130.0, 130.0, 76.0
        for i in range(3):                                   # dönen yay segmentleri
            a0 = self._spin + i * 120
            for seg_r, w, k in ((96, 4.5, 0.95), (103, 2.0, 0.45)):
                self.lines(mul(acc, k), arc_points(cx, cy, seg_r, seg_r, a0, a0 + (68 if seg_r == 96 else 30), 22), w)
        self.circle(mul(acc, 0.32), cx, cy, 96, 1.4)
        for age in self._pulses:                             # ses dalgası halkaları (siyaha doğru sönerek)
            self.circle(mul(acc, 0.8 * (1 - age) + 0.02), cx, cy, 80 + 24 * age, 2.4)
        self.grad_ellipse(cx, cy, R, R, p.deep, p.dark, hl=(-0.38, -0.42), steps=16)
        self.circle(acc, cx, cy, R, 3)
        self.lines(mul(acc, 0.35), arc_points(cx, cy, R - 9, R - 9, 25, 155, 24), 1.4)
        self.lines(lighten(acc, 0.55), arc_points(cx, cy, R - 7, R - 7, 205, 250, 12), 2.4)   # üst-sol parlama

        # holistik göz
        ex, ey = 130.0, 122.0
        op = max(0.0, min(1.1, self._open))
        rx, ry = 41.0, 27.0 * min(op, 1.05)
        if op < 0.16:
            self.lines(acc, arc_points(ex, ey - 4, 38, 12, 20, 160, 16), 3.5)
        else:
            self.ell_c(p.deep, ex, ey, rx, ry)
            ir = max(3.0, min(18.0, ry - 2.5))
            ox = max(-(rx - ir - 5), min(rx - ir - 5, self._look[0] * 1.6))
            oy = self._look[1] * 0.9 * min(1.0, op)
            oy = max(-(ry - ir - 1), min(ry - ir - 1, oy))
            self.grad_ellipse(ex + ox, ey + oy, ir, ir, acc, lighten(p.light, 0.25), hl=(-0.3, -0.3), steps=9)
            self.circle(p.deep, ex + ox, ey + oy, ir * (0.4 + 0.1 * self._mouth))
            if ir > 8:
                self.circle(WHITE, ex + ox - ir * 0.35, ey + oy - ir * 0.4, max(1.5, ir * 0.17))
            self.ell_c(acc, ex, ey, rx, ry, 3)

        # alt ses çubukları (konuşma/dinleme seviyesiyle)
        level = s.voice_level if s.avatar_state == AvatarState.SPEAKING else s.mic_level if s.avatar_state == AvatarState.LISTENING else 0.0
        for i in range(9):
            wave = 0.5 + 0.5 * math.sin(now * 9 + i * 0.95)
            h = 3.0 + level * 22.0 * (0.35 + 0.65 * wave) * (1 - abs(i - 4) / 6.0)
            self.rrect(mul(acc, 0.95 if level > 0.05 else 0.5), 130 - 45 + i * 10 - 2, 168 - h / 2, 4, h, 2)

        if s.avatar_state == AvatarState.THINKING:           # göz çevresinde dönen noktalar
            for i in range(3):
                a = now * 3.2 + i * 2.094
                self.circle(lighten(acc, 0.4), ex + 55 * math.cos(a), ey + 20 * math.sin(a) - 4, 3.4)
        return dict(eyes=[(ex, ey, 18.0)], lenses=[(ex, ey + 1, 54.0, 31.0)], top=(130.0, 54.0), top_hw=36.0,
                    side_y=130.0, side_l=54.0, side_r=206.0, side_x_ear=(52.0, 208.0))

    def _body_robot(self, s: SharedData, now: float) -> dict:
        p, acc = self.pal, self.accent
        shell = lerp_color((150, 160, 180), p.primary, 0.35)
        dark, hi = mul(shell, 0.6), lighten(shell, 0.35)
        self.rrect(dark, 108, 186, 44, 16, 4)                                        # boyun
        self.rrect(dark, 42, 100, 18, 50, 8)                                         # kulak panelleri
        self.rrect(dark, 200, 100, 18, 50, 8)
        self.circle(acc, 51, 125, 3.5)
        self.circle(acc, 209, 125, 3.5)
        self.rrect(dark, 52, 62, 156, 132, 34)                                       # kafa
        self.rrect(shell, 55, 65, 150, 126, 31)
        self.rrect(hi, 74, 69, 112, 9, 4.5)
        if self.style.headwear not in ("antenna", "hat", "cap"):                      # küçük anten ucu
            self.line(dark, (130, 64), (130, 50), 3)
            self.circle(mul(acc, 0.55 + 0.45 * abs(math.sin(now * 2.2))), 130, 47, 4.2)
        self.rrect(p.deep, 72, 82, 116, 92, 26)                                      # ekran
        self.rrect(acc, 72, 82, 116, 92, 26, 3)
        for ex in (104.0, 156.0):
            self._eye(ex, 118, 18, (14, 24, 44), acc, lighten(acc, 0.7), pupil_ratio=0.62, rim=mul(acc, 0.8))
        mh = 4.0 + 16.0 * self._mouth
        self.rrect(acc, 108, 151, 44, mh, min(6.0, mh / 2))
        for i in range(5):                                                           # ağız altı ışık noktaları
            self.circle(mul(acc, 0.35), 112 + i * 9, 168, 1.6)
        self._brows(dict(eyes=[(104, 118, 18), (156, 118, 18)]), s.avatar_state, now, mul(acc, 0.9))
        return dict(eyes=[(104.0, 118.0, 18.0), (156.0, 118.0, 18.0)],
                    lenses=[(104.0, 118.0, 25.0, 24.0), (156.0, 118.0, 25.0, 24.0)], top=(130.0, 62.0), top_hw=50.0,
                    side_y=125.0, side_l=44.0, side_r=216.0, side_x_ear=(42.0, 218.0))

    def _body_owl(self, s: SharedData, now: float) -> dict:
        p, acc = self.pal, self.accent
        body = lerp_color(p.dark, p.primary, 0.5)
        dark = mul(body, 0.68)
        belly = lighten(body, 0.55)
        face = lighten(body, 0.85)
        outline = mul(body, 0.4)

        def wing(px: float, py: float, angle: float) -> None:
            a = math.radians(angle)
            pts = ellipse_points(px - 32 * math.sin(a), py + 32 * math.cos(a), 16, 38, angle)
            self.poly(dark, pts)
            self.poly(outline, pts, 2.5)

        wing(72, 124, 14 - 4 * math.sin(now * 1.6))
        for sx in (-1, 1):                                                           # kulak tüyleri
            tuft = [(130 + sx * 38, 78), (130 + sx * 60, 46), (130 + sx * 64, 86)]
            self.poly(dark, tuft)
            self.poly(outline, tuft, 2.5)
        self.grad_ellipse(130, 138, 71, 82, dark, body, hl=(-0.3, -0.4), steps=12)
        self.ell_c(outline, 130, 138, 71, 82, 3)
        self.ell_c(belly, 130, 172, 42, 44)
        for row, y in enumerate((160, 176, 192)):
            for i in range(2 if row == 1 else 3):
                x = 130 + (i - (1 if row == 1 else 2) / 2.0) * 20 - (0 if row == 1 else 0)
                self.lines(mul(belly, 0.8), arc_points(x, y - 3, 6, 5, 20, 160, 6), 2)
        for x in (112, 148):
            for d in (-6, 0, 6):
                self.ellipse(BEAK, x + d - 4, 218, 9, 10)
        wing(188, 124, -14 - 96 * self._wing)
        self.circle(face, 104, 112, 33)
        self.circle(face, 156, 112, 33)
        self.ellipse(face, 100, 92, 60, 52)
        for ex in (104.0, 156.0):
            self._eye(ex, 112, 22, WHITE, lerp_color(p.deep, acc, 0.25), (16, 14, 24), pupil_ratio=0.62)
        self._brows(dict(eyes=[(104, 112, 22), (156, 112, 22)]), s.avatar_state, now, outline)
        o = self._mouth * 9.0                                                        # gaga (sesle senkron)
        if o < 0.8:
            self.poly(BEAK, [(121, 128), (139, 128), (130, 145)])
            self.poly(BEAK_DARK, [(121, 128), (139, 128), (130, 145)], 2)
        else:
            self.poly(MOUTH_IN, [(122, 134), (138, 134), (130, 146 + o)])
            for pts in ([(121, 127), (139, 127), (130, 139)], [(124, 137 + o), (136, 137 + o), (130, 147 + o)]):
                self.poly(BEAK, pts)
                self.poly(BEAK_DARK, pts, 2)
        return dict(eyes=[(104.0, 112.0, 22.0), (156.0, 112.0, 22.0)],
                    lenses=[(104.0, 112.0, 30.0, 30.0), (156.0, 112.0, 30.0, 30.0)], top=(130.0, 58.0), top_hw=42.0,
                    side_y=128.0, side_l=62.0, side_r=198.0, side_x_ear=(59.0, 201.0))

    def _body_mascot(self, s: SharedData, now: float) -> dict:
        p, acc = self.pal, self.accent
        body = lerp_color(p.primary, WHITE, 0.2)
        dark = mul(p.primary, 0.55)
        outline = mul(p.primary, 0.38)
        inner_ear = lighten(body, 0.5)
        for sx in (-1, 1):                                                           # yuvarlak kulaklar
            self.circle(outline, 130 + sx * 60, 84, 20)
            self.circle(dark, 130 + sx * 60, 84, 17.5)
            self.circle(inner_ear, 130 + sx * 60, 85, 9)
        wave = 0.0 if s.avatar_state != AvatarState.PROACTIVE else 14 * math.sin(now * 9)
        self.circle(outline, 50, 170, 14)                                            # kollar
        self.circle(body, 50, 170, 12)
        self.circle(outline, 210, 170 - max(0.0, wave) * 2 - self._wing * 30, 14)
        self.circle(body, 210, 170 - max(0.0, wave) * 2 - self._wing * 30, 12)
        self.grad_ellipse(130, 138, 80, 74, dark, body, hl=(-0.32, -0.4), steps=14)
        self.ell_c(outline, 130, 138, 80, 74, 3)
        self.ell_c(lighten(body, 0.55), 130, 176, 38, 30)                            # karın
        for x in (104, 156):
            self.ell_c(outline, x, 210, 17, 8)
            self.ell_c(dark, x, 209, 15.5, 6.5)
        for ex in (99.0, 161.0):
            self.ell_c((255, 156, 176), ex + (-8 if ex < 130 else 8), 154, 11, 6.5)   # yanaklar
        for ex in (99.0, 161.0):
            self._eye(ex, 128, 20, WHITE, lerp_color(p.deep, acc, 0.3), (14, 12, 22), pupil_ratio=0.66)
        self._brows(dict(eyes=[(99, 128, 20), (161, 128, 20)]), s.avatar_state, now, outline)
        m = self._mouth
        if m < 0.08:
            self.lines((70, 30, 44), arc_points(130, 146, 14, 9, 25, 155, 14), 3.2)
        else:
            self.ell_c(MOUTH_IN, 130, 156 + 3 * m, 12 + 3 * m, 4 + 11 * m)
            self.ell_c((235, 110, 130), 130, 160 + 6 * m, 7, 2.5 + 3 * m)
        return dict(eyes=[(99.0, 128.0, 20.0), (161.0, 128.0, 20.0)],
                    lenses=[(99.0, 128.0, 28.0, 27.0), (161.0, 128.0, 28.0, 27.0)], top=(130.0, 66.0), top_hw=44.0,
                    side_y=132.0, side_l=52.0, side_r=208.0, side_x_ear=(50.0, 210.0))

    # ------------------------------------------------------------------ aksesuarlar
    def _headwear(self, geo: dict, now: float, s: SharedData) -> None:
        kind, p, acc = self.style.headwear, self.pal, self.accent
        tx, ty = geo["top"]
        hw = geo["top_hw"]
        if kind == "headphones":
            cx, cy = 130.0, geo["side_y"]
            rx, ry = (geo["side_r"] - geo["side_l"]) / 2 + 8, cy - ty + 8
            band = arc_points(cx, cy, rx, ry, 180, 360, 28)
            self.lines(METAL_DARK, band, 9)
            self.lines(mul(acc, 0.9), arc_points(cx, cy, rx, ry, 188, 352, 28), 2.2)
            for x in (geo["side_x_ear"][0], geo["side_x_ear"][1]):
                self.rrect(METAL_DARK, x - 11, cy - 22, 22, 44, 10)
                self.rrect(lerp_color(METAL_DARK, acc, 0.25), x - 7, cy - 17, 14, 34, 7)
                self.circle(acc, x, cy, 3.2)
        elif kind == "cap":
            cap, cap_hi = mul(p.primary, 0.32), mul(p.primary, 0.5)
            self.poly(cap, [(tx - hw * 0.6, ty + 4), (tx + hw * 0.6, ty + 4), (tx + hw * 0.5, ty - 12), (tx - hw * 0.5, ty - 12)])
            board = [(tx, ty - 40), (tx + hw * 1.45, ty - 22), (tx, ty - 4), (tx - hw * 1.45, ty - 22)]
            self.poly(cap_hi, board)
            self.poly(cap, board, 2.5)
            self.circle(TASSEL, tx, ty - 22, 3.5)
            end = (tx + hw * 1.15 + 4 * math.sin(now * 2.2), ty + 10)
            self.lines(TASSEL, [(tx, ty - 22), (tx + hw * 1.1, ty - 18), end], 2.6)
            self.ellipse(TASSEL, end[0] - 3.5, end[1] - 2, 7, 12)
        elif kind == "antenna":
            sway = 2.5 * math.sin(now * 1.7)
            tip = (tx + sway, ty - 34)
            self.line(METAL_DARK, (tx, ty + 4), tip, 4)
            glow = 0.6 + 0.4 * math.sin(now * 4) + 0.9 * s.voice_level
            self.circle(mul(acc, 0.3), tip[0], tip[1], 11 + 3 * glow)
            self.circle(mul(acc, 0.55), tip[0], tip[1], 8.5)
            self.circle(acc, tip[0], tip[1], 6)
            self.circle(lighten(acc, 0.7), tip[0] - 2, tip[1] - 2, 2)
        elif kind == "hat":
            felt, band = (40, 40, 52), acc
            self.rrect(felt, tx - hw * 0.62, ty - 38, hw * 1.24, 42, 9)
            self.rrect(lighten(felt, 0.12), tx - hw * 0.62 + 3, ty - 36, 8, 34, 4)
            self.rect_band(band, tx - hw * 0.62, ty - 9, hw * 1.24, 8)
            self.ell_c(felt, tx, ty + 3, hw * 1.2, 9)
            self.ell_c(lighten(felt, 0.15), tx, ty + 1, hw * 1.2, 8, 2)

    def rect_band(self, col: Color, x: float, y: float, w: float, h: float) -> None:
        self._pg.draw.rect(self._surf, col, self.R(x, y, w, h))

    def _glasses(self, geo: dict, now: float) -> None:
        kind, acc = self.style.glasses, self.accent
        if kind == "none":
            return
        lenses = geo["lenses"]
        x0 = min(x - rx for x, _, rx, _ in lenses)
        x1 = max(x + rx for x, _, rx, _ in lenses)
        yc = sum(y for _, y, _, _ in lenses) / len(lenses)
        hmax = max(ry for _, _, _, ry in lenses)
        if kind == "visor":
            top, h = yc - hmax * 0.62, hmax * 1.24
            self.rrect(mul(acc, 0.35), x0 - 2, top - 2, (x1 - x0) + 4, h + 4, h / 2 + 2, 6)
            self.rrect(acc, x0, top, x1 - x0, h, h / 2, 2.6)
            sx = x0 + 8 + ((now * 70) % max(10.0, (x1 - x0) - 22))                     # tarama ışığı
            self.line(lighten(acc, 0.7), (sx, top + 3), (sx - 6, top + h - 3), 3)
            for sx_, d in ((x0, -1), (x1, 1)):
                self.line(acc, (sx_, yc), (sx_ + d * 12, yc - 4), 3)
        elif kind == "round":
            frame = (34, 30, 44)
            for x, y, rx, ry in lenses:
                self.ell_c(frame, x, y, rx, ry, 4.2)
                self.lines((235, 240, 255), arc_points(x, y, rx - 6, ry - 6, 200, 250, 8), 2)
            if len(lenses) == 2:
                (xa, ya, rxa, _), (xb, yb, rxb, _) = lenses[0], lenses[1]
                self.lines(frame, arc_points((xa + rxa + xb - rxb) / 2, ya - 2, (xb - rxb - xa - rxa) / 2 + 1, 6, 190, 350, 8), 3.4)
            self.line(frame, (x0, yc - 2), (x0 - 12, yc - 5), 3.4)
            self.line(frame, (x1, yc - 2), (x1 + 12, yc - 5), 3.4)
        elif kind == "sunglasses":
            frame, glass = (24, 24, 32), (14, 16, 26)
            lx, ly = self._look
            for x, y, rx, ry in lenses:
                self.ell_c(frame, x, y, rx + 1.5, ry + 1.5)
                self.ell_c(glass, x, y, rx - 1, ry - 1)
                self.lines(lerp_color(glass, acc, 0.65), arc_points(x + lx * 0.7, y + ly * 0.5, rx - 6, ry - 6, 195, 255, 8), 2.6)
                self.line(lerp_color(glass, WHITE, 0.4), (x + rx * 0.2 + lx * 0.7, y - ry * 0.55), (x + rx * 0.5 + lx * 0.7, y - ry * 0.25), 2)
            if len(lenses) == 2:
                (xa, ya, rxa, _), (xb, yb, rxb, _) = lenses[0], lenses[1]
                self.line(frame, (xa + rxa, ya - 3), (xb - rxb, yb - 3), 4)
            self.line(frame, (x0, yc - 3), (x0 - 12, yc - 6), 4)
            self.line(frame, (x1, yc - 3), (x1 + 12, yc - 6), 4)

    # ------------------------------------------------------------------ durum katmanları (balonlar vb.)
    def _bubble(self, text: str, col: Color, now: float) -> None:
        x, y = 196, 8 + 2 * math.sin(now * 3)
        self.ellipse(self.pal.deep, x - 2, y - 2, 58, 42)
        self.ellipse(WHITE, x, y, 54, 38)
        self.poly(WHITE, [(x + 8, y + 30), (x + 18, y + 34), (x - 2, y + 48)])
        img = self._big_font.render(text, True, col)
        cx, cy = self.P(x + 27, y + 19)
        self._surf.blit(img, (cx - img.get_width() // 2, cy - img.get_height() // 2))

    def _text_bubble(self, text: str, now: float) -> None:
        """Üstte geniş konuşma balonu (SharedData.bubble_text: kalibrasyon rehberi, geri sayım vb.)."""
        max_w = int(232 * self.k)
        lines: List[str] = []
        cur = ""
        for word in text.split():
            trial = (cur + " " + word).strip()
            if cur and self._text_font.size(trial)[0] > max_w:
                lines.append(cur)
                cur = word
            else:
                cur = trial
        if cur:
            lines.append(cur)
        lines = lines[:3]
        lh = self._text_font.get_linesize()
        w_px = max(self._text_font.size(l)[0] for l in lines) + int(22 * self.k)
        h_px = lh * len(lines) + int(14 * self.k)
        x0 = (self.S - w_px) // 2
        y0 = int((4 + 2 * math.sin(now * 3)) * self.k)
        deep = self.pal.deep
        r = int(14 * self.k)
        bob = self._pg.Rect(x0, y0, w_px, h_px)
        self._pg.draw.rect(self._surf, deep, bob.inflate(int(5 * self.k), int(5 * self.k)), border_radius=r + 2)
        self._pg.draw.rect(self._surf, (250, 252, 255), bob, border_radius=r)
        cx = self.S // 2
        tail = [(cx - int(9 * self.k), y0 + h_px - 1), (cx + int(9 * self.k), y0 + h_px - 1), (cx, y0 + h_px + int(11 * self.k))]
        self._pg.draw.polygon(self._surf, (250, 252, 255), tail)
        for i, line in enumerate(lines):
            img = self._text_font.render(line, True, deep)
            self._surf.blit(img, (cx - img.get_width() // 2, y0 + int(7 * self.k) + i * lh))

    def _thought(self, now: float) -> None:
        x, y = 198, 12
        deep = self.pal.deep
        for dx, dy, r in ((-10, 56, 4), (-2, 46, 6)):
            self.circle(deep, x + dx, y + dy, r + 1.5)
            self.circle(WHITE, x + dx, y + dy, r)
        self.ellipse(deep, x - 2, y - 2, 58, 38)
        self.ellipse(WHITE, x, y, 54, 34)
        for i in range(3):
            phase = (now * 2.5 - i * 0.35) % 1.0
            lift = 4 * max(0.0, math.sin(phase * math.pi))
            self.circle(deep, x + 15 + i * 12, y + 18 - lift, 3.5)

    def _sound_waves(self, level: float, x: float, y: float) -> None:
        for i in range(3):
            r = 14 + i * 9 + 6 * level
            bright = 0.55 + 0.45 * max(level, 0.25) * (1 - i * 0.25)
            self.lines(mul(self.accent, bright), arc_points(x, y, r, r, 140, 220, 8), 3)

    def _zzz(self, now: float) -> None:
        for i in range(3):
            phase = (now * 0.5 + i / 3) % 1.0
            x = 198 + 22 * phase + 4 * math.sin(now * 2 + i)
            y = 52 - 50 * phase
            img = self._small_font.render("z" if i % 2 else "Z", True, (200, 210, 235))
            self._surf.blit(img, self.P(x, y))

    def _sweat(self, now: float) -> None:
        y = 78 + (now * 18) % 14
        drop = (150, 200, 245)
        self.poly(drop, [(186, y - 8), (182, y + 2), (190, y + 2)])
        self.circle(drop, 186, y + 2, 4)

    def _progress_ring(self, prog: float) -> None:
        self.lines(self.accent, arc_points(130, 130, 118, 118, -90, -90 + 360 * max(0.0, min(1.0, prog)), 72), 5)

    # ------------------------------------------------------------------ kare çizimi
    def render(self, s: SharedData, now: float, dt: float, look_vec: Optional[Point] = None):
        """Bir kare çizer. look_vec: göz merkezinden imlece piksel vektörü (None: kendi kendine bakınır)."""
        state = s.avatar_state
        self._surf = self._hi
        self._surf.fill(KEY)
        self._update_motion(s, now, dt, look_vec)

        if state == AvatarState.CALIBRATING:
            self._progress_ring(s.calibration_progress)
        geo = {"orb": self._body_orb, "robot": self._body_robot, "owl": self._body_owl,
               "mascot": self._body_mascot}[self.style.body](s, now)
        self._headwear(geo, now, s)
        self._glasses(geo, now)

        if s.bubble_text:
            self._text_bubble(s.bubble_text, now)
        elif state == AvatarState.THINKING and self.style.body != "orb":
            self._thought(now)
        elif state == AvatarState.THINKING:
            pass
        elif state == AvatarState.PROACTIVE:
            self._bubble("?", (230, 120, 30), now)
        elif state == AvatarState.ERROR:
            self._bubble("!", (220, 50, 50), now)
            self._sweat(now)
        elif state == AvatarState.LISTENING and self.style.body != "orb":
            self._sound_waves(s.mic_level, geo["side_l"] - 14, geo["side_y"])
        elif state == AvatarState.PAUSED:
            self._zzz(now)

        self._pg.transform.smoothscale(self._hi, (self.size, self.size), self._lo)   # süper-örneklemeli küçültme
        return self._lo

    def premultiplied_bgra(self) -> bytes:
        """Son kareyi piksel başına alfalı, önceden-çarpılmış BGRA baytları olarak verir (UpdateLayeredWindow için).

        Şekil/boşluk ayrımı tam çözünürlüklü yüzeyde (KEY olmayan pikseller = şekil) yapılır ve renkle AYNI süzgeçle
        küçültülür; böylece kenar pikseli = kapsama oranı kadar alfa. Siyaha harmanlanmış renk zaten önceden-çarpılmış
        olduğundan açık renkli masaüstünde koyu halka oluşmaz."""
        import numpy as np

        pg = self._pg
        self._hi.set_colorkey(KEY)
        silhouette = pg.mask.from_surface(self._hi).to_surface(setcolor=(255, 255, 255, 255), unsetcolor=(0, 0, 0, 255))
        self._hi.set_colorkey(None)
        pg.transform.smoothscale(silhouette, (self.size, self.size), self._alpha_lo)
        rgb = pg.surfarray.array3d(self._lo).transpose(1, 0, 2)                      # (y, x, RGB)
        alpha = pg.surfarray.array3d(self._alpha_lo)[:, :, 0].T
        out = np.empty((self.size, self.size, 4), dtype=np.uint8)
        out[..., 0], out[..., 1], out[..., 2] = rgb[..., 2], rgb[..., 1], rgb[..., 0]
        alpha = np.where(alpha >= 248, 255, alpha).astype(np.uint8)                   # süzgeç yuvarlaması: iç kısım tam opak
        out[..., 3] = np.maximum(alpha, rgb.max(axis=2))                              # önceden-çarpılmış: renk <= alfa
        return out.tobytes()


# --------------------------------------------------------------------------- pencere
class Avatar:
    def __init__(self, cfg: Config, shared: SharedState, bus: EventBus) -> None:
        self.cfg = cfg
        self.shared = shared
        self.bus = bus
        self.size = cfg.avatar.size
        self.k = self.size / AvatarRenderer.BASE
        self.tools = WindowTools()
        self._pg = None
        self._screen = None
        self.renderer: Optional[AvatarRenderer] = None
        self._look_target: Optional[Tuple[int, int]] = None   # ekran koordinatında imleç
        self._win_pos: Optional[Tuple[int, int]] = None
        self._presenter: Optional[LayeredPresenter] = None    # piksel başına alfa açıksa

    def _init_window(self) -> bool:
        try:
            import pygame

            self._pg = pygame
            pygame.init()
            pygame.display.init()
            area = _win_work_area()
            if area:
                _, _, right, bottom = area
            else:
                info = pygame.display.Info()
                right, bottom = info.current_w, info.current_h - 40
            m = self.cfg.avatar.margin
            os.environ["SDL_VIDEO_WINDOW_POS"] = f"{max(0, right - self.size - m)},{max(0, bottom - self.size - m)}"
            self._screen = pygame.display.set_mode((self.size, self.size), pygame.NOFRAME)
            pygame.display.set_caption("Hoca")
            self.renderer = AvatarRenderer(pygame, self.size, AvatarStyle.from_cfg(self.cfg.avatar), self.cfg.avatar.ssaa)
            self.tools.attach(pygame)
            self._setup_transparency()
            return True
        except Exception as exc:
            log.error("Avatar penceresi açılamadı (%s). Uygulama avatarsız çalışacak.", exc)
            return False

    def _setup_transparency(self) -> None:
        """Önce piksel başına alfa (temiz kenar); olmazsa ya da kapalıysa renk anahtarı."""
        if self.cfg.avatar.per_pixel_alpha and IS_WIN and self.tools.hwnd:
            try:
                self.tools.make_transparent_topmost(color_key=False)
                presenter = LayeredPresenter(self.tools.hwnd, self.size)
                if presenter.present(self.renderer.premultiplied_bgra()):
                    self._presenter = presenter
                    log.info("Avatar: piksel başına alfa (UpdateLayeredWindow) etkin.")
                    return
                presenter.close()
            except Exception as exc:
                log.info("Piksel başına alfa kullanılamadı (%s); renk anahtarına dönülüyor.", exc)
        self.tools.make_transparent_topmost()

    def _fallback_to_color_key(self) -> None:
        log.warning("UpdateLayeredWindow başarısız; renk anahtarı yöntemine dönüldü.")
        if self._presenter is not None:
            self._presenter.close()
            self._presenter = None
        self.tools.make_transparent_topmost()

    def _look_vector(self) -> Optional[Point]:
        if self._look_target is None or self._win_pos is None:
            return None
        return (self._look_target[0] - (self._win_pos[0] + 130 * self.k),
                self._look_target[1] - (self._win_pos[1] + 122 * self.k))

    def run(self, stop_event: threading.Event) -> None:
        hot_q = self.bus.subscribe("avatar", HotkeyEvent)
        if not self._init_window():
            while not stop_event.wait(0.25):      # avatarsız: yalnızca kapanış sinyalini bekle
                self._poll_quit(hot_q, stop_event)
            return
        pg = self._pg
        clock = pg.time.Clock()
        dragging, grab = False, (0, 0)
        last = time.monotonic()
        last_top = 0.0
        try:
            while not stop_event.is_set():
                clock.tick(self.cfg.avatar.fps)
                now = time.monotonic()
                dt, last = now - last, now
                for event in pg.event.get():
                    if event.type == pg.QUIT:
                        stop_event.set()
                    elif event.type == pg.MOUSEBUTTONDOWN and event.button == 1:
                        dragging, grab = True, event.pos
                    elif event.type == pg.MOUSEBUTTONUP and event.button == 1:
                        dragging = False
                    elif event.type == pg.MOUSEMOTION and dragging:
                        pos = self.tools.get_pos()
                        if pos:
                            self.tools.set_pos(pos[0] + event.pos[0] - grab[0], pos[1] + event.pos[1] - grab[1])
                self._poll_quit(hot_q, stop_event)
                pos = self.tools.get_pos()
                self._win_pos = pos
                self._look_target = self.tools.cursor_pos()
                frame = self.renderer.render(self.shared.snapshot(), now, dt, self._look_vector())
                if self._presenter is not None:
                    if not self._presenter.present(self.renderer.premultiplied_bgra()):
                        self._fallback_to_color_key()
                if self._presenter is None:
                    self._screen.blit(frame, (0, 0))
                    pg.display.flip()
                if pos:
                    self.shared.update(avatar_rect=(pos[0], pos[1], self.size, self.size))
                if now - last_top > 2.0:        # tam ekran uygulamaları üstüne çıkmasın
                    last_top = now
                    self.tools.keep_on_top()
        finally:
            if self._presenter is not None:
                self._presenter.close()
            pg.quit()

    @staticmethod
    def _poll_quit(q, stop_event: threading.Event) -> None:
        import queue

        try:
            while True:
                ev = q.get_nowait()
                if isinstance(ev, HotkeyEvent) and ev.name == "quit":
                    stop_event.set()
        except queue.Empty:
            pass


def render_matrix_test() -> None:
    """Pencere açmadan tüm gövde/gözlük/başlık/tema/durum bileşimlerinin hatasız çizildiğini doğrular."""
    import pygame

    pygame.font.init()
    shared = SharedState(Mode.STREET)
    snap = shared.snapshot()
    snap.voice_level, snap.mic_level, snap.calibration_progress = 0.6, 0.5, 0.5
    snap.bubble_text = "Yüz taranıyor: 5... 4... 3..."
    AvatarRenderer(pygame, 120, AvatarStyle(), 2).render(snap, 1.0, 0.016)       # metin balonu
    snap.bubble_text = ""
    for body in AVATAR_BODIES:
        for glasses in AVATAR_GLASSES:
            for headwear in AVATAR_HEADWEAR:
                r = AvatarRenderer(pygame, 120, AvatarStyle(body, glasses, headwear, "emerald"), 2)
                for st in AvatarState:
                    snap.avatar_state = st
                    out = r.render(snap, 1.0, 0.016, (40.0, -20.0))
                    assert out.get_size() == (120, 120)
    r = AvatarRenderer(pygame, 120, AvatarStyle("owl", "round", "cap", "emerald"), 3)     # piksel başına alfa verisi
    snap.avatar_state = AvatarState.IDLE
    r.render(snap, 1.0, 0.016)
    buf = r.premultiplied_bgra()
    import numpy as np

    px = np.frombuffer(buf, dtype=np.uint8).reshape(120, 120, 4)
    assert len(buf) == 120 * 120 * 4 and px[0, 0, 3] == 0 and px[0, 0, :3].sum() == 0       # köşe tamamen saydam
    assert px[80, 60, 3] == 255                                                              # gövde içi opak
    assert (px[..., :3].max(axis=2) <= px[..., 3]).all()                                     # önceden-çarpılmış geçerli
    edge = (px[..., 3] > 0) & (px[..., 3] < 255)
    assert edge.sum() > 100                                                                  # yumuşak (kısmi alfalı) kenar var
    for theme in AVATAR_THEMES:                                       # her temada bir kare
        AvatarRenderer(pygame, 120, AvatarStyle("orb", "visor", "antenna", theme), 3).render(snap, 1.0, 0.016)


if __name__ == "__main__":
    # Saf fonksiyon testleri
    assert lerp_color((0, 0, 0), (100, 200, 50), 0.5) == (50, 100, 25)
    assert mul((200, 100, 10), 2.0) == (255, 200, 20)
    assert proactive_envelope(0.3) > proactive_envelope(0.0) and proactive_envelope(5.0) == 0.55
    assert look_offset(0, 0, 6) == (0.0, 0.0)
    _ox, _oy = look_offset(1000, 0, 6)
    assert abs(_ox - 6) < 1e-9 and _oy == 0
    assert len(ellipse_points(0, 0, 10, 5, 30, 12)) == 12
    assert AvatarStyle("x", "y", "z", "w").valid() == AvatarStyle()
    assert set(BODY_LABELS) == set(AVATAR_BODIES) and set(GLASSES_LABELS) == set(AVATAR_GLASSES)
    assert set(HEADWEAR_LABELS) == set(AVATAR_HEADWEAR) and set(THEME_LABELS) == set(AVATAR_THEMES) == set(THEMES)
    render_matrix_test()
    print("avatar çizim matrisi testi geçti.")
    if "--no-window" in sys.argv:
        sys.exit(0)

    from config import load_config

    cfg = load_config()
    shared, bus, stop = SharedState(Mode.STREET), EventBus(), threading.Event()
    avatar = Avatar(cfg, shared, bus)

    def cycle() -> None:
        for st in AvatarState:
            shared.set_state(st)
            shared.update(last_event=st.value.lower(), calibration_progress=0.6, mic_level=0.5)
            t_end = time.monotonic() + 2.0
            while time.monotonic() < t_end:          # konuşurken ses seviyesi dalgalansın
                shared.update(voice_level=abs(math.sin(time.monotonic() * 9)) * 0.8)
                if stop.wait(0.05):
                    return
        stop.set()

    threading.Thread(target=cycle, daemon=True).start()
    avatar.run(stop)
    print("avatar testi tamamlandı (pencere sorunsuz açılıp kapandıysa başarılıdır).")
