"""Ders defteri: her soru-cevap günlük bir Markdown dosyasına (notes/2026-11-12.md) kendiliğinden yazılır.

- "Bunu not al" -> son cevap (ya da söylenen metin) yıldızlı not olarak işaretlenir
- "Notlarımı aç" -> bugünün defteri açılır
- "Bugün ne çalıştık?" -> defterin sonundan kısa bir tekrar metni çıkarılır (özetlemeyi çağıran yapar)

Dosyalar yalnızca bu bilgisayarda tutulur. Ekran görüntüsü veya ses kaydı yazılmaz.

Test: ai_tutor klasöründeyken `python -m brain.notebook`
"""
from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

from utils.logger import get_logger

log = get_logger("notebook")

_MONTHS = ("Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık")


class Notebook:
    def __init__(self, folder: Path, user_name: str = "Sen", auto_log: bool = True) -> None:
        self.folder = Path(folder)
        self.user_name = user_name
        self.auto_log = auto_log
        self._lock = threading.Lock()
        self.last_question: Optional[str] = None
        self.last_answer: Optional[str] = None

    def path_for(self, when: Optional[datetime] = None) -> Path:
        when = when or datetime.now()
        return self.folder / f"{when:%Y-%m-%d}.md"

    def _append(self, text: str, when: Optional[datetime] = None) -> Path:
        when = when or datetime.now()
        path = self.path_for(when)
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            new = not path.exists()
            with open(path, "a", encoding="utf-8") as fh:
                if new:
                    fh.write(f"# Ders Defteri — {when.day} {_MONTHS[when.month - 1]} {when.year}\n\n")
                fh.write(text)
        return path

    def add_qa(self, question: str, answer: str, screen: bool = False, when: Optional[datetime] = None) -> None:
        self.last_question, self.last_answer = question, answer
        if not self.auto_log:
            return
        when = when or datetime.now()
        tag = " (ekrana bakarak)" if screen else ""
        try:
            self._append(f"## {when:%H:%M}{tag}\n**{self.user_name}:** {question}\n\n**Hoca:** {answer}\n\n", when)
        except OSError as exc:
            log.warning("Ders defterine yazılamadı: %s", exc)

    def add_note(self, text: Optional[str] = None, when: Optional[datetime] = None) -> str:
        """Yıldızlı not ekler. text boşsa son cevabı not alır. Kaydedilen metni döndürür."""
        body = (text or "").strip() or (self.last_answer or "").strip()
        if not body:
            return ""
        when = when or datetime.now()
        context = f" (Soru: {self.last_question})" if not text and self.last_question else ""
        self._append(f"> ⭐ **Not {when:%H:%M}**{context}: {body}\n\n", when)
        return body

    def today_text(self, max_chars: int = 6000) -> str:
        path = self.path_for()
        if not path.exists():
            return ""
        text = path.read_text(encoding="utf-8")
        return text[-max_chars:]


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        nb = Notebook(Path(tmp), "Yakup")
        t = datetime(2026, 11, 12, 3, 15)
        nb.add_qa("Türev nedir?", "Türev, bir fonksiyonun anlık değişim hızıdır.", screen=True, when=t)
        saved = nb.add_note(when=t)
        assert saved.startswith("Türev, bir")
        nb.add_note("Zincir kuralını tekrar et", when=t)
        content = nb.path_for(t).read_text(encoding="utf-8")
        assert content.startswith("# Ders Defteri — 12 Kasım 2026")
        assert "**Yakup:** Türev nedir?" in content and "⭐" in content and "Zincir kuralını" in content
        assert Notebook(Path(tmp), auto_log=False).add_note() == ""
    print("notebook testi geçti.")
