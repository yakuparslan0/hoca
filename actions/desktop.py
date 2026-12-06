"""Bilgisayar eylemleri: uygulama/pencere/klasör/dosya/web, kısayol tuşları, yazı yazma, medya ve ses,
kaydırma, ekran kilidi, hatırlatıcılar ve ders defteri.

Güvenlik ilkeleri:
  - Model yalnızca burada tanımlı eylemleri çağırabilir; serbest komut (shell) çalıştırma YOK, dosya silme YOK.
  - Yalnızca geri alınması zor işlemler önce sesli onay ister: program/betik çalıştırma, Delete tuşu,
    terminale yazı yazma / terminalde Enter. Pencere kapatma onay istemez (kaydedilmemiş iş varsa
    uygulamanın kendisi sorar).
  - Her eylem logs/tutor.log dosyasına kısa bir satırla yazılır.

Test: ai_tutor klasöründeyken `python -m actions.desktop` (hiçbir şeyi değiştirmez; pencere/uygulama listeler)
"""
from __future__ import annotations

import re
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Callable, List, Optional
from urllib.parse import quote_plus

from actions import windows_api as wa
from actions.registry import ActionError, ActionRegistry, ActionSpec
from actions.reminders import Reminders
from brain.notebook import Notebook
from brain.text_utils import normalize_tr
from utils.logger import get_logger

log = get_logger("desktop")

# --------------------------------------------------------------------------- tuş adları
_KEY_ALIASES = {
    "control": "ctrl", "kontrol": "ctrl", "ctl": "ctrl", "windows": "cmd", "win": "cmd", "super": "cmd",
    "return": "enter", "giriş": "enter", "escape": "esc", "boşluk": "space", "spacebar": "space",
    "sil": "delete", "del": "delete", "geri": "backspace", "pgup": "page_up", "pageup": "page_up",
    "pgdn": "page_down", "pagedown": "page_down", "yukarı": "up", "aşağı": "down", "sol": "left", "sağ": "right",
    "alt gr": "alt_gr", "sekme": "tab",
}
_SPECIAL_KEYS = {"ctrl", "alt", "shift", "cmd", "enter", "tab", "esc", "space", "backspace", "delete", "up", "down",
                 "left", "right", "home", "end", "page_up", "page_down", "insert", "caps_lock", "print_screen",
                 "alt_gr"} | {f"f{i}" for i in range(1, 13)}
_TERMINAL_HINTS = ("cmd", "powershell", "pwsh", "windowsterminal", "wt", "terminal", "komut istemi", "bash", "conhost")
_BROWSERS = wa.BROWSER_EXES
# Sayfa içi Ctrl+F aramasının güvenle çalıştığı Electron/WebView uygulamaları (editörler hariç: orada Enter metin ekler)
_WEB_SURFACE_EXES = _BROWSERS | {"claude", "notion", "teams", "ms-teams", "whatsapp", "msedgewebview2"}
_VISUAL_RE = re.compile(r"\b(simge\w*|ikon\w*|logo\w*|resim\w*|görsel\w*|yazısız|sağ üst\w*|sol üst\w*|sağ alt\w*|sol alt\w*|"
                        r"köşedeki|yuvarlak|kırmızı|mavi|yeşil|dişli|hoparlör\w*|büyüteç\w*|üç nokta\w*)\b")

# Sistem geneli hedefler: ad parçası -> (adres/komut, izin kategorisi, onay sorusundaki ifade, sonuç cümlesi)
SYSTEM_TARGETS = {
    "windows güncelleme": ("ms-settings:windowsupdate", "ayarlar", "güncellemeleri kontrol etmemi", "Güncelleme ayarlarını açtım."),
    "güncelleme": ("ms-settings:windowsupdate", "ayarlar", "güncellemeleri kontrol etmemi", "Güncelleme ayarlarını açtım."),
    "wifi": ("ms-settings:network-wifi", "ayarlar", "Wi-Fi ayarlarını açmamı", "Wi-Fi ayarlarını açtım."),
    "wi fi": ("ms-settings:network-wifi", "ayarlar", "Wi-Fi ayarlarını açmamı", "Wi-Fi ayarlarını açtım."),
    "wi-fi": ("ms-settings:network-wifi", "ayarlar", "Wi-Fi ayarlarını açmamı", "Wi-Fi ayarlarını açtım."),
    "bluetooth": ("ms-settings:bluetooth", "ayarlar", "Bluetooth ayarlarını açmamı", "Bluetooth ayarlarını açtım."),
    "ekran ayar": ("ms-settings:display", "ayarlar", "ekran ayarlarını açmamı", "Ekran ayarlarını açtım."),
    "ses ayar": ("ms-settings:sound", "ayarlar", "ses ayarlarını açmamı", "Ses ayarlarını açtım."),
    "uygulamalar ve özellik": ("ms-settings:appsfeatures", "ayarlar", "uygulama ayarlarını açmamı", "Uygulama ayarlarını açtım."),
    "depolama": ("ms-settings:storagesense", "ayarlar", "depolama ayarlarını açmamı", "Depolama ayarlarını açtım."),
    "pil ayar": ("ms-settings:batterysaver", "ayarlar", "pil ayarlarını açmamı", "Pil ayarlarını açtım."),
    "bilgisayar ayar": ("ms-settings:", "ayarlar", "ayarları açmamı", "Ayarları açtım."),
    "windows ayar": ("ms-settings:", "ayarlar", "ayarları açmamı", "Ayarları açtım."),
    "outlook takvim": ("outlookcal:", "takvim", "takvimi açmamı", "Takvimi açtım."),
    "windows takvim": ("outlookcal:", "takvim", "takvimi açmamı", "Takvimi açtım."),
    "görev yönetici": ("taskmgr", "sistem", "Görev Yöneticisi'ni açmamı", "Görev Yöneticisi açıldı."),
    "aygıt yönetici": ("devmgmt.msc", "sistem", "Aygıt Yöneticisi'ni açmamı", "Aygıt Yöneticisi açıldı."),
}
_CONSENT_QUESTIONS = {
    "ayarlar": "Bilgisayar ayarlarına erişip {phrase} onaylıyor musun?",
    "takvim": "Takvim uygulamana erişip {phrase} onaylıyor musun?",
    "sistem": "Sistem araçlarına erişip {phrase} onaylıyor musun?",
    "dosya_sistemi": "Bilgisayarındaki {phrase} konumuna erişmemi onaylıyor musun?",
}
_ABS_PATH_RE = re.compile(r"^(?:[a-zA-Z]:[\\/]|\\\\)")
_EXEC_SUFFIXES = {".exe", ".bat", ".cmd", ".ps1", ".vbs", ".msi", ".js", ".jse", ".scr", ".com", ".reg", ".hta", ".wsf"}

SITES = {
    "youtube": "https://www.youtube.com", "google": "https://www.google.com", "gmail": "https://mail.google.com",
    "github": "https://github.com", "wikipedia": "https://tr.wikipedia.org", "vikipedi": "https://tr.wikipedia.org",
    "chatgpt": "https://chatgpt.com", "claude": "https://claude.ai", "drive": "https://drive.google.com",
    "google drive": "https://drive.google.com", "çeviri": "https://translate.google.com",
    "google çeviri": "https://translate.google.com", "whatsapp": "https://web.whatsapp.com",
    "eba": "https://www.eba.gov.tr", "khan academy": "https://tr.khanacademy.org", "stackoverflow": "https://stackoverflow.com",
    "groq": "https://console.groq.com", "haritalar": "https://maps.google.com", "netflix": "https://www.netflix.com",
    "notebooklm": "https://notebooklm.google.com", "notebook lm": "https://notebooklm.google.com",
    "youtube music": "https://music.youtube.com", "spotify": "https://open.spotify.com",
    "google classroom": "https://classroom.google.com", "classroom": "https://classroom.google.com",
    "gemini": "https://gemini.google.com", "instagram": "https://www.instagram.com", "twitter": "https://x.com",
    "linkedin": "https://www.linkedin.com", "canva": "https://www.canva.com", "takvim": "https://calendar.google.com",
    "google takvim": "https://calendar.google.com", "google dokümanlar": "https://docs.google.com",
}
_APP_FIRST = {"spotify", "whatsapp", "claude", "netflix", "canva"}     # kuruluysa site yerine uygulama açılır
_BROWSER_WORDS = ("chrome", "edge", "firefox", "tarayıcı", "brave", "opera", "browser", "pencere")


def parse_keys(combo: str) -> List[str]:
    """'Ctrl + Shift + T' -> ['ctrl', 'shift', 't'] (bilinmeyen tuşta ActionError)."""
    parts = [p.strip().lower() for p in combo.replace(" ve ", "+").replace(",", "+").split("+") if p.strip()]
    out = []
    for p in parts:
        p = _KEY_ALIASES.get(p, p).replace(" ", "_")
        if p in _SPECIAL_KEYS or len(p) == 1:
            out.append(p)
        else:
            raise ActionError(f"'{p}' tuşunu tanımadım.")
    if not out:
        raise ActionError("Hangi tuşlara basacağımı anlamadım.")
    return out


def is_terminal(win: Optional[wa.WindowInfo]) -> bool:
    if win is None:
        return False
    text = f"{win.exe} {win.title}".lower()
    return any(h in text for h in _TERMINAL_HINTS)


class KeyBackend:
    """pynput ile klavye/fare benzetimi (tembel yükleme: test ortamında pynput gerekmez)."""

    def _kb(self):
        from pynput.keyboard import Controller, Key

        return Controller(), Key

    def _key(self, Key, name: str):
        return getattr(Key, name) if len(name) > 1 else name

    def combo(self, keys: List[str]) -> None:
        kb, Key = self._kb()
        objs = [self._key(Key, k) for k in keys]
        for o in objs[:-1]:
            kb.press(o)
        try:
            kb.press(objs[-1])
            kb.release(objs[-1])
        finally:
            for o in reversed(objs[:-1]):
                kb.release(o)

    def tap(self, name: str, times: int = 1) -> None:
        kb, Key = self._kb()
        key = getattr(Key, name)
        for _ in range(max(1, times)):
            kb.press(key)
            kb.release(key)

    def type(self, text: str) -> None:
        kb, _ = self._kb()
        kb.type(text)

    def scroll(self, clicks: int) -> None:
        from pynput.mouse import Controller

        Controller().scroll(0, clicks)


class DesktopActions:
    def __init__(self, notebook: Notebook, reminders: Reminders, project_dir: Path,
                 summarize_today: Callable[[str], str], keys: Optional[KeyBackend] = None, system=wa,
                 locate: Optional[Callable[[str, str, tuple], Optional[tuple]]] = None) -> None:
        self.nb = notebook
        self.reminders = reminders
        self.project_dir = Path(project_dir)
        self.summarize_today = summarize_today
        self.keys = keys or KeyBackend()
        self.sys = system
        self.launch_wait = 5.0          # uygulama penceresinin gelmesi için en fazla bekleme (sn)
        self._browser_until = 0.0       # kullanıcı az önce bir tarayıcı açtırdıysa, siteler o tarayıcıda açılır
        self.locate = locate            # kademe 3: (b64_jpeg, tarif, (genişlik, yükseklik)) -> (x, y) piksel | None
        self._granted: set = set()      # bu oturumda onaylanan sistem alanları (ayarlar, takvim, sistem, dosya_sistemi)
        self._last_good: Optional[wa.WindowInfo] = None     # en son görülen gerçek (Hoca'nın kendisi olmayan) ön plan penceresi

    def _need_windows(self) -> None:
        if not self.sys.IS_WIN:
            raise ActionError("Bu işlem şimdilik yalnızca Windows'ta çalışıyor.")

    @staticmethod
    def _is_self(win) -> bool:
        """Hoca'nın kendi avatar penceresi mi? (Avatara tıklanınca odak ona geçer; tuş/yazı oraya gitmemeli.)"""
        return win is not None and win.title.strip().lower() in wa.OWN_WINDOW_TITLES and win.exe.startswith("python")

    def _ensure_focus(self, window: str = ""):
        """Eylemden hemen önce hedef pencerenin GERÇEKTEN odakta olduğunu doğrular; değilse öne getirir (en çok 3 deneme).

        window verilmişse hedef odur. Verilmemişse hedef ön plandaki penceredir; ön plan Hoca'nın kendisi ya da
        belirsizse son bilinen gerçek pencere öne getirilir. Doğrulanan pencereyi döndürür (hiç hedef yoksa None).
        Odak sağlanamazsa ActionError verir: tuş/yazı yanlış pencereye gitmesin."""
        if not self.sys.IS_WIN:
            return None
        if window:
            target = self.sys.find_window(window)
            if target is None:
                raise ActionError(f"Açık pencereler arasında {window} yok.")
        else:
            fg = self.sys.foreground_window()
            if fg is not None and not self._is_self(fg):
                self._last_good = fg
                return fg
            target = self._last_good
            if target is None or not self._window_open(target.hwnd):
                return None
        for attempt in range(4):
            fg = self.sys.foreground_window()
            if fg is not None and fg.hwnd == target.hwnd:
                self._last_good = fg
                return fg
            if attempt < 3:
                self.sys.focus_window(target.hwnd)
                time.sleep(0.3)
        raise ActionError(f"{_short(target.title)} penceresini öne getiremedim.")

    def _focus(self, window: str) -> None:
        self._ensure_focus(window)

    def _resolve_window(self, name: str):
        """Pencere adı -> pencere. 'tarayıcı' gibi genel adlar ön plandaki (yoksa herhangi bir) tarayıcıya çözülür."""
        if not name:
            return self._ensure_focus() or self.sys.foreground_window()
        if re.fullmatch(r"(?:tarayıcı\w*|browser\w*)", normalize_tr(name)):
            fg = self.sys.foreground_window()
            if fg is not None and fg.exe in _BROWSERS:
                return fg
            return next((w for w in self.sys.list_windows() if w.exe in _BROWSERS), None)
        return self.sys.find_window(name)

    def _window_open(self, hwnd: int) -> bool:
        return any(w.hwnd == hwnd for w in self.sys.list_windows())

    # ---- uygulamalar ve pencereler
    def open_app(self, name: str) -> str:
        self._need_windows()
        win = self.sys.find_window(name)
        found = self.sys.resolve_app(name)
        if found is None:
            if win is not None:                          # kurulu kısayol yok ama açık penceresi var: ona geç
                self.sys.focus_window(win.hwnd)
                return f"{name} zaten açıktı, ona geçtim."
            raise ActionError(f"{name} adında bir uygulama bulamadım.")
        label, target = found
        running = self._running_window(name, label)
        if running is not None:                          # zaten açık: ikinci kopya açma, öne getir
            self.sys.focus_window(running.hwnd)
            time.sleep(0.3)
            if running.exe in _BROWSERS:
                self._note_browser(running.exe)
            return f"{label} zaten açıktı, öne getirdim."
        before = {w.hwnd for w in self.sys.list_windows()}
        self.sys.launch(target)
        deadline = time.monotonic() + self.launch_wait
        while time.monotonic() < deadline:               # penceresi gelene kadar bekle: sonraki adım hazır olsun
            time.sleep(0.3)
            new = [w for w in self.sys.list_windows() if w.hwnd not in before]
            if new:
                time.sleep(0.5)
                if any(w.exe in _BROWSERS for w in new):
                    self._note_browser(new[0].exe)
                return f"{label} açıldı."
        return f"{label} açılıyor."

    def _open_url(self, url: str) -> None:
        """Kullanıcı az önce bir tarayıcıyı öne getirdiyse adres ONUN yeni sekmesinde açılır; yoksa varsayılan tarayıcı."""
        try:
            fg = self.sys.foreground_window() if self.sys.IS_WIN else None
        except Exception:
            fg = None
        if fg is not None and fg.exe in _BROWSERS and time.monotonic() < self._browser_until:
            self.keys.combo(["ctrl", "t"])
            time.sleep(0.5)
            self.keys.type(url)
            time.sleep(0.15)
            self.keys.combo(["enter"])
            return
        webbrowser.open(url)

    def _note_browser(self, hwnd_or_exe) -> None:
        self._browser_until = time.monotonic() + 90.0

    def _running_window(self, name: str, label: str):
        """Uygulamanın açık penceresi (başlığı uygulama adıyla biten ya da exe adı eşleşen)."""
        want = normalize_tr(label)
        for w in self.sys.list_windows():
            title = normalize_tr(w.title)
            if title == want or title.endswith(" " + want) or wa.match_score(name, w.exe) >= 0.8:
                return w
        return None

    def switch_window(self, name: str) -> str:
        self._need_windows()
        win = self.sys.find_window(name)
        if win is None:
            raise ActionError(f"Açık pencereler arasında {name} yok. İstersen açabilirim.")
        self.sys.focus_window(win.hwnd)
        return f"{_short(win.title)} penceresine geçtim."

    def close_tab(self, window: str = "") -> str:
        """Tarayıcıda yalnızca etkin sekmeyi kapatır (pencere ve diğer sekmeler kalır)."""
        self._need_windows()
        win = self._ensure_focus(window)                 # önce tarayıcıyı odakla ve doğrula; yalnızca Ctrl+W (Alt+F4 asla)
        if win is None:
            raise ActionError("Hangi pencerede sekme kapatacağımı bulamadım.")
        if win.exe not in _BROWSERS:
            raise ActionError("Etkin pencere bir tarayıcı değil, sekme kapatamadım.")
        before = normalize_tr(win.title)
        self.keys.combo(["ctrl", "w"])
        time.sleep(0.8)
        fg = self.sys.foreground_window()
        if fg is not None and fg.hwnd == win.hwnd and normalize_tr(fg.title) == before:
            self.keys.combo(["enter"])                   # "Siteden çıkılsın mı?" sorusu: Çık
            time.sleep(0.4)
        return "Sekmeyi kapattım."

    def window_control(self, action: str, name: str = "", whole: bool = False) -> str:
        self._need_windows()
        win = self._resolve_window(name)
        if win is None:
            raise ActionError("Hangi pencereyi kastettiğini bulamadım.")
        if action == "close":
            asked = normalize_tr(name)
            browser_asked = any(b in asked for b in _BROWSER_WORDS)
            # Tarayıcıda "pencere/tarayıcı" denmediyse yalnızca etkin sekme kapanır (tüm tarayıcı değil)
            if win.exe in _BROWSERS and not whole and not browser_asked:
                return self.close_tab(name)
            self.sys.close_window(win.hwnd)
            time.sleep(0.9)
            if self._window_open(win.hwnd):
                if win.exe in _BROWSERS:                 # tarayıcının "Siteden çıkılsın mı?" penceresi: Çık
                    self.sys.focus_window(win.hwnd)
                    time.sleep(0.3)
                    self.keys.combo(["enter"])
                    time.sleep(0.7)
                if self._window_open(win.hwnd):
                    raise ActionError(f"{_short(win.title)} kapanmadan önce bir şey soruyor (kaydetme gibi). "
                                      "Ekrandaki pencereden seçmen gerekiyor.")
            return f"{_short(win.title)} kapatıldı."
        if action in ("minimize", "maximize", "restore"):
            self.sys.show_window(win.hwnd, action)
            return {"minimize": "Simge durumuna küçülttüm.", "maximize": "Tam ekran yaptım.",
                    "restore": "Pencereyi eski boyutuna getirdim."}[action]
        raise ActionError("Bu pencere işlemini bilmiyorum.")

    # ---- tek komutla "aç": uygulama, site, klasör ya da dosya (ne olduğuna kendisi karar verir)
    def _site_for(self, key: str) -> Optional[str]:
        if key in SITES:
            return key
        for k in SITES:                                   # "youtube u", "youtubeu" gibi ek kalıntıları
            if key.startswith(k) and len(key) - len(k) <= 3:
                return k
        return None

    @staticmethod
    def _system_target(name: str):
        """Söylenen ad bir sistem hedefine (ayar/takvim/araç/ms-settings: adresi) denk geliyorsa (adres, kategori, ifade, sonuç)."""
        raw = name.strip()
        if re.match(r"^ms-settings:", raw, re.IGNORECASE):
            return raw, "ayarlar", "bu ayarı açmamı", "Ayarı açtım."
        key = normalize_tr(raw)
        for part in sorted(SYSTEM_TARGETS, key=len, reverse=True):
            if part in key:
                return SYSTEM_TARGETS[part]
        return None

    def _outside_user_area(self, path: Path) -> bool:
        """Yol, Masaüstü/Belgeler/İndirilenler/proje dışında mı? (dışındaysa dosya sistemi izni gerekir)"""
        try:
            roots = [p.resolve() for p in self.sys.user_folders()] + [self.project_dir.resolve()]
            target = path.resolve()
        except Exception:
            return True
        return not any(target == r or r in target.parents for r in roots)

    def _consent_question(self, name: str) -> Optional[str]:
        """İlk kez sistem geneli bir alana erişilecekse sesli onay sorusu; izin oturum boyunca hatırlanır."""
        tgt = self._system_target(name)
        if tgt:
            _, cat, phrase, _ = tgt
            return None if cat in self._granted else _CONSENT_QUESTIONS[cat].format(phrase=phrase)
        if _ABS_PATH_RE.match(name.strip()) and "dosya_sistemi" not in self._granted \
                and self._outside_user_area(Path(name.strip())):
            return _CONSENT_QUESTIONS["dosya_sistemi"].format(phrase=_short(name.strip(), 50))
        return None

    def _open_system_or_path(self, name: str) -> Optional[str]:
        tgt = self._system_target(name)
        if tgt:
            uri, cat, _, done = tgt
            self._granted.add(cat)
            self.sys.launch(uri)
            return done
        if _ABS_PATH_RE.match(name.strip()):
            path = Path(name.strip())
            if not path.exists():
                raise ActionError(f"{_short(name.strip(), 50)} diye bir konum bulamadım.")
            if self._outside_user_area(path):
                self._granted.add("dosya_sistemi")
            self.sys.launch(str(path))
            return f"{path.name or str(path)} açılıyor."
        return None

    def open_anything(self, name: str) -> str:
        self._need_windows()
        done = self._open_system_or_path(name)
        if done is not None:
            return done
        key = normalize_tr(name)
        if any(w in key for w in ("klasör", "klasörü", "klasörünü")):
            return self.open_folder(re.sub(r"\bklasör\w*", "", key).strip() or name)
        if "." in name and " " not in name.strip() and not name.lower().endswith(tuple(_EXEC_SUFFIXES)):
            return self.open_website(name)
        site = self._site_for(key)
        if site and not (site in _APP_FIRST and self.sys.resolve_app(name) is not None):
            return self.open_website(site)
        if self.sys.resolve_app(name) is not None or self.sys.find_window(name) is not None:
            return self.open_app(name)
        if wa.best_match(key, list(wa._KNOWN_FOLDERS) + list(wa.FOLDER_SYNONYMS), lambda k: [k], 0.75):
            return self.open_folder(name)
        try:
            self._find_file(name)
        except ActionError:
            return self.open_website(name) if wa.best_match(key, list(SITES.items()), lambda it: [it[0]], 0.75) \
                else self._not_found(name)
        return self.open_file(name)

    @staticmethod
    def _not_found(name: str) -> str:
        raise ActionError(f"{name} diye bir uygulama, site ya da dosya bulamadım.")

    def _open_risk(self, args) -> Optional[str]:
        name = str(args.get("name", ""))
        consent = self._consent_question(name)
        if consent:
            return consent
        if self._system_target(name) or (_ABS_PATH_RE.match(name.strip()) and Path(name.strip()).is_dir()):
            return None
        key = normalize_tr(name)
        if self._site_for(key) or "." in name and " " not in name.strip() and not name.lower().endswith(tuple(_EXEC_SUFFIXES)):
            return None
        try:
            if self.sys.resolve_app(name) is not None:
                return None
        except Exception:
            pass
        return self._file_risk(args)

    # ---- klasör, dosya, web
    def open_folder(self, name: str) -> str:
        self._need_windows()
        key = normalize_tr(name)
        if any(w in key for w in ("proje", "asistan", "hoca")):
            path = self.project_dir
        elif "not" in key or "defter" in key:
            path = self.nb.folder
            path.mkdir(parents=True, exist_ok=True)
        else:
            match = wa.best_match(key, list(wa._KNOWN_FOLDERS) + list(wa.FOLDER_SYNONYMS), lambda k: [k], 0.6)
            path = wa.known_folder(match) if match else None
            if path is None:
                candidate = Path(name).expanduser()
                path = candidate if candidate.is_dir() else None
        if path is None or not path.exists():
            raise ActionError(f"{name} klasörünü bulamadım.")
        self.sys.launch(str(path))
        return f"{path.name} klasörünü açtım."

    def _find_file(self, name: str) -> Path:
        files = list(self.sys.iter_files(self.sys.user_folders() + [self.project_dir]))
        hit = wa.best_match(name, files, lambda p: [p.name, p.stem], threshold=0.6)
        if hit is None:
            raise ActionError(f"Masaüstü, Belgeler ve İndirilenler'de {name} adında bir dosya bulamadım.")
        return hit

    def open_file(self, name: str) -> str:
        self._need_windows()
        path = self._find_file(name)
        self.sys.launch(str(path))
        return f"{path.name} açılıyor."

    def _file_risk(self, args) -> Optional[str]:
        if Path(str(args.get("name", ""))).suffix.lower() in _EXEC_SUFFIXES:
            return f"{args['name']} bir program ya da betik, çalıştıracağım. Onaylıyor musun?"
        try:
            path = self._find_file(str(args.get("name", "")))
        except ActionError:
            return None
        if path.suffix.lower() in _EXEC_SUFFIXES:
            return f"{path.name} bir program ya da betik, çalıştıracağım. Onaylıyor musun?"
        return None

    def open_website(self, site: str) -> str:
        key = normalize_tr(site)
        url = None
        hit = wa.best_match(key, list(SITES.items()), lambda it: [it[0]], threshold=0.75)
        if hit is not None:
            url = hit[1]
        elif "." in site and " " not in site.strip():
            url = site.strip() if site.startswith(("http://", "https://")) else f"https://{site.strip()}"
        if url is None:
            return self.web_search(site)
        self._open_url(url)
        return "Siteyi açıyorum."

    @staticmethod
    def _fetch_page(url: str, limit: int = 3_000_000) -> str:
        """Sayfa kaynağı (hata olursa boş metin)."""
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                                                     "AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
                                                       "Accept-Language": "tr-TR,tr;q=0.9"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                return resp.read(limit).decode("utf-8", "ignore")
        except Exception:
            return ""

    def _play_music(self, query: str) -> str:
        """YouTube Music: music.youtube.com/search sonucundaki ilk şarkıyı doğrudan açar (bulamazsa arama sayfasını)."""
        q = quote_plus(query)
        page = self._fetch_page(f"https://music.youtube.com/search?q={q}")
        # Sayfa verisi kaçışlıdır: watchEndpoint\x7b\x22videoId\x22:\x22<id>\x22 (ilk eşleşme = en üst sonuç)
        m = re.search(r'watchEndpoint\\+x22:\\+x7b\\+x22videoId\\+x22:\\+x22([\w-]{11})', page) \
            or re.search(r'videoId\\+x22:\\+x22([\w-]{11})', page)
        if m:
            self._open_url(f"https://music.youtube.com/watch?v={m.group(1)}")
            return f"{query} YouTube Music'te açılıyor."
        self._open_url(f"https://music.youtube.com/search?q={q}")
        return f"İlk sonucu seçemedim, YouTube Music'te {query} aramasını açtım."

    def play_youtube(self, query: str, platform: str = "youtube") -> str:
        """YouTube'da arar ve ilk videoyu doğrudan açar (bulamazsa arama sayfasını açar).
        platform=youtube_music: YouTube Music'te açar (normal YouTube ile karışmaz)."""
        if normalize_tr(platform).replace(" ", "_") in ("youtube_music", "music", "ytmusic"):
            return self._play_music(query)
        q = quote_plus(query)
        page = self._fetch_page(f"https://www.youtube.com/results?search_query={q}&hl=tr", 1_500_000)
        m = re.search(r'"videoRenderer":\{"videoId":"([\w-]{11})"', page) or re.search(r'"videoId":"([\w-]{11})"', page)
        video_id = m.group(1) if m else None
        if video_id:
            self._open_url(f"https://www.youtube.com/watch?v={video_id}")
            return f"{query} YouTube'da açılıyor."
        self._open_url(f"https://www.youtube.com/results?search_query={q}")
        return f"İlk videoyu seçemedim, YouTube'da {query} aramasını açtım."

    def click_text(self, text: str, window: str = "") -> str:
        """3 kademeli hibrit tıklama (hedef pencere önce odakta doğrulanır):
          1. Windows UI Automation: pencerede adı eşleşen buton/link/sekme/metin öğesinin gerçek konumuna tıklar.
          2. Tarayıcı / web uygulaması: UI ağacında bulunamazsa Ctrl+F -> yaz -> Enter -> Esc -> Enter ile sayfa içi arama.
          3. Görsel: ikon ya da yazısız alan tarifiyse (ya da 1-2 olmadıysa) pencere görüntüsünden görüntü modeli
             koordinat bulur, fare oraya gidip tıklar."""
        self._need_windows()
        fg = self._ensure_focus(window)
        if fg is None:
            raise ActionError("Hangi pencerede tıklayacağımı bulamadım.")
        web = fg.exe in _WEB_SURFACE_EXES
        visual = bool(_VISUAL_RE.search(normalize_tr(text)))
        if not visual:
            try:                                                       # kademe 1
                hit = self._uia_pick(fg, text, web)
                if hit is not None:
                    how = self.sys.uia_click(hit)
                    self._after_click()
                    return f"'{_short(hit.name or text, 40)}' öğesine tıkladım." + ("" if how == "invoke" else " (fareyle)")
            except Exception as exc:
                log.info("UI Automation kullanılamadı (%s); sonraki kademe.", exc)
            if web:                                                    # kademe 2
                self._find_in_page(text)
                return f"Sayfada '{text}' yazısına tıkladım."
        point = self._vision_point(fg, text)                          # kademe 3
        if point is not None:
            self.sys.click_at(*point)
            self._after_click()
            return f"'{text}' için görselde bulduğum yere tıkladım."
        raise ActionError(f"'{_short(text, 40)}' öğesini bulamadım.")

    def _after_click(self) -> None:
        time.sleep(0.5)

    def _uia_pick(self, fg, text: str, web: bool):
        """UIA sonuçlarından uygun olanı seçer. Web yüzeyinde sekme şeridi eşleşmeleri atlanır (sayfa başlığı = sekme adı)."""
        hits = self.sys.uia_find(fg.hwnd, text)
        if web:
            hits = [h for h in hits if h.ctype != wa.UIA_TAB_ITEM]
        return hits[0] if hits and hits[0].score >= 2.5 else None

    def _find_in_page(self, text: str) -> None:
        self.keys.combo(["ctrl", "f"])
        time.sleep(0.3)
        self.keys.type(text)
        time.sleep(0.4)
        self.keys.combo(["enter"])                         # ilk eşleşmeye git
        time.sleep(0.2)
        self.keys.combo(["esc"])                           # arama kutusu kapanır, odak bulunan öğede kalır
        time.sleep(0.2)
        self.keys.combo(["enter"])                         # öğeyi etkinleştir
        time.sleep(0.8)

    def _vision_point(self, fg, text: str):
        """Pencere görüntüsünü görüntü modeline sorup hedefin ekran koordinatını (x, y) döndürür (bulamazsa None)."""
        if self.locate is None:
            return None
        shot = self.sys.capture_window_jpeg(fg.hwnd)
        if shot is None:
            return None
        b64, (left, top), scale, size = shot
        pt = self.locate(b64, text, size)
        if pt is None:
            return None
        return int(left + pt[0] / scale), int(top + pt[1] / scale)

    def web_search(self, query: str, site: str = "google", platform: str = "") -> str:
        q = quote_plus(query)
        key = normalize_tr(f"{site} {platform}")
        if "music" in key or "müzik" in key:
            self._open_url(f"https://music.youtube.com/search?q={q}")
            return f"YouTube Music'te {query} arıyorum."
        if "youtube" in key:
            self._open_url(f"https://www.youtube.com/results?search_query={q}")
            return f"YouTube'da {query} arıyorum."
        self._open_url(f"https://www.google.com/search?q={q}")
        return f"Google'da {query} arıyorum."

    # ---- klavye, yazı, medya, kaydırma
    def press_keys(self, keys: str, times: int = 1, window: str = "") -> str:
        parsed = parse_keys(keys)
        self._focus(window)
        for i in range(max(1, min(int(times or 1), 20))):
            if i:
                time.sleep(0.08)
            self.keys.combo(parsed)
        return f"{'+'.join(parsed)} tuşuna bastım."

    def _keys_risk(self, args) -> Optional[str]:
        try:
            parsed = parse_keys(str(args.get("keys", "")))
        except ActionError:
            return None
        if "delete" in parsed:
            return "Delete tuşuna basacağım, seçili şey silinebilir. Onaylıyor musun?"
        if "enter" in parsed and self._targets_terminal(args):
            return "Terminalde Enter'a basarsam komut çalışır. Onaylıyor musun?"
        return None

    def type_text(self, text: str, press_enter: bool = False, window: str = "") -> str:
        self._focus(window)
        self.keys.type(text.replace("\r", " ").replace("\n", " "))
        if press_enter:
            time.sleep(0.15)
            self.keys.combo(["enter"])
            return "Yazıp Enter'a bastım."
        return "Yazdım."

    def _targets_terminal(self, args) -> bool:
        window = str(args.get("window") or "")
        try:
            win = self.sys.find_window(window) if window else self.sys.foreground_window()
        except Exception:
            win = None
        return is_terminal(win)

    def _type_risk(self, args) -> Optional[str]:
        if self._targets_terminal(args):
            return "Hedef pencere bir terminal, oraya yazacağım. Onaylıyor musun?"
        return None

    def grab_selection(self, copy: bool = True) -> str:
        """Aktif pencerede seçili metni döndürür (Ctrl+C ile panoya alıp okur). copy=False: panodakini okur.
        Terminalde Ctrl+C çalışan programı keseceği için orada kopyalama yapılmaz."""
        if not self.sys.IS_WIN:
            return ""
        if copy:
            if is_terminal(self.sys.foreground_window()):
                return ""
            before = self.sys.clipboard_sequence()
            for wait in (0.35, 0.7):                      # yavaş uygulamalar için ikinci deneme
                self.keys.combo(["ctrl", "c"])
                time.sleep(wait)
                if self.sys.clipboard_sequence() != before:
                    break
            else:
                return ""                                 # hiçbir şey kopyalanmadı: seçili metin yok
        return (self.sys.get_clipboard_text() or "").strip()[:6000]

    def media(self, action: str, steps: int = 1) -> str:
        keymap = {"play_pause": "media_play_pause", "next": "media_next", "previous": "media_previous",
                  "volume_up": "media_volume_up", "volume_down": "media_volume_down", "mute": "media_volume_mute"}
        if action not in keymap:
            raise ActionError("Bu medya işlemini bilmiyorum.")
        times = max(1, min(int(steps or 1), 25)) if action.startswith("volume") else 1
        self.keys.tap(keymap[action], times)
        return {"play_pause": "Tamam.", "next": "Sonrakine geçtim.", "previous": "Öncekine döndüm.",
                "volume_up": "Sesi açtım.", "volume_down": "Sesi kıstım.", "mute": "Tamam."}[action]

    def scroll(self, direction: str, amount: int = 5) -> str:
        self._ensure_focus()
        n = max(1, min(int(amount or 5), 50))
        self.keys.scroll(n if direction == "up" else -n)
        return "Kaydırdım."

    def lock_screen(self) -> str:
        self._need_windows()
        self.sys.lock_workstation()
        return "Ekranı kilitliyorum."

    # ---- hatırlatıcı ve ders defteri
    def set_reminder(self, minutes: float, message: str = "") -> str:
        m = self.reminders.add(float(minutes), message or "hatırlatma zamanı")
        if m >= 1:
            return f"Tamam, {int(round(m))} dakika sonra hatırlatacağım."
        return f"Tamam, {int(round(m * 60))} saniye sonra hatırlatacağım."

    def cancel_reminders(self) -> str:
        n = self.reminders.cancel_all()
        return f"{n} hatırlatmayı iptal ettim." if n else "Bekleyen hatırlatma yoktu."

    def take_note(self, text: str = "") -> str:
        saved = self.nb.add_note(text)
        if not saved:
            raise ActionError("Not alınacak bir şey bulamadım. Ne yazmamı istersin?")
        return "Not aldım, ders defterine yıldızlı olarak ekledim."

    def open_notes(self) -> str:
        path = self.nb.path_for()
        if not path.exists():
            self.nb.folder.mkdir(parents=True, exist_ok=True)
            target = self.nb.folder
        else:
            target = path
        self.sys.launch(str(target))
        return "Ders defterini açtım."

    def review_today(self) -> str:
        text = self.nb.today_text()
        if not text.strip():
            return "Bugün henüz defterimize bir şey yazmadık. Hadi başlayalım!"
        return self.summarize_today(text)


def _short(title: str, n: int = 40) -> str:
    return title if len(title) <= n else title[: n - 1] + "…"


def build_registry(desk: DesktopActions) -> ActionRegistry:
    """Planlayıcı modele giden araç listesi. Açıklamalar kısa tutulur: her istekte modele gönderilir."""
    r = ActionRegistry()
    S = lambda d="", **kw: {"type": "string", **({"description": d} if d else {}), **kw}      # noqa: E731
    N = lambda d="": {"type": "number", **({"description": d} if d else {})}                  # noqa: E731
    B = lambda d="": {"type": "boolean", **({"description": d} if d else {})}                 # noqa: E731
    WIN = S("Önce bu pencereye geç (başlık/uygulama adı). Boş = aktif pencere")
    r.register(ActionSpec("open", "Uygulama, site, klasör, dosya ya da sistem ayarı (güncelleme, wifi, ms-settings:) açar.",
                          desk.open_anything,
                          {"name": S("Açılacak şeyin adı, ör. 'Chrome', 'youtube', 'indirilenler'")}, ["name"],
                          risk=desk._open_risk))
    r.register(ActionSpec("switch_window", "Açık bir pencereyi öne getirir.", desk.switch_window,
                          {"name": S("Pencere başlığı veya uygulama adı")}, ["name"]))
    r.register(ActionSpec("close_tab", "Tarayıcıda SADECE etkin sekmeyi kapatır (Ctrl+W). 'sekmeyi/bunu kapat' = bu.",
                          desk.close_tab, {"window": WIN}))
    r.register(ActionSpec("window_control", "Pencereyi kapat/küçült/büyüt/eski boyut; name boş = aktif. Tarayıcıda "
                          "close yalnızca sekmeyi kapatır; tamamı için whole=true.",
                          desk.window_control,
                          {"action": S(enum=["close", "minimize", "maximize", "restore"]), "name": S(),
                           "whole": B("Tarayıcının tamamını kapat")}, ["action"]))
    PLAT = S(enum=["youtube", "youtube_music"])
    r.register(ActionSpec("web_search", "Google/YouTube/YouTube Music'te arama açar.", desk.web_search,
                          {"query": S(), "site": S(enum=["google", "youtube"]), "platform": PLAT}, ["query"]))
    r.register(ActionSpec("play_youtube", "Şarkı/video çalar: ilk sonucu açar. Müzik için platform=youtube_music.",
                          desk.play_youtube, {"query": S("Şarkı, sanatçı veya video adı"), "platform": PLAT}, ["query"]))
    r.register(ActionSpec("click_text", "Pencerede/sayfada bu yazılı öğeye ya da tarif edilen simgeye tıklar.",
                          desk.click_text, {"text": S("Sayfada görünen yazı"), "window": WIN}, ["text"]))
    r.register(ActionSpec("press_keys", "Klavye kısayolu basar: ctrl+t yeni sekme, ctrl+tab sonraki sekme, ctrl+l adres "
                          "çubuğu, ctrl+s, ctrl+c/v, ctrl+z, ctrl+a, f5, alt+left geri, cmd+d masaüstü, enter, esc, space, tab.",
                          desk.press_keys, {"keys": S("'+' ile birleşik"), "times": N(), "window": WIN}, ["keys"],
                          risk=desk._keys_risk))
    r.register(ActionSpec("type_text", "İmlecin olduğu yere metin yazar; press_enter=true ise ardından Enter'a basar "
                          "(arama kutusu, adres çubuğu, mesaj).", desk.type_text,
                          {"text": S(), "press_enter": B(), "window": WIN}, ["text"], risk=desk._type_risk))
    r.register(ActionSpec("media", "Oynat/duraklat, sonraki, önceki, ses aç/kıs (steps: adım, her biri ~%2), sessiz.",
                          desk.media,
                          {"action": S(enum=["play_pause", "next", "previous", "volume_up", "volume_down", "mute"]),
                           "steps": N()}, ["action"]))
    r.register(ActionSpec("scroll", "Aktif pencereyi kaydırır.", desk.scroll,
                          {"direction": S(enum=["up", "down"]), "amount": N()}, ["direction"]))
    r.register(ActionSpec("lock_screen", "Ekranı kilitler.", desk.lock_screen))
    r.register(ActionSpec("set_reminder", "Dakika sonra sesli hatırlatma/zamanlayıcı kurar.", desk.set_reminder,
                          {"minutes": N(), "message": S()}, ["minutes"]))
    r.register(ActionSpec("cancel_reminders", "Bekleyen hatırlatmaları iptal eder.", desk.cancel_reminders))
    r.register(ActionSpec("take_note", "Ders defterine yıldızlı not ekler; text boşsa son cevabı not alır.",
                          desk.take_note, {"text": S()}))
    r.register(ActionSpec("open_notes", "Bugünkü ders defterini açar.", desk.open_notes))
    r.register(ActionSpec("review_today", "Bugün çalışılanların kısa sesli tekrarını yapar.", desk.review_today))
    return r


def _system_access_tests() -> None:
    """Sistem alanlarına ilk erişimde sesli onay; onaylanınca oturum boyunca hatırlanır."""
    import tempfile

    launched: List[str] = []

    class FakeSys:
        IS_WIN = True

        @staticmethod
        def launch(target): launched.append(target); return True
        @staticmethod
        def user_folders(): return [Path(tempfile.gettempdir()) / "kullanici_klasoru"]
        @staticmethod
        def find_window(name): return None
        @staticmethod
        def resolve_app(name): return None

    tmp = Path(tempfile.mkdtemp())
    desk = DesktopActions(Notebook(tmp), Reminders(), tmp, lambda t: "", system=FakeSys)
    reg = build_registry(desk)
    q = reg.risk_question("open", {"name": "windows güncelleme"})
    assert q == "Bilgisayar ayarlarına erişip güncellemeleri kontrol etmemi onaylıyor musun?", q
    assert reg.run("open", {"name": "windows güncelleme"}) == "Güncelleme ayarlarını açtım." and launched[-1] == "ms-settings:windowsupdate"
    assert reg.risk_question("open", {"name": "windows güncelleme"}) is None            # oturum boyunca hatırlandı
    assert reg.risk_question("open", {"name": "Wi-Fi ayarlarını"}) is None              # aynı kategori (ayarlar)
    reg.run("open", {"name": "wifi ayarlarını"})
    assert launched[-1] == "ms-settings:network-wifi"
    assert reg.risk_question("open", {"name": "görev yöneticisini"}) == "Sistem araçlarına erişip Görev Yöneticisi'ni açmamı onaylıyor musun?"
    reg.run("open", {"name": "görev yöneticisini"})
    assert launched[-1] == "taskmgr" and reg.risk_question("open", {"name": "görev yöneticisi"}) is None
    assert reg.risk_question("open", {"name": "outlook takvim"}).startswith("Takvim uygulamana erişip")
    assert reg.risk_question("open", {"name": "ms-settings:privacy"}) is None            # 'ayarlar' zaten onaylı
    target = Path(tempfile.mkdtemp())                       # proje ve kullanıcı klasörlerinin dışında
    qf = reg.risk_question("open", {"name": str(target)})
    assert qf and "konumuna erişmemi onaylıyor musun" in qf, qf                          # kullanıcı klasörleri dışı: dosya sistemi izni
    reg.run("open", {"name": str(target)})
    assert launched[-1] == str(target) and reg.risk_question("open", {"name": str(target)}) is None
    fresh = DesktopActions(Notebook(tmp), Reminders(), tmp, lambda t: "", system=FakeSys)   # yeni oturum: yeniden sorar
    assert fresh._consent_question("windows güncelleme") is not None


def _click_tier_tests() -> None:
    """click_text: UI Automation -> tarayıcı Ctrl+F dizisi -> görsel koordinat."""
    import tempfile

    class FakeKeys:
        def __init__(self): self.log = []
        def combo(self, k): self.log.append(("combo", list(k)))
        def tap(self, n, t=1): self.log.append(("tap", n, t))
        def type(self, s): self.log.append(("type", s))
        def scroll(self, c): self.log.append(("scroll", c))

    class FakeSys:
        IS_WIN = True
        CHROME = wa.WindowInfo(1, "Fizik - NotebookLM - Google Chrome", "chrome")
        WORD = wa.WindowInfo(2, "Belge1 - Word", "winword")

        def __init__(self, fg, hits=()):
            self.fg, self.hits, self.clicks, self.invoked = fg, list(hits), [], []

        def foreground_window(self): return self.fg
        def list_windows(self): return [self.CHROME, self.WORD]
        def find_window(self, name): return wa.find_window(name, self.list_windows())
        def focus_window(self, hwnd): return True
        def uia_find(self, hwnd, text): return self.hits
        def uia_click(self, hit): self.invoked.append(hit.name); return "invoke"
        def click_at(self, x, y): self.clicks.append((x, y)); return True
        def capture_window_jpeg(self, hwnd): return "QUJD", (100, 50), 0.5, (640, 400)

    def make(fg, hits=(), locate=None):
        tmp = Path(tempfile.mkdtemp())
        keys, fake = FakeKeys(), FakeSys(fg, hits)
        return DesktopActions(Notebook(tmp), Reminders(), tmp, lambda t: "", keys=keys, system=fake, locate=locate), keys, fake

    hit = wa.UiaHit("Fizik Ders Notları", 50000, (10, 200, 110, 240), 8.0)
    # kademe 1: UIA öğesi bulundu -> klavye/fare dizisi yok
    desk, keys, fake = make(FakeSys.WORD, [hit])
    assert "tıkladım" in desk.click_text("Fizik Ders Notları") and fake.invoked == ["Fizik Ders Notları"] and not keys.log
    # web yüzeyinde sekme şeridi eşleşmesi (başlık = sekme adı) atlanır
    tab = wa.UiaHit("Fizik - NotebookLM", wa.UIA_TAB_ITEM, (200, 5, 400, 35), 9.0)
    desk, keys, fake = make(FakeSys.CHROME, [tab])
    desk.click_text("Fizik")
    assert not fake.invoked and keys.log[0] == ("combo", ["ctrl", "f"])
    # kademe 2: tarayıcı + UIA'da yok -> Ctrl+F, yaz, Enter, Esc, Enter
    desk, keys, fake = make(FakeSys.CHROME, [])
    assert "Sayfada 'Fizik' yazısına tıkladım" in desk.click_text("Fizik")
    assert keys.log == [("combo", ["ctrl", "f"]), ("type", "Fizik"), ("combo", ["enter"]), ("combo", ["esc"]), ("combo", ["enter"])], keys.log
    # kademe 3: tarayıcı değil + UIA'da yok -> görüntü modeli koordinatı; ekran = sol/üst + piksel / ölçek
    asked = []
    desk, keys, fake = make(FakeSys.WORD, [], locate=lambda b64, what, size: asked.append((what, size)) or (60.0, 40.0))
    desk.click_text("kaydet düğmesi")
    assert fake.clicks == [(100 + 120, 50 + 80)] and asked == [("kaydet düğmesi", (640, 400))] and not keys.log
    # görsel tarif (ikon/simge) doğrudan kademe 3'e gider; tarayıcıda bile Ctrl+F denenmez
    desk, keys, fake = make(FakeSys.CHROME, [tab], locate=lambda b64, what, size: (10.0, 10.0))
    desk.click_text("sağ üstteki dişli simgesi")
    assert fake.clicks and not keys.log and not fake.invoked
    # hiçbir kademe sonuç vermezse dürüst hata
    desk, keys, fake = make(FakeSys.WORD, [], locate=lambda b64, what, size: None)
    try:
        desk.click_text("olmayan şey")
    except ActionError as exc:
        assert "bulamadım" in str(exc)
    else:
        raise AssertionError("hiçbir kademe bulamadıysa hata verilmeliydi")


def _focus_and_music_tests() -> None:
    """Sahte pencere sistemiyle: sekme kapatma, odak doğrulama, tarayıcı kapatma ve YouTube Music yolu."""
    import tempfile

    class FakeSys:
        IS_WIN = True
        OWN = wa.WindowInfo(9, "Hoca", "python")
        CHROME = wa.WindowInfo(1, "Fizik - NotebookLM - Google Chrome", "chrome")
        WORD = wa.WindowInfo(2, "Belge1 - Word", "winword")

        def __init__(self, fg, focusable=True):
            self.fg, self.focusable, self.focused, self.closed = fg, focusable, [], []
            self.wins = [self.CHROME, self.WORD]

        def foreground_window(self): return self.fg
        def list_windows(self): return [w for w in self.wins if w.hwnd not in self.closed]
        def find_window(self, name): return wa.find_window(name, self.list_windows())
        def focus_window(self, hwnd):
            self.focused.append(hwnd)
            if self.focusable:
                self.fg = next(w for w in self.wins if w.hwnd == hwnd)
            return self.focusable
        def close_window(self, hwnd): self.closed.append(hwnd); return True

    class FakeKeys:
        def __init__(self): self.log, self.hook = [], None
        def combo(self, k):
            self.log.append(("combo", list(k)))
            if list(k) == ["ctrl", "w"] and self.hook:
                self.hook()                                                  # sekme kapandı: ön plan başlığı değişir
        def tap(self, n, t=1): self.log.append(("tap", n, t))
        def type(self, s): self.log.append(("type", s))
        def scroll(self, c): self.log.append(("scroll", c))

    def make(fg, focusable=True):
        tmp = Path(tempfile.mkdtemp())
        keys, fake = FakeKeys(), FakeSys(fg, focusable)
        keys.hook = lambda: setattr(fake, "fg", FakeSys.WORD)
        desk = DesktopActions(Notebook(tmp), Reminders(), tmp, lambda t: "", keys=keys, system=fake)
        return desk, keys, fake

    # sekme kapatma: yalnızca Ctrl+W, pencere kapatma mesajı yok
    desk, keys, fake = make(FakeSys.CHROME)
    assert desk.close_tab() == "Sekmeyi kapattım."
    assert ("combo", ["ctrl", "w"]) in keys.log and not any(("alt" in c[1] and "f4" in c[1]) for c in keys.log if c[0] == "combo")
    assert not fake.closed and not fake.focused                               # zaten odaktaydı
    # ön plan Hoca'nın avatarı (kullanıcı ona tıkladı): son bilinen tarayıcı odaklanır, sonra Ctrl+W
    desk, keys, fake = make(FakeSys.CHROME)
    desk._ensure_focus()
    fake.fg = FakeSys.OWN
    desk.close_tab()
    assert fake.focused == [1] and keys.log[-1] == ("combo", ["ctrl", "w"]), (fake.focused, keys.log)
    # ön plan tarayıcı değil: sekme kapatılmaz
    desk, keys, fake = make(FakeSys.WORD)
    try:
        desk.close_tab()
    except ActionError:
        assert not keys.log
    else:
        raise AssertionError("tarayıcı değilken sekme kapatılmamalıydı")
    # window_control close: tarayıcıda 'bunu kapat' = sekme; 'whole' ya da 'tarayıcı' = pencere
    desk, keys, fake = make(FakeSys.CHROME)
    desk.window_control("close")
    assert keys.log[-1] == ("combo", ["ctrl", "w"]) and not fake.closed
    desk, keys, fake = make(FakeSys.CHROME)
    desk.window_control("close", whole=True)
    assert fake.closed == [1] and not keys.log
    desk, keys, fake = make(FakeSys.WORD)
    desk.window_control("close", name="tarayıcı", whole=True)                 # ön plan Word olsa da tarayıcıyı bulur
    assert fake.closed == [1]
    # odak doğrulama: hedef odaklanamıyorsa tuş/yazı gönderilmez
    desk, keys, fake = make(FakeSys.WORD, focusable=False)
    for call in (lambda: desk.type_text("merhaba", window="chrome"), lambda: desk.click_text("Fizik", window="chrome"),
                 lambda: desk.press_keys("ctrl+w", window="chrome")):
        try:
            call()
        except ActionError as exc:
            assert "öne getiremedim" in str(exc)
        else:
            raise AssertionError("odak sağlanamadıysa eylem çalışmamalıydı")
    assert not keys.log
    desk, keys, fake = make(FakeSys.WORD)                                     # odaklanabiliyor: doğrulanıp yazılır
    desk.type_text("merhaba", window="chrome")
    assert fake.fg is FakeSys.CHROME and keys.log == [("type", "merhaba")]
    desk, keys, fake = make(FakeSys.WORD)                                     # tarayıcı olmayan pencerede sayfa tıklaması yok
    try:
        desk.click_text("Fizik")
    except ActionError:
        assert not keys.log
    else:
        raise AssertionError("tarayıcı değilken click_text çalışmamalıydı")
    desk, keys, fake = make(FakeSys.CHROME)
    assert "tıkladım" in desk.click_text("Fizik")
    # YouTube Music: music.youtube.com adresi; normal YouTube'a karışmaz
    desk, _, _ = make(FakeSys.CHROME)
    opened: List[str] = []
    desk._open_url = lambda url: opened.append(url)
    desk._fetch_page = staticmethod(lambda url, limit=0: (
        r'..\\x22watchEndpoint\\x22:\\x7b\\x22videoId\\x22:\\x22MNQ14nOHG6c\\x22,\\x22x' if "music.youtube.com" in url
        else '"videoRenderer":{"videoId":"abcdefghijk"'))
    desk.play_youtube("Sezen Aksu", platform="youtube_music")
    assert opened[-1] == "https://music.youtube.com/watch?v=MNQ14nOHG6c", opened
    desk.play_youtube("Sezen Aksu")
    assert opened[-1] == "https://www.youtube.com/watch?v=abcdefghijk", opened
    desk._fetch_page = staticmethod(lambda url, limit=0: "")
    desk.play_youtube("Sezen Aksu şarkıları", platform="youtube_music")
    assert opened[-1] == "https://music.youtube.com/search?q=Sezen+Aksu+%C5%9Fark%C4%B1lar%C4%B1", opened
    desk.web_search("lofi", platform="youtube_music")
    assert opened[-1] == "https://music.youtube.com/search?q=lofi"
    desk.web_search("lofi", site="youtube")
    assert opened[-1] == "https://www.youtube.com/results?search_query=lofi"
    desk.web_search("türev")
    assert opened[-1].startswith("https://www.google.com/search")


if __name__ == "__main__":
    import tempfile

    assert parse_keys("Ctrl + Shift + T") == ["ctrl", "shift", "t"]
    assert parse_keys("alt+f4") == ["alt", "f4"] and parse_keys("windows+d") == ["cmd", "d"]
    try:
        parse_keys("ctrl+uçak")
    except ActionError:
        pass
    else:
        raise AssertionError("bilinmeyen tuş hata vermeliydi")
    assert is_terminal(wa.WindowInfo(1, "Windows PowerShell", "powershell"))
    assert not is_terminal(wa.WindowInfo(1, "Ödev.docx - Word", "winword"))

    class FakeKeys:
        log: list = []

        def combo(self, k): self.log.append(("combo", k))
        def tap(self, n, t=1): self.log.append(("tap", n, t))
        def type(self, s): self.log.append(("type", s))
        def scroll(self, c): self.log.append(("scroll", c))

    with tempfile.TemporaryDirectory() as tmp:
        desk = DesktopActions(Notebook(Path(tmp)), Reminders(), Path(tmp), lambda t: "özet", keys=FakeKeys())
        reg = build_registry(desk)
        assert {"open", "close_tab", "press_keys", "set_reminder", "review_today", "play_youtube", "click_text"} <= set(reg.names())
        import json as _json
        size = len(_json.dumps(reg.tools(), ensure_ascii=False))
        assert size < 5500, size                               # araç listesi küçük kalsın (her istekte gider)
        print(f"araç listesi boyutu: {size} / 5500")
        assert "platform" in reg.get("play_youtube").params and "platform" in reg.get("web_search").params
        assert all(t["type"] == "function" for t in reg.tools())
        assert reg.run("press_keys", {"keys": "ctrl+t"}) == "ctrl+t tuşuna bastım."
        assert FakeKeys.log[-1] == ("combo", ["ctrl", "t"])
        assert reg.run("type_text", {"text": "merhaba", "press_enter": True}) == "Yazıp Enter'a bastım."
        assert FakeKeys.log[-2:] == [("type", "merhaba"), ("combo", ["enter"])]
        assert reg.run("media", {"action": "volume_up", "steps": 5}) == "Sesi açtım."
        assert FakeKeys.log[-1] == ("tap", "media_volume_up", 5)
        assert reg.risk_question("press_keys", {"keys": "delete"}) is not None
        assert reg.risk_question("press_keys", {"keys": "ctrl+c"}) is None
        assert reg.risk_question("press_keys", {"keys": "alt+f4"}) is None
        assert reg.risk_question("window_control", {"action": "close"}) is None      # kapatma onay istemez
        assert reg.risk_question("open", {"name": "kurulum.exe"}) is not None
        assert "dakika" in reg.run("set_reminder", {"minutes": 25, "message": "mola"})
        assert reg.run("cancel_reminders", {}) == "1 hatırlatmayı iptal ettim."
        assert "bir şey yazmadık" in reg.run("review_today", {})
        desk.nb.add_qa("Türev nedir?", "Anlık değişim hızı.")
        assert reg.run("take_note", {}).startswith("Not aldım")
        assert reg.run("review_today", {}) == "özet"
    _focus_and_music_tests()
    _system_access_tests()
    _click_tier_tests()
    print("desktop mantık testi geçti.")
    if wa.IS_WIN:
        wins = wa.list_windows()
        print(f"Açık pencere sayısı: {len(wins)}")
        for w in wins[:10]:
            print("  -", w.label)
        print(f"Başlat menüsünde {len(wa.app_index())} uygulama kısayolu bulundu.")
        print("Masaüstü:", wa.known_folder("masaüstü"))
