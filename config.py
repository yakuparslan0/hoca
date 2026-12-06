"""Yapılandırma yükleme: .env + config.yaml -> doğrulanmış dataclass'lar.

Test: ai_tutor klasöründeyken `python -m config`
"""
from __future__ import annotations

import dataclasses
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional, get_type_hints

import yaml
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent
MODES = ("SLOW", "STREET", "EXAM")
PERSONAS = ("SAMIMI", "ESPRILI", "TEKNIK", "OGRETICI", "SINAV")
AVATAR_BODIES = ("orb", "robot", "owl", "mascot")
AVATAR_GLASSES = ("none", "visor", "round", "sunglasses")
AVATAR_HEADWEAR = ("none", "headphones", "cap", "antenna", "hat")
AVATAR_THEMES = ("cyber_blue", "emerald", "purple_neon", "gold_orange")
TTS_VOICES = ("tr-TR-EmelNeural", "tr-TR-AhmetNeural")   # kadın, erkek


class ConfigError(Exception):
    """Kullanıcıya gösterilecek anlaşılır yapılandırma hatası."""


@dataclass
class AppCfg:
    user_name: str = ""
    default_mode: str = "STREET"
    log_level: str = "INFO"
    persona: str = "SAMIMI"           # başlangıç panelinden seçilen kişilik (bkz. PERSONAS)


@dataclass
class CameraCfg:
    enabled: bool = True
    index: int = 0
    width: int = 640
    height: int = 480
    fps: int = 15
    retry_seconds: float = 10.0


@dataclass
class ConfusionCfg:
    w_brow_down: float = 0.45
    w_squint: float = 0.25
    w_brow_up: float = 0.15
    w_lean: float = 0.15
    z_dead: float = 1.5
    z_full: float = 4.0
    enter: float = 0.55
    exit: float = 0.35


@dataclass
class DistractionCfg:
    head_away_z: float = 6.0
    gaze_away_z: float = 6.0
    tau_seconds: float = 3.0
    enter: float = 0.6
    exit: float = 0.35
    ignore_absent_seconds: float = 60.0


@dataclass
class FatigueCfg:
    blink_closed: float = 0.5
    blink_open: float = 0.35
    long_closure_seconds: float = 0.5
    rate_normal: float = 17.0
    rate_high: float = 30.0
    w_rate: float = 0.5
    w_long: float = 0.5
    window_seconds: float = 60.0
    long_window_seconds: float = 120.0
    long_full_count: int = 3
    min_window_seconds: float = 30.0
    enter: float = 0.6
    exit: float = 0.4


@dataclass
class EmotionCfg:
    window_seconds: float = 4.0         # hareketli ortalama penceresi (anlık gürültüyü bastırır)
    long_window_seconds: float = 8.0    # "dalgın" için ekran dışı bakış oranı penceresi
    min_confidence: float = 0.45        # etiketin odaklı'dan ayrılması için gereken skor
    hold_seconds: float = 2.0           # bir etiket en az bu kadar tutulur (titreşimi önler)


@dataclass
class VisionCfg:
    calibration_seconds: float = 8.0
    min_calibration_samples: int = 20
    ema_alpha: float = 0.35
    min_std_blend: float = 0.05
    min_std_angle: float = 3.0
    min_std_gaze: float = 0.08
    min_std_depth: float = 1.0
    confusion: ConfusionCfg = field(default_factory=ConfusionCfg)
    distraction: DistractionCfg = field(default_factory=DistractionCfg)
    fatigue: FatigueCfg = field(default_factory=FatigueCfg)
    emotion: EmotionCfg = field(default_factory=EmotionCfg)


@dataclass
class AudioCfg:
    mic_name_contains: str = ""
    sample_rate: int = 16000
    frame_ms: int = 30
    vad_aggressiveness: int = 2
    silence_ms: int = 700
    preroll_ms: int = 300
    start_frames: int = 4
    noise_calib_seconds: float = 1.0
    noise_gate_multiplier: float = 2.0
    min_gate_rms: float = 150.0
    max_utterance_seconds: float = 30.0
    min_voiced_seconds: float = 0.2
    mute_mic_while_speaking: bool = False
    adaptive_gate: bool = True        # konuşma kapısı ortam gürültüsüne göre sürekli uyarlanır
    noise_adapt_seconds: float = 10.0  # gürültü tabanı hareketli ortalamasının zaman sabiti (yavaş)
    max_gate_rms: float = 2500.0      # çok gürültülü ortamda kapının çıkabileceği üst sınır
    # Yankı koruması: asistan konuşurken/düşünürken kapı bu kat yükselir ve araya girmek için kesintisiz insan sesi gerekir
    echo_gate_multiplier: float = 2.5
    barge_in_ms: int = 450
    barge_in_filler: bool = True      # araya girince kısa insansı tepki ("Efendim?") söylenir


@dataclass
class SttCfg:
    language: str = "tr"
    google_language: str = "tr-TR"
    min_seconds: float = 0.4
    # Whisper'a ipucu: sık kullandığın uygulama/site/terim adlarını buraya ekle, doğru yazıya dökülsün
    hint: str = ("Hoca, Google Chrome, Microsoft Edge, YouTube, YouTube Music, NotebookLM, Visual Studio Code, VS Code, "
                 "GitHub, ChatGPT, Google Drive, Gemini, Spotify, WhatsApp, Gmail, Word, Excel, sekme, pencere, "
                 "şarkı, indirilenler.")


@dataclass
class ModelsCfg:
    api_base: str = "https://api.groq.com/openai/v1"
    chat: str = "llama-3.3-70b-versatile"
    chat_fallback: str = "llama-3.1-8b-instant"
    vision: str = "meta-llama/llama-4-scout-17b-16e-instruct"
    vision_fallback: str = "meta-llama/llama-4-scout-17b-16e-instruct"   # asıl görüntü modeli limitteyse bu denenir
    stt: str = "whisper-large-v3-turbo"
    action: str = "openai/gpt-oss-20b"               # sesli bilgisayar komutlarını araç çağrısına çeviren model
    action_fallback: str = "openai/gpt-oss-120b"


@dataclass
class GroqCfg:
    max_requests_per_minute: int = 25
    connect_timeout: float = 5.0
    read_timeout: float = 30.0
    max_5xx_retries: int = 2
    max_backoff_seconds: float = 60.0


@dataclass
class LlmCfg:
    max_tokens: int = 320
    temperature: float = 0.6
    proactive_max_tokens: int = 90


@dataclass
class TtsCfg:
    voice: str = "tr-TR-EmelNeural"
    sample_rate: int = 24000
    edge_timeout: float = 10.0
    edge_fail_cooldown: float = 30.0
    local_rate_wpm: int = 175
    expressive: bool = True           # edge-tts: cümleler virgüllerden bölünüp doğal duraklar/vurgu ile sentezlenir
    clause_pause_ms: int = 180        # virgül arası kısa nefes
    sentence_pause_ms: int = 320      # cümle sonu nefesi
    rate_pct: int = 0                 # kullanıcının konuşma hızı ayarı (-20..+30), mod hızına eklenir


@dataclass
class ModesCfg:
    slow_rate_pct: int = -15
    street_rate_pct: int = 0
    exam_rate_pct: int = 10


@dataclass
class ProactiveCfg:
    enabled: bool = True
    confusion_seconds: float = 5.0
    distraction_seconds: float = 20.0
    fatigue_seconds: float = 120.0
    idle_seconds: float = 10.0        # yüz ekranda, klavye/fare kullanılmadan geçen süre ("boş boş bakma")
    idle_cooldown: float = 120.0
    confusion_cooldown: float = 90.0
    distraction_cooldown: float = 180.0
    fatigue_cooldown: float = 900.0
    max_cooldown: float = 600.0
    quiet_after_user_speech: float = 15.0
    min_gap_between: float = 20.0
    dnd_minutes: float = 30.0
    feedback_window: float = 90.0


@dataclass
class ScreenCfg:
    always_send: bool = False     # True: ekran her değiştiğinde gönder; False: yalnızca soru ekrana atıf yapınca
    focus_crop: bool = True       # True: imlecin çevresi gerçek çözünürlükte kırpılır (yazılar net okunur)
    focus_width: int = 1440
    focus_height: int = 900
    max_side: int = 1568
    jpeg_quality: int = 80
    max_bytes: int = 4_000_000
    reuse_window_seconds: float = 60.0
    dhash_distance: int = 4
    mask_avatar: bool = True


@dataclass
class ActionsCfg:
    enabled: bool = True              # sesli bilgisayar kontrolü (uygulama aç, pencere geç, kısayol...)
    confirm_risky: bool = True        # kapatma, program çalıştırma, Delete/Alt+F4 vb. önce sesli onay ister


@dataclass
class NotesCfg:
    enabled: bool = True              # ders defteri (notes/YYYY-AA-GG.md)
    auto_log: bool = True             # her soru-cevabı deftere kendiliğinden yaz
    folder: str = "notes"


@dataclass
class MemoryCfg:
    max_turns: int = 10


@dataclass
class HotkeysCfg:
    enabled: bool = True
    pause: str = "f8"
    mode: str = "f9"
    recalibrate: str = "f10"
    ptt: str = "f7"
    quit: str = "ctrl+shift+q"


@dataclass
class AvatarCfg:
    size: int = 260
    margin: int = 24
    fps: int = 60
    per_pixel_alpha: bool = True      # Windows: UpdateLayeredWindow ile piksel başına saydamlık (kenarda koyu halka yok)
    ssaa: int = 3                     # süper-örnekleme: sanal yüzey bu kat büyük çizilip küçültülür (1-4)
    body: str = "orb"                 # AVATAR_BODIES
    glasses: str = "none"             # AVATAR_GLASSES
    headwear: str = "none"            # AVATAR_HEADWEAR
    theme: str = "cyber_blue"         # AVATAR_THEMES


@dataclass
class Config:
    app: AppCfg = field(default_factory=AppCfg)
    camera: CameraCfg = field(default_factory=CameraCfg)
    vision: VisionCfg = field(default_factory=VisionCfg)
    audio: AudioCfg = field(default_factory=AudioCfg)
    stt: SttCfg = field(default_factory=SttCfg)
    models: ModelsCfg = field(default_factory=ModelsCfg)
    groq: GroqCfg = field(default_factory=GroqCfg)
    llm: LlmCfg = field(default_factory=LlmCfg)
    tts: TtsCfg = field(default_factory=TtsCfg)
    modes: ModesCfg = field(default_factory=ModesCfg)
    proactive: ProactiveCfg = field(default_factory=ProactiveCfg)
    screen: ScreenCfg = field(default_factory=ScreenCfg)
    memory: MemoryCfg = field(default_factory=MemoryCfg)
    actions: ActionsCfg = field(default_factory=ActionsCfg)
    notes: NotesCfg = field(default_factory=NotesCfg)
    hotkeys: HotkeysCfg = field(default_factory=HotkeysCfg)
    avatar: AvatarCfg = field(default_factory=AvatarCfg)
    # YAML'dan gelmeyenler (load_config doldurur)
    groq_keys: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    config_path: Optional[Path] = None   # yüklenen config.yaml (kullanıcı adı gibi ayarları geri yazmak için)

    @property
    def root_dir(self) -> Path:
        return ROOT_DIR

    @property
    def models_dir(self) -> Path:
        return ROOT_DIR / "models"

    @property
    def logs_dir(self) -> Path:
        return ROOT_DIR / "logs"


def _coerce(hint: Any, value: Any, path: str) -> Any:
    """Basit tür doğrulaması; yanlış tür için Türkçe hata verir."""
    if hint is bool:
        if not isinstance(value, bool):
            raise ConfigError(f"'{path}' true/false olmalı, bulunan: {value!r}")
        return value
    if hint is int:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
            raise ConfigError(f"'{path}' tam sayı olmalı, bulunan: {value!r}")
        return int(value)
    if hint is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"'{path}' sayı olmalı, bulunan: {value!r}")
        return float(value)
    if hint is str:
        if not isinstance(value, str):
            raise ConfigError(f"'{path}' metin olmalı, bulunan: {value!r}")
        return value
    return value


def _build(cls: Any, data: Any, path: str, warnings: List[str]) -> Any:
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError(f"config.yaml içindeki '{path.rstrip('.')}' bölümü bir sözlük olmalı.")
    hints = get_type_hints(cls)
    names = {f.name for f in dataclasses.fields(cls)}
    for key in data:
        if key not in names:
            warnings.append(f"config.yaml: bilinmeyen ayar '{path}{key}' yok sayıldı.")
    kwargs = {}
    for f in dataclasses.fields(cls):
        if f.name not in data or f.name in ("groq_keys", "warnings", "config_path"):
            continue
        hint = hints[f.name]
        if dataclasses.is_dataclass(hint):
            kwargs[f.name] = _build(hint, data[f.name], f"{path}{f.name}.", warnings)
        else:
            kwargs[f.name] = _coerce(hint, data[f.name], f"{path}{f.name}")
    return cls(**kwargs)


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise ConfigError(msg)


def validate(cfg: Config) -> None:
    """Değer aralıklarını kontrol eder."""
    cfg.app.default_mode = cfg.app.default_mode.upper()
    _require(cfg.app.default_mode in MODES, f"app.default_mode şunlardan biri olmalı: {', '.join(MODES)}")
    _require(1 <= cfg.camera.fps <= 60, "camera.fps 1 ile 60 arasında olmalı.")
    _require(cfg.audio.sample_rate == 16000, "audio.sample_rate şimdilik 16000 olmalı (webrtcvad).")
    _require(cfg.audio.noise_adapt_seconds > 0, "audio.noise_adapt_seconds 0'dan büyük olmalı.")
    _require(cfg.audio.echo_gate_multiplier >= 1.0 and cfg.audio.barge_in_ms >= 0,
             "audio.echo_gate_multiplier en az 1, barge_in_ms negatif olamaz.")
    _require(cfg.audio.max_gate_rms >= cfg.audio.min_gate_rms, "audio.max_gate_rms, min_gate_rms'den küçük olamaz.")
    _require(cfg.audio.frame_ms in (10, 20, 30), "audio.frame_ms 10, 20 veya 30 olmalı.")
    _require(0 <= cfg.audio.vad_aggressiveness <= 3, "audio.vad_aggressiveness 0-3 arasında olmalı.")
    _require(1 <= cfg.audio.start_frames <= 6, "audio.start_frames 1-6 arasında olmalı.")
    _require(0 < cfg.vision.ema_alpha <= 1, "vision.ema_alpha 0 ile 1 arasında olmalı.")
    c, d, f = cfg.vision.confusion, cfg.vision.distraction, cfg.vision.fatigue
    _require(c.exit < c.enter, "vision.confusion.exit, enter'dan küçük olmalı (histerezis).")
    _require(d.exit < d.enter, "vision.distraction.exit, enter'dan küçük olmalı (histerezis).")
    _require(f.exit < f.enter, "vision.fatigue.exit, enter'dan küçük olmalı (histerezis).")
    _require(f.blink_open < f.blink_closed, "vision.fatigue.blink_open, blink_closed'dan küçük olmalı.")
    _require(c.z_full > c.z_dead, "vision.confusion.z_full, z_dead'den büyük olmalı.")
    _require(f.rate_high > f.rate_normal, "vision.fatigue.rate_high, rate_normal'dan büyük olmalı.")
    _require(cfg.groq.max_requests_per_minute >= 1, "groq.max_requests_per_minute en az 1 olmalı.")
    _require(cfg.memory.max_turns >= 2, "memory.max_turns en az 2 olmalı.")
    _require(cfg.screen.max_side >= 256, "screen.max_side en az 256 olmalı.")
    _require(1 <= cfg.screen.jpeg_quality <= 95, "screen.jpeg_quality 1-95 arasında olmalı.")
    _require(cfg.avatar.size >= 120, "avatar.size en az 120 olmalı.")
    _require(1 <= cfg.avatar.ssaa <= 4, "avatar.ssaa 1-4 arasında olmalı.")
    cfg.app.persona = cfg.app.persona.upper()
    _require(cfg.app.persona in PERSONAS, f"app.persona şunlardan biri olmalı: {', '.join(PERSONAS)}")
    _require(-20 <= cfg.tts.rate_pct <= 30, "tts.rate_pct -20 ile +30 arasında olmalı.")
    for field_name, allowed in (("body", AVATAR_BODIES), ("glasses", AVATAR_GLASSES),
                                ("headwear", AVATAR_HEADWEAR), ("theme", AVATAR_THEMES)):
        _require(getattr(cfg.avatar, field_name) in allowed,
                 f"avatar.{field_name} şunlardan biri olmalı: {', '.join(allowed)}")
    for name in ("pause", "mode", "recalibrate", "ptt", "quit"):
        _require(bool(getattr(cfg.hotkeys, name).strip()), f"hotkeys.{name} boş olamaz.")


_PLACEHOLDER_KEYS = {"key1", "key2", "key3", "buraya_anahtar_yaz"}


def parse_keys(raw: str) -> List[str]:
    """Virgülle ayrılmış anahtar listesini temizler (örnek/boş değerleri atar)."""
    keys = []
    for part in (raw or "").split(","):
        k = part.strip().strip('"').strip("'")
        if k and k.lower() not in _PLACEHOLDER_KEYS and " " not in k and k not in keys:
            keys.append(k)
    return keys


def load_config(path: Path | None = None) -> Config:
    """config.yaml ve .env dosyalarını okuyup doğrulanmış Config döndürür."""
    yaml_path = Path(path) if path else ROOT_DIR / "config.yaml"
    load_dotenv(ROOT_DIR / ".env", override=False)
    if not yaml_path.exists():
        raise ConfigError(f"Yapılandırma dosyası bulunamadı: {yaml_path}")
    try:
        data = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"config.yaml okunamadı (YAML hatası): {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("config.yaml en üst düzeyde bir sözlük olmalı.")
    warnings: List[str] = []
    cfg = _build(Config, data, "", warnings)
    validate(cfg)
    cfg.groq_keys = parse_keys(os.environ.get("GROQ_API_KEYS", ""))
    cfg.warnings = warnings
    cfg.config_path = yaml_path
    return cfg


def save_settings(updates: dict, path: Path | None = None) -> None:
    """Başlangıç panelinin seçimlerini config.yaml'a yazar (yalnızca verilen anahtarlar değişir).

    Sıra korunur ve dosyanın CRLF satır sonları aynen sürdürülür. Yazmadan önce sonuç doğrulanır;
    geçersiz değer varsa dosyaya dokunulmaz.
    """
    yaml_path = Path(path) if path else ROOT_DIR / "config.yaml"
    raw = yaml_path.read_bytes().decode("utf-8")
    newline = "\r\n" if "\r\n" in raw else "\n"
    data = yaml.safe_load(raw) or {}
    for section, values in updates.items():
        node = data.setdefault(section, {})
        node.update(values)
    validate(_build(Config, data, "", []))
    text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False)
    tmp = yaml_path.with_suffix(".yaml.tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text.replace("\n", newline))
    os.replace(tmp, yaml_path)


if __name__ == "__main__":
    # Bağımsız test: python -m config
    conf = load_config()
    assert conf.app.default_mode in MODES and conf.app.persona in PERSONAS
    import tempfile

    with tempfile.TemporaryDirectory() as td:       # kaydetme: CRLF korunur, değerler geri okunur
        tmp_yaml = Path(td) / "c.yaml"
        tmp_yaml.write_bytes(b"app:\r\n  user_name: Test\r\ntts:\r\n  voice: a\r\n")
        save_settings({"app": {"persona": "TEKNIK"}, "tts": {"rate_pct": 10}}, tmp_yaml)
        blob = tmp_yaml.read_bytes()
        assert b"\r\n" in blob and b"\n" not in blob.replace(b"\r\n", b"")
        back = load_config(tmp_yaml)
        assert back.app.persona == "TEKNIK" and back.tts.rate_pct == 10 and back.app.user_name == "Test"
        try:
            save_settings({"tts": {"rate_pct": 99}}, tmp_yaml)
        except ConfigError:
            assert load_config(tmp_yaml).tts.rate_pct == 10
        else:
            raise AssertionError("geçersiz hız reddedilmeliydi")
    assert parse_keys("key1, gsk_abc ,gsk_abc,") == ["gsk_abc"]
    print("Yapılandırma yüklendi. Kullanıcı:", conf.app.user_name, "| anahtar sayısı:", len(conf.groq_keys))
    for w in conf.warnings:
        print("UYARI:", w)
