# Hoca — Sesli ve Görüntülü Yapay Zekâ Eğitmen Asistanı

[![CI](https://github.com/yakuparslan0/hoca/actions/workflows/ci.yml/badge.svg)](https://github.com/yakuparslan0/hoca/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Python 3.10–3.12](https://img.shields.io/badge/python-3.10--3.12-blue)

> **EN summary:** *Hoca* is a Turkish-speaking voice + vision study assistant for the desktop. It listens through the
> microphone, sees your screen on demand, estimates confusion / distraction / fatigue from the webcam **locally**
> (MediaPipe), speaks with edge-tts and can control the PC by voice. Common commands are parsed locally; everything
> else is routed to Groq-hosted LLMs. Windows 10/11 is the primary target; no GPU required. MIT licensed.

Hoca, ders çalışırken yanında duran, Türkçe konuşan bir öğretmen asistanıdır:

- **Kamerayı izler** (yerelde): yüz ifadesi, baş yönü ve bakıştan kafa karışıklığı, odak kaybı ve yorgunluk skorları çıkarır.
- **Ekranı görür**: soru anında ekran görüntüsünü alıp ders notunu/kodu anlar.
- **Mikrofondan dinler** ve sesli cevap verir (Groq Whisper + LLM + edge-tts).
- Masaüstünde Jarvis tarzı holografik bir **avatar** ile durumunu gösterir.
- **Bilgisayarı sesle kullanır**: uygulama/pencere/web, kısayol tuşları, yazı yazma, medya, hatırlatıcılar.

Hedef: Windows 10/11, Python 3.10–3.12, GPU gerekmez. Linux/macOS için de yazıldı ancak Windows kadar test edilmedi.

## Öne çıkan özellikler

- **Başlangıç Paneli & Avatar Stüdyosu:** Asistan başlamadan önce Tkinter paneli açılır; kullanıcı adı, kişilik
  (Teknik / Samimi / Esprili / Öğretici / Sınav), ses ve konuşma hızı, kamera/proaktif uyarı anahtarları ve avatarın
  gövde, gözlük, başlık, renk teması canlı önizlemeyle seçilir. Seçimler `config.yaml`'a yazılır.
- **MediaPipe + Qwen Vision kamera analizi:** MediaPipe FaceLandmarker ile kişisel kalibrasyonlu, z-skor tabanlı
  kafa karışıklığı / odak kaybı / yorgunluk skorları (tamamen yerel). Kendini sorduğunda tek bir kare görüntü modeline
  (varsayılan `qwen/qwen3.8-27b`) gönderilir.
- **3 kademeli UI/Vision tıklama:** "… yazısına tıkla" komutu önce Windows UI Automation ile, olmazsa tarayıcıda
  Ctrl+F dizisiyle, o da olmazsa ekran görüntüsünden görsel koordinat bularak tıklar.
- **Adaptif mikrofon eşiği:** webrtcvad + ortam gürültüsüne göre otomatik ayarlanan enerji kapısı; varsayılan giriş
  cihazı değişirse (kulaklık takıp çıkarma) akış kendiliğinden yeni cihaza geçer. F10 ile yeniden kalibre edilir.
- **Günlük ders defteri:** Her soru-cevap `notes/YYYY-AA-GG.md` dosyasına yazılır; "bunu not al" ile yıldızlanır,
  "bugün ne çalıştık?" ile sesli tekrar yapılır.
- **Proaktif yardım:** Kafan karışırsa, dikkatin dağılırsa veya yorulursan (bekleme süreleriyle) nazikçe konuşur.
- **Çoklu API anahtarı:** round-robin, 429'da otomatik sıradaki anahtara geçiş.

## Ekran görüntüleri

<p align="center">
  <img src="docs/screenshots/launcher-panel.png" alt="Hoca Başlangıç Paneli ve Avatar Stüdyosu" width="720"><br>
  <em>Başlangıç Paneli: kişilik, ses, kamera/proaktif anahtarları ve canlı önizlemeli Avatar Stüdyosu</em>
</p>

<p align="center">
  <img src="docs/screenshots/avatar-hud.png" alt="Hoca avatarı konuşurken" width="260"><br>
  <em>Masaüstü avatarı (konuşuyor durumu)</em>
</p>

## Mimari

```
Mikrofon ─┐                                   ┌─> TTS (edge-tts) ─> Oynatıcı
Kamera ───┼─> EventBus ─> BrainWorker ────────┤
Hotkeys ──┘   (thread-safe  │   ▲             └─> Avatar (PyGame)
              kuyruklar)    │   │ SharedState (kilitli anlık durum)
                            ▼   │
              Yerel komut çözücü (local_parser) ──çözemezse──> Groq LLM / Action Router
```

- **EventBus + SharedState:** Tüm worker'lar ayrı thread'dir; yalnızca tipli olaylar (EventBus) ve kilitli tek bir
  durum nesnesi (SharedState) üzerinden konuşur. Ana thread yalnızca avatarı çizer.
- **Worker yapısı:** Ortak taban sınıf yakalanmamış istisnada loglar ve en fazla 3 kez yeniden başlatır. Kamera yoksa
  sesli mod, mikrofon yoksa yalnızca proaktif mod sürer.
- **Hibrit yönlendirme:** Sık Türkçe komutlar ("Chrome'u aç", "sesi kıs", "25 dk sonra hatırlat"…) önce **yerel komut
  çözücüde** (`actions/local_parser.py`) modele sorulmadan çalışır. Çözülemeyen komut benzeri cümleler Groq
  planlayıcı modeline (`models.action`) araç listesiyle gider ve adım adım yürütülür (`actions/router.py`); ders
  soruları sohbet modeline (`models.chat`) gider. Model yalnızca kayıtlı eylemleri çağırabilir.
- **Riskli işlemlerde sesli onay:** program/betik çalıştırma, Delete tuşu ve terminale yazma önce "evet/hayır" ister.

## Kurulum

Gereksinimler: Python 3.10–3.12, bir mikrofon (kamera isteğe bağlı), bir veya daha fazla [Groq API anahtarı](https://console.groq.com/keys) (ücretsiz katman yeterli).

**Windows (önerilen)**

1. Depoyu indir: `git clone https://github.com/yakuparslan0/hoca.git && cd hoca`
2. `run.bat` dosyasına çift tıkla. İlk çalıştırmada sanal ortam oluşturur ve bağımlılıkları kurar (birkaç dakika).
3. `.env` yoksa `.env.example`'dan oluşturulur ve seni uyarır. `.env` içine kendi anahtarlarını yaz:
   ```
   GROQ_API_KEYS=gsk_your_key_1,gsk_your_key_2
   ```
4. `run.bat` dosyasını tekrar çalıştır. İlk açılışta yüz modeli (~4 MB) bir kez indirilip `models/` altına konur.
5. Başlangıç Paneli'nde adını ve tercihlerini seç, **Asistanı Başlat**'a bas. İlk birkaç saniye **kalibrasyon**: ekrana nötr bir yüzle bak.

**Manuel / macOS / Linux**

```bash
python3 -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                   # anahtarlarını yaz
python main.py --check                                 # kurulum sağlık kontrolü
python main.py
```

Linux/macOS için `./run.sh` aynı adımları otomatikleştirir.

## Kısayollar (`config.yaml` → `hotkeys`)

| Tuş | İşlev |
|---|---|
| **F7** (basılı tut) | Bas-konuş (VAD yerine) |
| **F8** | İzlemeyi duraklat/sürdür (kamera ve mikrofon tamamen kapanır) |
| **F9** | Modu değiştir (Tane Tane → Samimi → Sınav/Özet) |
| **F10** | Yeniden kalibre et |
| **Ctrl+Shift+Q** | Çıkış |

## Test

Donanım gerektirmeyen birim testleri, `ai_tutor` klasöründeyken:

```bash
python -m config && python -m brain.text_utils && python -m brain.prompts \
  && python -m actions.local_parser && python -m actions.router && python -m sensors.emotion_profiler
```

Çoğu modül kendi `python -m <paket.modül>` testini taşır. Aynı testler GitHub Actions'ta (Linux + Windows) çalışır.

## Güvenlik ve gizlilik

Ayrıntılar için [SECURITY.md](SECURITY.md). `.env` dosyası asla commit edilmez; sızan anahtarı hemen Groq Console'dan iptal et.

## Komut satırı

| Komut | Ne yapar |
|---|---|
| `python main.py` | Uygulamayı başlatır |
| `python main.py --check` | Python sürümü, paketler, kamera, mikrofon, hoparlör (bip), API anahtarları, modeller ve edge-tts için ✔/✘ tablosu basar |
| `python main.py --list-devices` | Ses giriş/çıkış cihazlarını indeksleriyle listeler |
| `python main.py --debug` | Yer işaretleri ve canlı skorlarla ayrı bir kamera penceresi açar (eşik ayarı için) |

Avatarı sol tuşla sürükleyerek taşıyabilirsin.

## Sesli komutlar (LLM'e gitmeden yerelde yakalanır)

- "yavaş anlat" / "tane tane" → **Tane Tane** modu (adım adım, hız −%15)
- "samimi mod" → **Samimi** mod
- "özet geç" / "sınav modu" → **Sınav/Özet** modu (en fazla 3 cümle, hız +%10)
- "beni rahatsız etme" → proaktif konuşmalar 30 dk kapanır
- Proaktif bir soru sonrası "yok, iyiyim" → o akışın bekleme süresi iki katına çıkar

## Kulaklık / mikrofon seçimi

3,5 mm TRRS kulaklık yazılımda ayrı bir tür olarak görünmez; işletim sisteminin giriş cihazı adıyla seçilir.
`python main.py --list-devices` ile cihaz adlarına bak ve `config.yaml` içinde adının bir parçasını yaz:

```yaml
audio:
  mic_name_contains: "Headset"   # veya "P2961"; büyük/küçük harf fark etmez
```

Bulunamazsa sistem varsayılanı kullanılır ve log'a yazılır. **Hoparlör** kullanıyorsan asistanın kendi sesini soru sanmaması için `mute_mic_while_speaking: true` yap (bu durumda konuşurken araya girme çalışmaz).

## Gizlilik — ağa tam olarak ne gider?

- **Kamera kareleri asla diske yazılmaz.** Yüz analizi (MediaPipe) tamamen bu bilgisayarda yapılır; yalnızca sayısal skorlar üretilir. Kare ağa **yalnızca sen açıkça kendini/odanı sorarsan** ("beni görüyor musun?") görüntü modeline gönderilir.
- Ağa (Groq, gerekirse Google STT yedeği) yalnızca şunlar gider:
  1. **Ses dökümü için ses parçası** (konuştuğun cümle),
  2. **Soru metni**,
  3. **Soru anındaki (veya proaktif tetik anındaki) ekran görüntüsü** (avatar penceresi maskelenir),
  4. Kamerayla ilgili açık bir soru sorarsan **tek bir kamera karesi**.
- Konuşma sentezi için asistanın söylediği cümleler edge-tts (Microsoft) servisine gider.
- Log dosyasına (`logs/tutor.log`) API anahtarı (yalnızca son 4 karakter), ses kaydı veya ekran görüntüsü **yazılmaz**.
- **Ekranda parola, banka bilgisi veya özel bir şey varken F8 ile izlemeyi duraklatmanı öneririz.** Duraklatınca kamera, mikrofon ve ekran yakalama tamamen durur.

## Nasıl çalışır?

- Ana thread yalnızca PyGame avatarını çizer. Kamera/MediaPipe, mikrofon/VAD, beyin (STT→LLM→TTS), sentez ve ses çalma ayrı worker thread'lerdedir; yalnızca thread-safe bir olay kuyruğuyla (EventBus) konuşurlar.
- Bir worker çökerse loglanır ve en fazla 3 kez yeniden başlatılır. Kamera yoksa sesli mod, mikrofon yoksa yalnızca proaktif mod sürer; internet yoksa avatar kırmızıya döner ve 10 sn'de bir yeniden denenir.
- **Proaktif akışlar:** 5 sn kesintisiz kafa karışıklığı (ekrana bakıp tek cümlelik soru), 20 sn odak kaybı (nazik hatırlatma), 2 dk yorgunluk (mola önerisi). Yalnızca asistan boştayken, son 15 sn içinde konuşmadıysan ve bekleme süreleri (90 sn / 3 dk / 15 dk) dolmuşsa tetiklenir.
- **API anahtarları:** round-robin; 429'da `retry-after` kadar dinlendirilir ve sıradaki anahtara geçilir (kesinti fark edilmez, log'da görünür); 401/403'te anahtar oturum boyunca devre dışı kalır.
- Açılışta Groq model listesi çekilir; config'teki bir model artık yoksa Türkçe uyarı verilir ve aynı türden benzer bir modele geçilir.

## Sorun giderme

| Belirti | Çözüm |
|---|---|
| `python main.py --check` ile başla | Hangi parçanın bozuk olduğunu tablo gösterir |
| Kamera açılmıyor | Başka uygulama kullanıyor olabilir; `camera.index` değerini 1 yapıp dene. Uygulama kamerasız sesli modda çalışır |
| Mikrofon yanlış cihaz | `--list-devices` → `audio.mic_name_contains` |
| Hiç ses gelmiyor | Windows çıkış cihazını kontrol et; `--check` bip çalar. edge-tts erişilemiyorsa çevrimdışı ses (pyttsx3) devreye girer, Türkçe sesi yoksa İngilizce okuyabilir |
| Asistan kendi sesini duyup cevaplıyor | Hoparlör kullanıyorsan `mute_mic_while_speaking: true` |
| Çok sık / hiç proaktif soru | `vision.confusion.enter`, `z_dead`, `z_full` değerlerini `--debug` penceresine bakarak ayarla |
| Avatar etrafında koyu kenar | Renk anahtarlı saydamlığın doğal sonucu; koyu duvar kâğıdında görünmez |
| `edge-tts` 403 hatası | Microsoft servisi zaman zaman değişir: `pip install -U edge-tts` ve `requirements.txt` sürümünü güncelle |
| Bir model "Groq'ta artık yok" uyarısı | `config.yaml` içindeki `models.*` adını Groq'un güncel listesine göre değiştir |
| Kurulumda `mediapipe`/`numpy` çakışması | `opencv-python` kurma; `requirements.txt` zaten `opencv-contrib-python` kullanır. Sanal ortamı silip `run.bat`'ı yeniden çalıştır |

## Dosya yapısı

```
ai_tutor/
├── main.py            giriş noktası (--check, --list-devices, --debug)
├── config.py / config.yaml / .env.example
├── core/              events (EventBus), shared_state, state_machine, worker (yeniden başlatmalı thread tabanı), hotkeys
├── sensors/           camera (+VisionWorker), face_analyzer, screen, microphone (+VAD, MicrophoneWorker)
├── brain/             key_manager, groq_client, stt, prompts, memory, text_utils, brain_worker
├── output/            tts (+TtsWorker), player (+PlayerWorker), avatar
└── utils/             logger, selfcheck
```

Her modülün altında `python -m <paket.modül>` ile çalışan küçük bir bağımsız test vardır (örn. `python -m core.state_machine`).

## Sesli bilgisayar kontrolü

Hoca'ya bilgisayarda iş yaptırabilirsin. Örnekler:

| Söylediğin | Ne olur |
|---|---|
| "Chrome'u aç", "Word'ü başlat" | Başlat menüsündeki uygulama açılır |
| "VS Code'a geç", "Chrome penceresine geç" | Açık pencere öne gelir |
| "Bu pencereyi küçült / tam ekran yap / kapat" | Pencere kontrolü |
| "İndirilenler klasörünü aç", "ödev.docx dosyasını aç" | Klasör/dosya açılır (program/betik çalıştırma onay ister) |
| "YouTube'da türev konu anlatımı ara", "Gmail'i aç" | Tarayıcıda arama/site |
| "Yeni sekme aç", "Kaydet", "Geri al", "Aşağı kaydır" | Aktif uygulamada kısayol tuşları |
| "Şunu yaz: ..." | İmlecin olduğu yere yazı yazar (Enter'a basmaz) |
| "Sesi biraz kıs", "Şarkıyı durdur", "Sonraki şarkı" | Medya ve ses tuşları |
| "YouTube'dan Koray Avcı çal" | YouTube'da arar, ilk videoyu doğrudan açar |
| "Sayfada Diferansiyel Denklemler yazısına tıkla" | Tarayıcı sayfasındaki bağlantıya/düğmeye yazısıyla tıklar |
| "YouTube'u kapat" | Yalnızca o sekmeyi kapatır; "Chrome'u kapat" bütün pencereyi kapatır |
| "Chrome'u aç, YouTube'a gir ve ... ara" | Çok adımlı istekler adım adım, her adımın sonucu kontrol edilerek yapılır |
| "Seçtiğim kısmı açıkla", "Kopyaladığım metni özetle" | Seçili/panodaki metin birebir okunur (görüntüden tahmin edilmez) |
| "Neler yapabilirsin?" | Kısa yetenek özeti |
| "25 dakika sonra mola vermemi hatırlat" | Sesli hatırlatıcı / pomodoro |
| "Ekranı kilitle" | Windows ekran kilidi |
| "Asistanı kapat", "Kendini kapat" | Hoca vedalaşır ve kapanır |

Komut gibi görünen cümleler ayrı bir planlayıcı modele (`models.action`) gider; ders soruları her zamanki gibi cevaplanır.
**Güvenlik:** Hoca yalnızca `actions/desktop.py` içinde tanımlı işlemleri yapabilir; serbest komut çalıştırma ve dosya
silme yoktur. Yalnızca program/betik çalıştırma, Delete tuşu ve terminale yazma önce sesli onay ister
("evet" / "hayır"). Tüm işlemler `logs/tutor.log` dosyasına yazılır. Kapatmak için: `actions.enabled: false`.

## Ders defteri

Her soru-cevap `notes/YYYY-AA-GG.md` dosyasına kendiliğinden yazılır (yalnızca bu bilgisayarda).
- "Bunu not al" -> son cevap yıldızlı not olarak işaretlenir ("Not al: zincir kuralı önemli" de olur)
- "Notlarımı aç" -> bugünün defteri açılır
- "Bugün ne çalıştık?" -> günün kısa sesli tekrarı ve küçük bir tekrar sorusu
