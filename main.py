"""Hoca — ses ve vizyon güçlü yapay zeka eğitmen asistanı. Tek giriş noktası.

Kullanım:
  python main.py                 başlangıç panelini aç, "Asistanı Başlat" ile uygulamayı başlat
  python main.py --no-launcher   paneli atla, config.yaml'daki ayarlarla doğrudan başlat
  python main.py --check         ortam öz-testi (✔/✘ tablosu)
  python main.py --list-devices  ses giriş/çıkış cihazlarını indeksleriyle listele
  python main.py --debug         kamera + yer işaretleri + canlı skorlar için ayrı OpenCV penceresi

Test: ai_tutor klasöründeyken `python -m main --list-devices`
"""
from __future__ import annotations

import argparse
import sys
import threading


def _prepare_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # ✔/✘ ve Türkçe karakterler için
        except Exception:
            pass


def _enable_dpi_awareness() -> None:
    """Windows: mss, pynput ve pygame aynı (fiziksel) piksel koordinatlarını kullansın."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def list_devices(cfg) -> None:
    import sounddevice as sd

    from sensors.microphone import find_input_device

    print("Giriş (mikrofon) cihazları:")
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    try:
        default_in = sd.default.device[0]
    except Exception:
        default_in = None
    for idx, dev in enumerate(devices):
        if dev["max_input_channels"] > 0:
            mark = "  <- sistem varsayılanı" if idx == default_in else ""
            print(f"  #{idx:<3} {dev['name']}  [{hostapis[dev['hostapi']]['name']}]{mark}")
    print("\nÇıkış (hoparlör/kulaklık) cihazları:")
    for idx, dev in enumerate(devices):
        if dev["max_output_channels"] > 0:
            print(f"  #{idx:<3} {dev['name']}  [{hostapis[dev['hostapi']]['name']}]")
    _, desc = find_input_device(cfg.audio.mic_name_contains)
    print(f"\nconfig.yaml audio.mic_name_contains = {cfg.audio.mic_name_contains!r} -> seçilecek: {desc}")


def apply_launcher_choices(cfg, choices: dict, config_path):
    """Panel seçimlerini config.yaml'a yazar ve yapılandırmayı yeniden yükler (yazılamazsa bellekte uygular)."""
    from config import ConfigError, load_config, save_settings
    from utils.logger import get_logger

    log = get_logger("main")
    try:
        save_settings(choices, config_path)
        return load_config(config_path)
    except (ConfigError, OSError) as exc:
        log.warning("Panel ayarları config.yaml'a kaydedilemedi (%s); bu oturumda yine de uygulanacak.", exc)
        for section, values in choices.items():
            for key, value in values.items():
                setattr(getattr(cfg, section), key, value)
        return cfg


def run_app(cfg, debug: bool) -> None:
    from actions.factory import build_assistant_tools
    from brain.brain_worker import BrainWorker
    from brain.groq_client import GroqClient
    from brain.key_manager import ApiKeyManager
    from brain.memory import ConversationMemory
    from brain.stt import Transcriber
    from core.activity import InputActivityMonitor
    from core.events import EventBus
    from core.hotkeys import GlobalHotkeys
    from core.shared_state import Mode, SharedState
    from core.state_machine import StateWorker
    from output.avatar import Avatar
    from output.tts import TtsWorker
    from sensors.camera import VisionWorker
    from sensors.microphone import MicrophoneWorker
    from sensors.screen import ScreenCapture
    from utils.logger import get_logger

    log = get_logger("main")
    stop = threading.Event()
    bus = EventBus()
    shared = SharedState(Mode(cfg.app.default_mode))

    keys = ApiKeyManager(cfg.groq_keys, cfg.groq.max_backoff_seconds)
    if not cfg.groq_keys:
        log.error("GROQ_API_KEYS boş: yapay zeka yanıtları çalışmaz. .env dosyasını doldur (bkz. README).")
    client = GroqClient(cfg, keys, stop)
    memory = ConversationMemory(cfg.memory.max_turns)
    tools = build_assistant_tools(cfg, client, shared)      # bilgisayar komutları, hatırlatıcılar, ders defteri

    # StateWorker en başta: açılış olaylarını (kalibrasyon, cihaz durumu) kaçırmasın
    workers = [
        StateWorker(cfg, bus, shared, stop),
        TtsWorker(cfg, bus, shared, stop),          # sentez + hoparlörden doğrudan çalma
        BrainWorker(cfg, bus, shared, stop, client, Transcriber(client, cfg.stt), ScreenCapture(cfg.screen, shared), memory,
                    actions=tools.router, notebook=tools.notebook, reminders=tools.reminders,
                    selection_fn=tools.selection_fn),
        MicrophoneWorker(cfg, bus, shared, stop),
        VisionWorker(cfg, bus, shared, stop, debug=debug),
    ]
    hotkeys = GlobalHotkeys(cfg.hotkeys, bus) if cfg.hotkeys.enabled else None
    activity = InputActivityMonitor(shared)
    avatar = Avatar(cfg, shared, bus)

    log.info("Bilgisayar komutları: %s | Ders defteri: %s", "açık" if tools.router else "kapalı",
             tools.notebook.folder if tools.notebook else "kapalı")
    log.info("Hoca başlıyor. Kısayollar: duraklat=%s mod=%s kalibre=%s bas-konuş=%s çıkış=%s",
             cfg.hotkeys.pause, cfg.hotkeys.mode, cfg.hotkeys.recalibrate, cfg.hotkeys.ptt, cfg.hotkeys.quit)
    try:
        for w in workers:
            w.start()
        if hotkeys:
            hotkeys.start()
        activity.start()
        avatar.run(stop)            # ana thread: PyGame döngüsü (çıkışa kadar)
    except KeyboardInterrupt:
        log.info("Ctrl+C alındı, kapatılıyor...")
    finally:
        stop.set()
        if hotkeys:
            hotkeys.stop()
        activity.stop()
        for w in workers:
            if w.is_alive():
                w.join(timeout=3.0)
        client.close()
        log.info("Kapandı.")


def main(argv=None) -> int:
    _prepare_console()
    parser = argparse.ArgumentParser(description="Hoca — sesli ve görüntülü yapay zeka eğitmen asistanı")
    parser.add_argument("--check", action="store_true", help="ortam öz-testini çalıştır")
    parser.add_argument("--list-devices", action="store_true", help="ses cihazlarını listele")
    parser.add_argument("--no-launcher", action="store_true", help="başlangıç panelini atla")
    parser.add_argument("--debug", action="store_true", help="kamera hata ayıklama penceresi")
    parser.add_argument("--config", default=None, help="config.yaml yolu (varsayılan: yanındaki dosya)")
    args = parser.parse_args(argv)

    from config import ConfigError, load_config
    from utils.logger import setup_logging

    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"Yapılandırma hatası: {exc}", file=sys.stderr)
        return 2
    setup_logging(cfg.logs_dir, cfg.app.log_level)
    from utils.logger import get_logger

    for warning in cfg.warnings:
        get_logger("config").warning(warning)

    _enable_dpi_awareness()
    if args.list_devices:
        list_devices(cfg)
        return 0
    if args.check:
        from utils.selfcheck import run_selfcheck

        return 0 if run_selfcheck(cfg) else 1
    if not args.no_launcher:
        from ui.launcher import run_launcher

        choices = run_launcher(cfg)
        if choices is None:                      # panel "Asistanı Başlat" olmadan kapatıldı
            return 0
        cfg = apply_launcher_choices(cfg, choices, args.config)
    run_app(cfg, args.debug)
    return 0


if __name__ == "__main__":
    sys.exit(main())
