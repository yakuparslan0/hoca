"""Günlük kaydı: dönen dosya (logs/tutor.log) + konsol. API anahtarı, ses ve ekran görüntüsü ASLA loglanmaz.

Test: ai_tutor klasöründeyken `python -m utils.logger`
"""
from __future__ import annotations

import logging
import re
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

_SECRET_PATTERNS = [
    (re.compile(r"gsk_[A-Za-z0-9]{6,}"), "gsk_****"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]+"), "Bearer ****"),
    (re.compile(r"data:image/[a-z]+;base64,[A-Za-z0-9+/=]{20,}"), "data:image/...;base64,<gizlendi>"),
]


def mask_key(key: str) -> str:
    """Anahtarın yalnızca son 4 karakterini gösterir."""
    return "…" + key[-4:] if key else "…????"


class SecretFilter(logging.Filter):
    """Yanlışlıkla loga sızabilecek anahtar/görüntü verilerini temizleyen son savunma hattı."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        for pattern, repl in _SECRET_PATTERNS:
            msg = pattern.sub(repl, msg)
        record.msg = msg
        record.args = ()
        return True


def setup_logging(log_dir: Path, level: str = "INFO") -> None:
    """Kök 'tutor' logger'ını kurar. Tekrar çağrılırsa eski işleyicileri temizler."""
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger("tutor")
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    for h in list(root.handlers):
        root.removeHandler(h)
    fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)s | %(message)s", "%H:%M:%S")
    file_handler = RotatingFileHandler(log_dir / "tutor.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    console = logging.StreamHandler(sys.stderr)
    for handler in (file_handler, console):
        handler.setFormatter(fmt)
        handler.addFilter(SecretFilter())
        root.addHandler(handler)
    root.propagate = False
    # Üçüncü parti kütüphanelerin gürültüsünü kıs (httpx URL'lerini INFO'da basar).
    for noisy in ("httpx", "httpcore", "urllib3", "asyncio", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"tutor.{name}")


if __name__ == "__main__":
    import tempfile

    assert mask_key("gsk_abcdefgh1234") == "…1234"
    with tempfile.TemporaryDirectory() as tmp:
        setup_logging(Path(tmp), "DEBUG")
        log = get_logger("test")
        log.info("Anahtar gsk_SECRETSECRET1234 ve Bearer abc.def gizlenmeli")
        for h in logging.getLogger("tutor").handlers:
            h.flush()
            h.close()
        logging.getLogger("tutor").handlers.clear()
        content = (Path(tmp) / "tutor.log").read_text(encoding="utf-8")
        assert "SECRETSECRET" not in content and "abc.def" not in content, content
    print("logger testi geçti.")
