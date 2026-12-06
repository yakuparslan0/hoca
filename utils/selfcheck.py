"""`python main.py --check`: ortamı sırayla sınar ve ✔/✘ tablosu basar.

Sınananlar: Python sürümü, paket içe aktarımları, kamera, mikrofon, hoparlör (kısa bip), her API anahtarının
geçerliliği, config'teki modellerin Groq listesinde varlığı, edge-tts erişimi, yüz modeli dosyası.
Kamera karesi ve ses kaydı hiçbir yere kaydedilmez.

Test: ai_tutor klasöründeyken `python -m utils.selfcheck`
"""
from __future__ import annotations

import importlib
import sys
from typing import Callable, List, Tuple

from config import Config
from utils.logger import mask_key

Row = Tuple[str, bool, str]

_IMPORTS = [
    ("numpy", "numpy"), ("cv2", "opencv-contrib-python"), ("mediapipe", "mediapipe"), ("mss", "mss"),
    ("PIL", "Pillow"), ("sounddevice", "sounddevice"), ("webrtcvad", "webrtcvad-wheels"),
    ("speech_recognition", "SpeechRecognition"), ("httpx", "httpx"), ("edge_tts", "edge-tts"),
    ("miniaudio", "miniaudio"), ("pyttsx3", "pyttsx3"), ("pygame", "pygame"), ("pynput", "pynput"),
    ("dotenv", "python-dotenv"), ("yaml", "PyYAML"),
]


def _guard(rows: List[Row], name: str, fn: Callable[[], Tuple[bool, str]]) -> None:
    try:
        ok, detail = fn()
    except Exception as exc:  # her kontrol bağımsız çökebilir
        ok, detail = False, f"{type(exc).__name__}: {exc}"
    rows.append((name, ok, detail))


def check_python() -> Tuple[bool, str]:
    v = sys.version_info
    ok = (3, 10) <= (v.major, v.minor) <= (3, 12)
    return ok, f"Python {v.major}.{v.minor}.{v.micro}" + ("" if ok else " (3.10-3.12 öneriliyor)")


def check_imports() -> Tuple[bool, str]:
    missing = []
    for module, pip_name in _IMPORTS:
        try:
            importlib.import_module(module)
        except Exception:
            missing.append(pip_name)
    if missing:
        return False, "eksik/bozuk: " + ", ".join(missing) + "  -> pip install -r requirements.txt"
    return True, f"{len(_IMPORTS)} paket tamam"


def check_camera(cfg: Config) -> Tuple[bool, str]:
    if not cfg.camera.enabled:
        return True, "config'te kapalı (yalnızca sesli mod)"
    from sensors.camera import Camera

    cam = Camera(cfg.camera)
    try:
        if not cam.open():
            return False, f"kamera #{cfg.camera.index} açılamadı (uygulama yine de sesli modda çalışır)"
        frame = cam.read()
        return frame is not None, f"{frame.shape[1]}x{frame.shape[0]}" if frame is not None else "kare okunamadı"
    finally:
        cam.release()


def check_mic(cfg: Config) -> Tuple[bool, str]:
    import sounddevice as sd

    from sensors.microphone import find_input_device, rms_of

    device, desc = find_input_device(cfg.audio.mic_name_contains)
    with sd.RawInputStream(samplerate=cfg.audio.sample_rate, channels=1, dtype="int16", device=device) as stream:
        data, _ = stream.read(int(cfg.audio.sample_rate * 0.3))
    return True, f"{desc}, seviye RMS={rms_of(bytes(data)):.0f}"


def check_speaker() -> Tuple[bool, str]:
    import numpy as np
    import sounddevice as sd

    sr = 24000
    tone = (np.sin(2 * np.pi * 660 * np.arange(int(sr * 0.25)) / sr) * 6000).astype(np.int16)
    sd.play(tone, sr)
    sd.wait()
    return True, "kısa bip çalındı (duydun mu?)"


def check_keys_and_models(cfg: Config) -> List[Row]:
    import httpx

    rows: List[Row] = []
    if not cfg.groq_keys:
        return [("API anahtarları", False, ".env içinde GROQ_API_KEYS boş (bkz. .env.example)")]
    valid_ids: List[str] = []
    for key in cfg.groq_keys:
        label = f"API anahtarı {mask_key(key)}"
        try:
            resp = httpx.get(f"{cfg.models.api_base}/models", headers={"Authorization": f"Bearer {key}"}, timeout=10.0)
            if resp.status_code == 200:
                rows.append((label, True, "geçerli"))
                if not valid_ids:
                    valid_ids = [d["id"] for d in resp.json().get("data", [])]
            elif resp.status_code == 429:
                rows.append((label, True, "geçerli ama şu an limitte (429)"))
            else:
                rows.append((label, False, f"HTTP {resp.status_code}"))
        except httpx.HTTPError as exc:
            rows.append((label, False, f"ağ hatası: {type(exc).__name__}"))
    if valid_ids:
        for attr in ("chat", "chat_fallback", "vision", "stt"):
            name = getattr(cfg.models, attr)
            present = name in valid_ids
            rows.append((f"model {attr}", present,
                         name if present else f"'{name}' Groq listesinde yok; çalışırken benzeri seçilir, config'i güncelle"))
    else:
        rows.append(("model listesi", False, "alınamadı (geçerli anahtar/ağ yok)"))
    return rows


def check_edge_tts(cfg: Config) -> Tuple[bool, str]:
    from output.tts import TtsEngine

    data = TtsEngine(cfg.tts)._edge("Merhaba", 0)
    return len(data) > 500, f"{cfg.tts.voice}, {len(data) // 1024} KB ses alındı"


def check_face_model(cfg: Config) -> Tuple[bool, str]:
    path = cfg.models_dir / "face_landmarker.task"
    if path.exists():
        return True, f"mevcut ({path.stat().st_size // 1024} KB)"
    return True, "henüz yok; ilk çalıştırmada otomatik indirilecek"


def run_selfcheck(cfg: Config) -> bool:
    rows: List[Row] = []
    _guard(rows, "Python sürümü", check_python)
    _guard(rows, "Paket içe aktarımları", check_imports)
    _guard(rows, "Kamera", lambda: check_camera(cfg))
    _guard(rows, "Mikrofon", lambda: check_mic(cfg))
    _guard(rows, "Hoparlör", check_speaker)
    try:
        rows.extend(check_keys_and_models(cfg))
    except Exception as exc:
        rows.append(("API/model kontrolü", False, f"{type(exc).__name__}: {exc}"))
    _guard(rows, "edge-tts erişimi", lambda: check_edge_tts(cfg))
    _guard(rows, "Yüz modeli dosyası", lambda: check_face_model(cfg))

    print()
    for name, ok, detail in rows:
        print(f" {'✔' if ok else '✘'}  {name:<30} {detail}")
    failed = [r for r in rows if not r[1]]
    print()
    print("Hepsi tamam." if not failed else f"{len(failed)} kontrol başarısız (yukarıya bak).")
    return not failed


if __name__ == "__main__":
    ok, detail = check_python()
    print(detail)
    assert isinstance(ok, bool)
    rows_test: List[Row] = []
    _guard(rows_test, "çöken kontrol", lambda: (_ for _ in ()).throw(RuntimeError("deneme")))
    assert rows_test[0][1] is False and "RuntimeError" in rows_test[0][2]
    print("selfcheck testi geçti (tam kontrol için: python main.py --check).")
