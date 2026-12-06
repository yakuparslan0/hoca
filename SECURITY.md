# Güvenlik Politikası

## Veri işleme özeti

Hoca bir masaüstü uygulamasıdır; sunucu tarafı yoktur. Verilerin nereye gittiği:

| Veri | İşlenme yeri | Ağa gider mi? |
|---|---|---|
| **Kamera kareleri** | Yerelde (MediaPipe); yalnızca sayısal skorlar üretilir | Hayır — tek istisna: kendini/odanı açıkça sorarsan (örn. "beni görüyor musun?") **tek bir kare** Groq görüntü modeline gider. Kareler diske yazılmaz |
| **Mikrofon sesi** | Konuşma bölütleme (VAD) yerelde | Yalnızca bitmiş bir konuşma parçası Groq Whisper'a (yedek olarak Google STT) gönderilir. Sürekli yayın yoktur; ses diske yazılmaz |
| **Ekran görüntüsü** | Yerelde alınır (avatar penceresi maskelenir) | Yalnızca ekranla ilgili bir soru sorduğunda veya proaktif tetikte Groq görüntü modeline gider |
| **Metin / sorular** | — | Groq API'ye gider |
| **Asistanın cevabı** | — | Seslendirme için edge-tts (Microsoft) servisine gider |
| **Ders defteri, loglar** | Yalnızca bu bilgisayarda (`notes/`, `logs/`) | Hayır |

Kamera, mikrofon ve ekran yakalamayı **F8** ile istediğin an tamamen durdurabilirsin; ekranda parola, banka veya özel
içerik varken duraklatman önerilir. Kamerayı Başlangıç Paneli'nden veya `camera.enabled: false` ile kapatabilirsin.

## Sistem işlemleri ve onay

- Model yalnızca `actions/desktop.py` içinde kayıtlı eylemleri çağırabilir. Serbest shell komutu ve dosya silme yoktur.
- Program/betik çalıştırma, Delete tuşu ve terminale yazma gibi kritik işlemler **sesli onay** ister ("evet" / "hayır").
- Tüm eylemler `logs/tutor.log` dosyasına kısa bir satırla yazılır. Hepsini kapatmak için `actions.enabled: false`.

## API anahtarı güvenliği — önerilen uygulamalar

1. Anahtarları yalnızca `.env` dosyasında tut (`GROQ_API_KEYS=...`). `.env` `.gitignore` içindedir; **asla commit etme**.
   `.env.example` yalnızca sahte yer tutucu içermelidir.
2. Anahtarı sohbete, issue'ya, ekran görüntüsüne veya loga yapıştırma. Uygulama loglarda anahtarın yalnızca son 4 karakterini yazar.
3. Bir anahtarın sızdığından şüphelenirsen hemen [Groq Console](https://console.groq.com/keys)'dan iptal edip yenisini oluştur. Git geçmişinden silmek yetmez; sızan anahtar yanmış sayılır.
4. Her kullanıcı/makine için ayrı anahtar kullan; anahtarı paylaşılan klasörlerde (OneDrive vb.) bekletme.
5. Yayın öncesi `git log -p | grep gsk_` gibi bir kontrolle geçmişte anahtar kalmadığını doğrula.

## Güvenlik açığı bildirme

Bir güvenlik açığı bulduysan lütfen **herkese açık issue açma**. GitHub'daki *Security → Report a vulnerability*
(özel güvenlik danışmanlığı) özelliğini kullan veya depo sahibine (`yakuparslan0`) GitHub üzerinden özel olarak ulaş.
Bildirimde etkilenen sürümü, tekrar adımlarını ve olası etkiyi yaz. Mümkün olan en kısa sürede dönüş yapılır.

## Desteklenen sürümler

| Sürüm | Destek |
|---|---|
| 1.0.x | ✅ |
