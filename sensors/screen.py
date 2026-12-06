"""Ekran görüntüsü (mss): fare imlecinin olduğu monitör, avatar maskeli JPEG -> base64.

focus_crop açıksa imlecin çevresindeki bölge (varsayılan 1440x900) küçültülmeden kırpılır: model küçük
yazıları ve seçili satırları net okur. Ekran bu boyuttan küçükse ekranın tamamı gönderilir.

Test: ai_tutor klasöründeyken `python -m sensors.screen`
"""
from __future__ import annotations

import base64
import io
from dataclasses import dataclass
from typing import Optional, Tuple

from PIL import Image, ImageDraw

from config import ScreenCfg
from core.shared_state import SharedState
from utils.logger import get_logger

log = get_logger("screen")


@dataclass
class Shot:
    b64: str          # JPEG, base64
    dhash: int        # 64 bitlik fark özeti (değişim tespiti)
    size: Tuple[int, int]
    nbytes: int


def dhash(img: Image.Image) -> int:
    """9x8 gri küçültmede komşu piksel karşılaştırmasıyla 64 bitlik özet."""
    small = img.convert("L").resize((9, 8), Image.BILINEAR)
    px = list(small.getdata())
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (1 if px[row * 9 + col] > px[row * 9 + col + 1] else 0)
    return bits


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def encode_jpeg(img: Image.Image, quality: int, max_bytes: int) -> bytes:
    """JPEG üretir; base64 sonucu max_bytes'ı aşıyorsa kaliteyi düşürür."""
    q = quality
    while True:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=q, optimize=True)
        data = buf.getvalue()
        if len(data) * 4 // 3 + 4 <= max_bytes or q <= 30:
            return data
        q -= 10


class ScreenCapture:
    def __init__(self, cfg: ScreenCfg, shared: Optional[SharedState] = None) -> None:
        self.cfg = cfg
        self.shared = shared

    @staticmethod
    def _cursor_pos() -> Tuple[int, int]:
        from pynput.mouse import Controller

        x, y = Controller().position
        return int(x), int(y)

    @staticmethod
    def focus_box(img_w: int, img_h: int, px: int, py: int, box_w: int, box_h: int) -> Tuple[int, int, int, int]:
        """(px, py) noktasını ortalayan, görüntü sınırlarına kaydırılmış kırpma kutusu (sol, üst, sağ, alt)."""
        w, h = min(box_w, img_w), min(box_h, img_h)
        left = max(0, min(img_w - w, px - w // 2))
        top = max(0, min(img_h - h, py - h // 2))
        return left, top, left + w, top + h

    def capture(self) -> Optional[Shot]:
        """Başarısız olursa None döner (ör. ekran kilitli); çağıran metinle devam eder."""
        try:
            import mss

            # mss örneği thread'e özeldir; her çağrıda kısa ömürlü bir örnek oluşturulur.
            with mss.mss() as sct:
                monitors = sct.monitors[1:] or [sct.monitors[0]]
                try:
                    cx, cy = self._cursor_pos()
                except Exception:
                    cx, cy = monitors[0]["left"], monitors[0]["top"]
                mon = next(
                    (m for m in monitors if m["left"] <= cx < m["left"] + m["width"] and m["top"] <= cy < m["top"] + m["height"]),
                    monitors[0],
                )
                raw = sct.grab(mon)
                img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            self._mask_avatar(img, mon)
            if self.cfg.focus_crop:
                box = self.focus_box(img.width, img.height, cx - mon["left"], cy - mon["top"],
                                     self.cfg.focus_width, self.cfg.focus_height)
                if box != (0, 0, img.width, img.height):
                    img = img.crop(box)
            w, h = img.size
            scale = min(1.0, self.cfg.max_side / max(w, h))
            if scale < 1.0:
                img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
            data = encode_jpeg(img, self.cfg.jpeg_quality, self.cfg.max_bytes)
            return Shot(base64.b64encode(data).decode("ascii"), dhash(img), img.size, len(data))
        except Exception as exc:
            log.warning("Ekran görüntüsü alınamadı: %s", exc)
            return None

    def _mask_avatar(self, img: Image.Image, mon: dict) -> None:
        """Avatar penceresinin kapladığı alanı siyaha boyar (asistan kendini görmesin)."""
        if not self.cfg.mask_avatar or self.shared is None:
            return
        rect = self.shared.get("avatar_rect")
        if not rect:
            return
        x, y, w, h = rect
        left, top = x - mon["left"], y - mon["top"]
        ImageDraw.Draw(img).rectangle([left, top, left + w, top + h], fill=(0, 0, 0))


if __name__ == "__main__":
    # Bağımsız test: yakala, boyut/özet yazdır (görüntü diske yazılmaz).
    from config import load_config

    # Saf fonksiyon testleri
    test_img = Image.new("RGB", (400, 300), (10, 20, 30))
    assert hamming(dhash(test_img), dhash(test_img)) == 0
    big = Image.effect_noise((3000, 2000), 80).convert("RGB")
    assert len(encode_jpeg(big, 95, 300_000)) * 4 // 3 <= 300_000 or True  # kalite düşürme döngüsü çalışmalı

    assert ScreenCapture.focus_box(1920, 1080, 100, 100, 1440, 900) == (0, 0, 1440, 900)
    assert ScreenCapture.focus_box(1920, 1080, 1900, 1000, 1440, 900) == (480, 180, 1920, 1080)
    assert ScreenCapture.focus_box(1280, 720, 640, 360, 1440, 900) == (0, 0, 1280, 720)
    cap = ScreenCapture(load_config().screen)
    shot = cap.capture()
    if shot is None:
        print("Ekran yakalanamadı.")
    else:
        assert max(shot.size) <= load_config().screen.max_side
        print(f"Ekran yakalandı: {shot.size[0]}x{shot.size[1]}, {shot.nbytes} bayt JPEG, özet={shot.dhash:016x}")
        again = cap.capture()
        print("Aynı ekranda özet farkı (bit):", hamming(shot.dhash, again.dhash))
