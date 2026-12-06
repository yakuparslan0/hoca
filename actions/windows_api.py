"""Windows pencere ve uygulama yardımcıları (yalnızca ctypes; ek paket gerekmez).

- Açık pencereleri listeleme (başlık + çalıştırılabilir dosya adı), öne getirme, kapatma, küçültme/büyütme
- Başlat menüsündeki kısayollardan uygulama dizini (Türkçe yaygın adlar için takma adlar)
- Bilinen klasörler (Masaüstü, Belgeler, İndirilenler... OneDrive yönlendirmesiyle birlikte)

Windows dışında fonksiyonlar boş liste / False döner; çağıran kod "bu işletim sisteminde desteklenmiyor" der.
"""
from __future__ import annotations

import os
import re
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple, TypeVar

from brain.text_utils import normalize_tr

IS_WIN = sys.platform == "win32"
OWN_WINDOW_TITLES = {"hoca"}          # avatar penceremiz listelerde görünmesin
_SKIP_TITLES = {"program manager", "microsoft text input application", "windows input experience"}

T = TypeVar("T")


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    exe: str            # örn. "chrome" (uzantısız, küçük harf)

    @property
    def label(self) -> str:
        return f"{self.title} [{self.exe}]" if self.exe else self.title


# --------------------------------------------------------------------------- tarayıcı / web uygulaması bağlamı
BROWSER_EXES = {"chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "arc", "zen"}
# (anahtar, normalize pencere başlığında aranacak kalıp); ilk eşleşen kazanır (youtube music, youtube'dan önce gelir)
WEB_APPS: Tuple[Tuple[str, str], ...] = (
    ("youtube_music", r"youtube music"), ("notebooklm", r"notebook ?lm"), ("youtube", r"youtube"),
    ("chatgpt", r"chatgpt"), ("google_drive", r"google drive|\bdrive\b"), ("github", r"github"),
    ("gmail", r"\bgmail\b"), ("claude", r"\bclaude\b"), ("gemini", r"\bgemini\b"),
    ("google_docs", r"google (?:docs|dokümanlar|sheets|e-tablolar|slaytlar|slides)"), ("classroom", r"classroom"),
)
NOTE_WEB_APPS = {"notebooklm", "google_docs"}      # web "not defteri" benzeri uygulamalar (masaüstü Not Defteri ile karışır)


def web_app_of(win) -> str:
    """Ön plandaki pencere bir tarayıcıysa ve başlığında bilinen bir web uygulaması geçiyorsa anahtarını döndürür."""
    if win is None or getattr(win, "exe", "") not in BROWSER_EXES:
        return ""
    title = normalize_tr(win.title)
    for key, pattern in WEB_APPS:
        if re.search(pattern, title):
            return key
    return ""


# --------------------------------------------------------------------------- UI Automation (kademe 1) ve fare
# Tıklanabilir sayılan UIA kontrol türleri -> öncelik (büyük = tercih)
UIA_TYPES = {50000: 5, 50005: 5, 50031: 4, 50011: 4, 50002: 4, 50013: 4, 50007: 3, 50024: 3, 50029: 3, 50019: 3, 50020: 2,
             50025: 1, 50004: 1}
UIA_TAB_ITEM = 50019
_uia_local = threading.local()


@dataclass
class UiaHit:
    name: str
    ctype: int
    rect: Tuple[int, int, int, int]       # ekran koordinatı (sol, üst, sağ, alt)
    score: float
    element: object = None

    @property
    def center(self) -> Tuple[int, int]:
        return (self.rect[0] + self.rect[2]) // 2, (self.rect[1] + self.rect[3]) // 2


def _uia():
    """İş parçacığına özel IUIAutomation (comtypes; pyttsx3 ile zaten kurulur). Yoksa ImportError verir."""
    if getattr(_uia_local, "obj", None) is None:
        import comtypes
        import comtypes.client

        comtypes.CoInitialize()
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as mod

        _uia_local.mod = mod
        _uia_local.obj = comtypes.client.CreateObject("{ff48dba4-60ef-4201-aa87-54103eef594e}", interface=mod.IUIAutomation)
    return _uia_local.obj, _uia_local.mod


def uia_find(hwnd: int, text: str, limit: int = 60) -> List[UiaHit]:
    """Penceredeki, adında `text` geçen görünür/tıklanabilir öğeler (en iyi eşleşme başta)."""
    if not IS_WIN:
        return []
    uia, mod = _uia()
    root = uia.ElementFromHandle(hwnd)
    cond = uia.CreatePropertyConditionEx(mod.UIA_NamePropertyId, text,
                                         mod.PropertyConditionFlags_MatchSubstring | mod.PropertyConditionFlags_IgnoreCase)
    found = root.FindAll(mod.TreeScope_Descendants, cond)
    hits: List[UiaHit] = []
    for i in range(min(found.Length, limit)):
        try:
            el = found.GetElement(i)
            if el.CurrentIsOffscreen:
                continue
            r = el.CurrentBoundingRectangle
            rect = (int(r.left), int(r.top), int(r.right), int(r.bottom))
            if rect[2] - rect[0] < 2 or rect[3] - rect[1] < 2:
                continue
            ctype, name = int(el.CurrentControlType), str(el.CurrentName or "")
        except Exception:
            continue
        kind = UIA_TYPES.get(ctype, 0)
        sim = match_score(text, name)
        if kind == 0 and sim < 0.9:
            continue
        hits.append(UiaHit(name, ctype, rect, kind + 3.0 * sim, el))
    hits.sort(key=lambda h: -h.score)
    return hits


def uia_click(hit: UiaHit) -> str:
    """Önce UIA deseniyle (Invoke / SelectionItem), olmazsa öğenin merkezine fare tıklaması. 'invoke' | 'mouse' döndürür."""
    _, mod = _uia()
    el = hit.element
    for pattern_id, iface, method in ((mod.UIA_InvokePatternId, mod.IUIAutomationInvokePattern, "Invoke"),
                                      (mod.UIA_SelectionItemPatternId, mod.IUIAutomationSelectionItemPattern, "Select")):
        try:
            getattr(el.GetCurrentPattern(pattern_id).QueryInterface(iface), method)()
            return "invoke"
        except Exception:
            continue
    click_at(*hit.center)
    return "mouse"


def click_at(x: int, y: int) -> bool:
    """Fareyi (x, y) ekran noktasına götürüp sol tıklar."""
    if not IS_WIN:
        return False
    user32 = _user32()
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.06)
    user32.mouse_event(0x0002, 0, 0, 0, 0)       # LEFTDOWN
    user32.mouse_event(0x0004, 0, 0, 0, 0)       # LEFTUP
    return True


def capture_window_jpeg(hwnd: int, max_side: int = 1280):
    """Pencerenin görüntüsü (kademe 3). (base64_jpeg, (sol, üst), ölçek, (genişlik, yükseklik)) ya da None.
    Dönen koordinat sistemi: gönderilen (küçültülmüş) görüntü pikselleri; ekran = sol/üst + piksel / ölçek."""
    if not IS_WIN:
        return None
    import base64
    import ctypes
    import io
    from ctypes import wintypes

    from PIL import ImageGrab

    rect = wintypes.RECT()
    if not _user32().GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    left, top = max(0, rect.left), max(0, rect.top)
    img = ImageGrab.grab(bbox=(left, top, rect.right, rect.bottom))
    scale = min(1.0, max_side / max(img.size))
    if scale < 1.0:
        img = img.resize((int(img.width * scale), int(img.height * scale)))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("ascii"), (left, top), scale, img.size


# --------------------------------------------------------------------------- bulanık eşleştirme
# Kesme işaretinden sonra ayrılan Türkçe ekler ("chrome'u" -> "chrome u") ve dolgu kelimeleri
_SUFFIXES = {"u", "ü", "ı", "i", "a", "e", "yu", "yü", "yı", "yi", "ya", "ye", "da", "de", "ta", "te", "dan", "den",
             "tan", "ten", "nı", "ni", "nu", "nü", "na", "ne", "ın", "in", "un", "ün", "yla", "yle", "la", "le",
             "uygulaması", "uygulamasını", "uygulamayı", "programı", "programını", "penceresi", "penceresine"}


def _tokens(text: str) -> List[str]:
    toks = [t for t in normalize_tr(text).split() if t]
    kept = [t for t in toks if t not in _SUFFIXES]
    return kept or toks


def match_score(query: str, candidate: str) -> float:
    """0..1 benzerlik. Sorgunun tüm kelimeleri adayda geçiyorsa yüksek puan alır."""
    q, c = _tokens(query), _tokens(candidate)
    if not q or not c:
        return 0.0
    qs, cs = " ".join(q), " ".join(c)
    if qs == cs:
        return 1.0
    hits = sum(1 for t in q if any(ct.startswith(t) or t.startswith(ct) and len(ct) >= 3 for ct in c))
    token_score = hits / len(q)
    ratio = SequenceMatcher(None, qs, cs).ratio()
    contains = 0.9 if (qs in cs and len(qs) >= 3) else 0.0
    return max(contains, 0.75 * token_score + 0.25 * ratio, ratio)


def best_match(query: str, items: Sequence[T], names, threshold: float = 0.6) -> Optional[T]:
    """items içinden names(item) -> [aday adlar] ile en iyi eşleşeni döndürür (eşik altındaysa None)."""
    best, best_score = None, 0.0
    for item in items:
        score = max((match_score(query, n) for n in names(item) if n), default=0.0)
        if score > best_score:
            best, best_score = item, score
    return best if best_score >= threshold else None


# --------------------------------------------------------------------------- pencereler
def _user32():
    import ctypes

    return ctypes.windll.user32


def _exe_name(pid: int) -> str:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(512)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value).stem.lower()
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _is_cloaked(hwnd: int) -> bool:
    """Arka planda gizli tutulan UWP pencerelerini (ör. kapalı Ayarlar) ayıklar."""
    try:
        import ctypes
        from ctypes import wintypes

        cloaked = wintypes.DWORD(0)
        ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        return bool(cloaked.value)
    except Exception:
        return False


def list_windows() -> List[WindowInfo]:
    """Görev çubuğunda görünen üst düzey pencereler (z-sırasıyla, en üstteki ilk)."""
    if not IS_WIN:
        return []
    import ctypes
    from ctypes import wintypes

    user32 = _user32()
    out: List[WindowInfo] = []
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            ex_style = user32.GetWindowLongW(hwnd, -20)
            if ex_style & 0x00000080:                       # WS_EX_TOOLWINDOW
                return True
            if user32.GetWindow(hwnd, 4):                   # GW_OWNER: sahipli pencere (iletişim kutusu vb.)
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if not title or title.lower() in _SKIP_TITLES or title.lower() in OWN_WINDOW_TITLES:
                return True
            if _is_cloaked(hwnd):
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            out.append(WindowInfo(int(hwnd), title, _exe_name(pid.value)))
        except Exception:
            pass
        return True

    user32.EnumWindows(proto(callback), 0)
    return out


def foreground_window() -> Optional[WindowInfo]:
    if not IS_WIN:
        return None
    import ctypes
    from ctypes import wintypes

    user32 = _user32()
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(1, length + 1))
    user32.GetWindowTextW(hwnd, buf, length + 1)
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return WindowInfo(int(hwnd), buf.value.strip(), _exe_name(pid.value))


def find_window(name: str, windows: Optional[List[WindowInfo]] = None) -> Optional[WindowInfo]:
    windows = list_windows() if windows is None else windows
    return best_match(name, windows, lambda w: [w.title, w.exe, f"{w.exe} {w.title}"], threshold=0.55)


def focus_window(hwnd: int) -> bool:
    """Pencereyi öne getirir. Windows odak kısıtını aşmak için kısa bir Alt basımı kullanılır."""
    if not IS_WIN:
        return False
    user32 = _user32()
    try:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)                      # SW_RESTORE
        user32.keybd_event(0x12, 0, 0, 0)                   # Alt bas
        ok = bool(user32.SetForegroundWindow(hwnd))
        user32.keybd_event(0x12, 0, 0x0002, 0)              # Alt bırak
        user32.BringWindowToTop(hwnd)
        return ok
    except Exception:
        return False


def show_window(hwnd: int, how: str) -> bool:
    if not IS_WIN:
        return False
    codes = {"minimize": 6, "maximize": 3, "restore": 9}
    try:
        return bool(_user32().ShowWindow(hwnd, codes[how]) is not None)
    except Exception:
        return False


def close_window(hwnd: int) -> bool:
    """WM_CLOSE gönderir: uygulama kaydedilmemiş iş varsa kendi 'kaydet?' sorusunu gösterir."""
    if not IS_WIN:
        return False
    try:
        return bool(_user32().PostMessageW(hwnd, 0x0010, 0, 0))
    except Exception:
        return False


def clipboard_sequence() -> int:
    """Pano her değiştiğinde artan sayaç (kopyalama gerçekten oldu mu anlamak için)."""
    if not IS_WIN:
        return 0
    try:
        return int(_user32().GetClipboardSequenceNumber())
    except Exception:
        return 0


def get_clipboard_text() -> str:
    """Panodaki düz metin (yoksa boş string)."""
    if not IS_WIN:
        return ""
    import ctypes
    import time as _time

    user32, kernel32 = _user32(), ctypes.windll.kernel32
    user32.GetClipboardData.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    for _ in range(6):                                  # pano başka bir uygulamada kilitli olabilir
        if user32.OpenClipboard(None):
            break
        _time.sleep(0.05)
    else:
        return ""
    try:
        handle = user32.GetClipboardData(13)            # CF_UNICODETEXT
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    except Exception:
        return ""
    finally:
        user32.CloseClipboard()


def lock_workstation() -> bool:
    if not IS_WIN:
        return False
    try:
        return bool(_user32().LockWorkStation())
    except Exception:
        return False


# --------------------------------------------------------------------------- uygulamalar
# Kullanıcının söyleyebileceği adlar -> çalıştırılacak komut/URI (Başlat menüsünde bulunamazsa kullanılır)
APP_ALIASES: Dict[str, str] = {
    "hesap makinesi": "calc", "calculator": "calc",
    "not defteri": "notepad", "notepad": "notepad",
    "paint": "mspaint",
    "dosya gezgini": "explorer", "gezgin": "explorer", "explorer": "explorer", "bilgisayarım": "explorer",
    "ayarlar": "ms-settings:", "windows ayarları": "ms-settings:",
    "görev yöneticisi": "taskmgr",
    "denetim masası": "control",
    "komut istemi": "cmd", "cmd": "cmd",
    "powershell": "powershell",
    "terminal": "wt",
    "kamera": "microsoft.windows.camera:",
    "saat": "ms-clock:", "alarm": "ms-clock:",
    "microsoft store": "ms-windows-store:", "mağaza": "ms-windows-store:",
    "chrome": "chrome.exe", "google chrome": "chrome.exe",
    "edge": "msedge.exe", "microsoft edge": "msedge.exe",
    "firefox": "firefox.exe",
    "word": "winword.exe", "excel": "excel.exe", "powerpoint": "powerpnt.exe",
    "vs code": "code", "visual studio code": "code", "vscode": "code",
    "spotify": "spotify:",
}


def _start_menu_dirs() -> List[Path]:
    dirs = []
    for env in ("PROGRAMDATA", "APPDATA"):
        base = os.environ.get(env)
        if base:
            dirs.append(Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    return [d for d in dirs if d.is_dir()]


_APP_INDEX: Optional[List[Tuple[str, Path]]] = None


def app_index(refresh: bool = False) -> List[Tuple[str, Path]]:
    """[(görünen ad, kısayol yolu)] — Başlat menüsündeki .lnk/.url kısayolları (kaldırıcılar hariç)."""
    global _APP_INDEX
    if _APP_INDEX is not None and not refresh:
        return _APP_INDEX
    items: List[Tuple[str, Path]] = []
    for root in _start_menu_dirs():
        for path in root.rglob("*"):
            if path.suffix.lower() not in (".lnk", ".url"):
                continue
            name = path.stem
            low = name.lower()
            if "uninstall" in low or "kaldır" in low or "readme" in low or "help" in low:
                continue
            items.append((name, path))
    _APP_INDEX = items
    return items


def resolve_app(name: str) -> Optional[Tuple[str, str]]:
    """(görünen ad, açılacak hedef) — önce Başlat menüsü, sonra takma adlar."""
    entry = best_match(name, app_index(), lambda it: [it[0]], threshold=0.62)
    if entry is not None:
        return entry[0], str(entry[1])
    alias = best_match(name, list(APP_ALIASES.items()), lambda it: [it[0]], threshold=0.7)
    if alias is not None:
        return alias[0], alias[1]
    return None


def launch(target: str) -> bool:
    if not IS_WIN:
        return False
    os.startfile(target)  # type: ignore[attr-defined]
    return True


# --------------------------------------------------------------------------- bilinen klasörler
_KNOWN_FOLDERS = {
    "masaüstü": ("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}", "Desktop"),
    "belgeler": ("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}", "Documents"),
    "indirilenler": ("{374DE290-123F-4565-9164-39C4925E467B}", "Downloads"),
    "resimler": ("{33E28130-4E1E-4676-835A-98395C3BC3BB}", "Pictures"),
    "müzik": ("{4BD8D571-6D19-48D3-BE97-422220080E43}", "Music"),
    "videolar": ("{18989B1D-99B5-455B-841C-AB7C74E4DDFC}", "Videos"),
}
FOLDER_SYNONYMS = {
    "desktop": "masaüstü", "masa üstü": "masaüstü", "belgelerim": "belgeler", "dokümanlar": "belgeler",
    "documents": "belgeler", "downloads": "indirilenler", "indirmeler": "indirilenler", "indirdiklerim": "indirilenler",
    "fotoğraflar": "resimler", "pictures": "resimler", "müzikler": "müzik", "videos": "videolar",
}


def known_folder(key: str) -> Optional[Path]:
    key = FOLDER_SYNONYMS.get(key, key)
    if key not in _KNOWN_FOLDERS:
        return None
    guid, fallback = _KNOWN_FOLDERS[key]
    if IS_WIN:
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                            ("Data4", ctypes.c_ubyte * 8)]

            u = uuid.UUID(guid)
            g = GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))
            ptr = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(ptr)) == 0:
                path = Path(ptr.value)
                ctypes.windll.ole32.CoTaskMemFree(ptr)
                return path
        except Exception:
            pass
    return Path.home() / fallback


def user_folders() -> List[Path]:
    seen, out = set(), []
    for key in ("masaüstü", "belgeler", "indirilenler"):
        p = known_folder(key)
        if p and p.is_dir() and p not in seen:
            seen.add(p)
            out.append(p)
    return out


_SKIP_DIRS = {".venv", "venv", "node_modules", ".git", "__pycache__", "appdata", "$recycle.bin", ".cache"}


def iter_files(roots: Iterable[Path], max_depth: int = 4, limit: int = 20000) -> Iterable[Path]:
    count = 0
    for root in roots:
        stack = [(root, 0)]
        while stack:
            folder, depth = stack.pop()
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            for e in entries:
                if e.name.startswith(".") and e.is_dir():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if depth < max_depth and e.name.lower() not in _SKIP_DIRS:
                        stack.append((Path(e.path), depth + 1))
                else:
                    count += 1
                    if count > limit:
                        return
                    yield Path(e.path)
