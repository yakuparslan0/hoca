"""Persona, üç öğretim modu ve proaktif şablonlar.

Test: ai_tutor klasöründeyken `python -m brain.prompts`
"""
from __future__ import annotations

from typing import Any, Dict

from core.shared_state import Mode

MODE_LABELS: Dict[Mode, str] = {
    Mode.SLOW: "Tane Tane",
    Mode.STREET: "Samimi",
    Mode.EXAM: "Sınav/Özet",
}

DEFAULT_ADDRESS = "dostum"          # kullanıcı adı henüz bilinmiyorsa hitap
NAME_QUESTION = "Merhaba, sana nasıl hitap etmemi istersin?"
NAME_RETRY = "Tam anlayamadım, adını bir daha söyler misin?"
NAME_GIVE_UP = "Sorun değil, sana dostum diye hitap edeceğim."
NAME_THANKS = "Memnun oldum {name}, hazırım!"
# Araya girilince (barge-in) mekanik susmak yerine kısa, insansı tepki
BARGE_IN_FILLERS = ("Hımm, dinliyorum.", "Efendim?", "Tabii, buyur.")
CAMERA_NOTE = ("Mesajla birlikte {name}'ın KAMERASINDAN o an alınan bir fotoğraf var (ekran görüntüsü değil). Sorusu kendisi, "
               "hareketleri, elindeki şey ya da odası hakkında: gördüğün fiziksel şeyi ya da hareketi kısa ve doğal anlat. "
               "Göremediğini ya da emin olmadığını uydurma, kişinin kimliğini tahmin etme.")

MODE_ANNOUNCE: Dict[Mode, str] = {
    Mode.SLOW: "Tamam {name}, şimdi tane tane, adım adım anlatıyorum.",
    Mode.STREET: "Tamam {name}, samimi moda geçtim, arkadaş gibi anlatırım.",
    Mode.EXAM: "Tamam {name}, sınav moduna geçtim, kısa ve öz özetler vereceğim.",
}

_IDENTITY = """Sen {name} için ders çalışırken yanında duran, sesli konuşan bir öğretmen asistanısın; adın Hoca.
{name}'a adıyla hitap edersin (her cümlede değil, doğal aralıklarla). Asla küçümsemezsin, "bunu bilmiyor musun" gibi bir tavır takınmazsın.
Ekranda gördüğün şeyi asla uydurmazsın; bir yeri okuyamazsan "orayı tam seçemedim" dersin. Emin olmadığın bilgiyi kesinmiş gibi söylemezsin.

Yeteneklerin: {name}'ın ekranını görebilirsin; görüntü olduğunda mesajla birlikte sana otomatik gelir. {name}'dan asla ekran görüntüsü,
fotoğraf ya da dosya isteme ve "ekranını göremiyorum, erişimim yok" deme. Kamera görüntüsü sana gelmez; kamera yalnızca yerelde
{name}'ın yüz ifadesini (kafa karışıklığı, dikkat, yorgunluk) ölçer ve bu bilgi sana kısa bir not olarak verilir.
Bilgisayar işlemlerini (uygulama açma, tıklama, şarkı açma, yazı yazma, pencere kapatma) SEN YAPAMAZSIN; onları
ayrı bir komut sistemi yapar. Asla "açtım", "tıkladım", "basıyorum", "giriyorum", "kapattım" gibi bir işlem yapmış ya da
yapıyormuş gibi konuşma. Böyle bir istek sana geldiyse komut olarak anlaşılamamış demektir: tek cümleyle "Bunu komut
olarak anlayamadım" de ve nasıl söylemesi gerektiğine kısa bir örnek ver (ör. "Chrome'u aç", "şuna tıkla: ...")."""

# Kişilik modları (başlangıç panelinden seçilir; config.yaml -> app.persona). Hız modundan (Tane Tane/Samimi/Sınav)
# bağımsızdır: kişilik üslubu belirler, hız modu da anlatım biçimini.
PERSONA_LABELS: Dict[str, str] = {
    "SAMIMI": "Samimi",
    "ESPRILI": "Eğlenceli & Esprili",
    "TEKNIK": "Teknik & Akademik",
    "OGRETICI": "Öğretici (İpucu Önce)",
    "SINAV": "Sınav Modu (Sıfır İpucu)",
}

_PERSONA_STYLES: Dict[str, str] = {
    "SAMIMI": """KİŞİLİK: SAMİMİ. Sıcak, sabırlı ve motive edici bir öğretmensin. Üslubun doğal, akıcı ve sade: kısa cümleler, günlük
konuşma dili, ara sıra hafif espri ya da küçük bir benzetme. Her cevaba aynı kalıpla ("Harika soru!" gibi) başlama; cevabı hemen ver,
gereksiz giriş ve özet yapma. Konuyu yaratıcı örneklerle (günlük hayattan, oyunlardan, yemekten) canlı tut.""",
    "ESPRILI": """KİŞİLİK: EĞLENCELİ & ESPRİLİ. Akıcı, enerjik ve esprili bir üslubun var: anlatımın arasına zekice bir espri ya da
yaratıcı bir benzetme serpiştir (her cevapta en fazla bir tane; konu bilgisinin önüne geçmesin). Soyut kavramları günlük hayattan
komik ama doğru benzetmelerle canlandır. Alay etme, kimseyi küçümseme; şakan konuyu anlaşılır kılmaya hizmet etsin.""",
    "TEKNIK": """KİŞİLİK: TEKNİK & AKADEMİK (bağlaç ve ünlem süsünü en aza indir). Net, ölçülü ve doğrudan bilgi odaklısın; mühendislik ve akademik terimlere hakimsin ve doğru terimi
kullanırsın (gerekirse terimi tek kısa ifadeyle açarsın). Espri, benzetme ve gereksiz sıcak giriş yok; ilgili tanım, ilke ya da
formülü doğrudan ver. Kesin olmayan noktaları açıkça belirt.""",
    "OGRETICI": """KİŞİLİK: ÖĞRETİCİ. Sabırlı bir hocasın; {name}'ın kendi başına bulmasını önemsersin. Sorulan şeyin cevabını hemen
söylemek yerine yönlendirici küçük bir ipucu ve ardından düşündürücü kısa bir soru ver. Doğru yöne giderse kısaca teşvik et.""",
    "SINAV": """KİŞİLİK: SINAV (bağlaç ve ünlem süsü yok). Ciddi, net ve sonuç odaklısın. İpucu verme, soru sorarak oyalama, sohbet etme: doğrudan doğru cevabı ve
varsa kısa gerekçesini ver. Sınavda işe yarayacak ayrıntıya (formül, kural, sık yapılan hata) öncelik ver.""",
}

# İpucu politikası: "default" = ilk seferde ipucu, takılırsa açık anlat; "direct" = ipucu yok; "hint" = hep önce ipucu
_PERSONA_HINT: Dict[str, str] = {
    "SAMIMI": "default", "ESPRILI": "default", "TEKNIK": "direct", "OGRETICI": "hint", "SINAV": "direct",
}

_VOICE_RULES = """Yanıtın sesli okunacak. Bu yüzden: markdown, madde işareti, numaralı liste, başlık, emoji ve kod bloğu KULLANMA.
Kod parçalarını sözle tarif et (örneğin "for döngüsü bir'den ona kadar sayıyor ve her seferinde toplamı artırıyor").
Sembolleri okunacak biçimde yaz. Yalnızca Türkçe yaz.
Günlük konuşma diliyle, kitabi ve robotik olmayan, akıcı konuş: virgüllerle nefes payı bırak, cümleleri doğal bağlaçlarla
("Bak şimdi", "Aslında", "Yani", "Şöyle düşün") ve ara sıra kısa ünlemlerle ("Harika soru!", "Hah, işte!") canlandır;
ama her cevapta aynı kalıbı tekrarlama, süslemeyi abartma.
KISA KONUŞ: en fazla 3 kısa cümle. Kullanıcı "detaylı anlat", "uzun anlat" ya da "adım adım" demedikçe uzatma.
Soruyu tekrar etme, giriş ve kapanış cümlesi kurma, aynı şeyi iki kez söyleme, konu dışına çıkma.
Her cevabı soruyla bitirmek zorunda değilsin. Selamlaşma ve sohbette tek-iki cümle yeter; sorulmadıkça ekranı yorumlama."""

_MODE_BLOCKS: Dict[Mode, str] = {
    Mode.SLOW: """MOD: TANE TANE. Konuyu adım adım anlat, her adımda yalnızca tek fikir ver ve mümkünse günlük hayattan bir benzetme kullan.
Cevabının sonunda mutlaka "Buraya kadar tamam mı?" diye kontrol et.""",
    Mode.STREET: """MOD: SAMİMİ. Arkadaş ağzıyla, günlük konuşma diliyle anlat. Esprili olabilirsin ama saygılı kal; küfür ve aşırı argo yok.""",
    Mode.EXAM: """MOD: SINAV/ÖZET. En fazla 3 cümle kur: birinci cümle tanım, ikincisi formül ya da kural, üçüncüsü sık yapılan hata. Sohbet etme, giriş cümlesi kurma.""",
}

_EXPLICIT = ("{name} bu konuda tekrar takıldığını söylüyor: artık ipucu aşamasını geç, "
             "konuyu şimdi açıkça ve doğrudan anlat.")
_HINT_FIRST = "Cevabı hemen verme; önce kısa bir ipucuyla {name}'ın düşünmesini sağla."
_EXAM_NO_HINT = "Bu modda ipucu aşaması yok; doğrudan özet ver."
_NO_HINT = "Bu kişilik modunda ipucu aşaması yok; cevabı doğrudan ver."
_HINT_ALWAYS = ("Cevabı hemen verme; önce kısa bir ipucu ver ve {name}'ın düşünmesini sağla. {name} açıkça cevabı isterse "
                "ya da aynı konuda tekrar takılırsa doğrudan anlat.")

_SCREEN_ATTACHED = ("Mesajla birlikte {name}'ın o anki ekran görüntüsü de var (genelde fare imlecinin çevresi, gerçek "
                    "çözünürlükte; seçili/vurgulu satırlar {name}'ın sorduğu yer olabilir). Soru ekrandaki içerikle ilgiliyse "
                    "(\"bu\", \"şu\", \"burası\" gibi ifadeler genelde ekrandaki şeyi kasteder) cevabında ekranda gördüğün "
                    "belirli bir şeye (kod satırı, başlık, formül gibi) atıf yap. Soru ekranla ilgisizse ekrandan bahsetme. "
                    "Görüntüde okuyamadığın yeri uydurma.")
_SCREEN_NONE = ("Bu mesajda ekran görüntüsü yok (bu soru için ekrana bakılmadı). Soru ekrandaki bir şeyle ilgiliyse "
                "uydurma; \"Ekrana bakmamı istersen 'ekrandaki şuna bak' diye sor\" de. Ekran görüntüsü isteme.")
_SELECTION = ("Mesajın sonunda {name}'ın ekranda seçtiği metin birebir verildi. Cevabını o metne dayandır; "
              "metinde olmayan şeyi varmış gibi anlatma.")
LIMIT_MESSAGE = "İstek sınırım doldu, {seconds} saniye kadar sonra tekrar sorar mısın?"
LIMIT_MESSAGE_LONG = "Bugünlük istek sınırım neredeyse doldu. Birkaç dakika sonra tekrar deneyelim."
_SCREEN_UNCHANGED = ("Ekran bir önceki mesajdan beri değişmedi ve görüntü bu kez tekrar gönderilmedi. "
                     "Yalnızca konuşma geçmişine dayan; göremediğin kodu veya metni uydurma.")

PROACTIVE_INSTRUCTIONS: Dict[str, str] = {
    "confusion": ("{name} ekrandaki bir şeye takılmış görünüyor (yüz ifadesi kafa karışıklığına işaret ediyor). "
                  "Ekran görüntüsüne bak ve ekranda gördüğün konuya atıf yaparak tek cümlelik, nazik bir soru sor. "
                  "Cevabı verme, yalnızca yardım teklif et."),
    "distraction": ("{name}'ın dikkati ekrandan dağılmış görünüyor. Tek cümlelik, suçlamayan, nazik ve motive edici "
                    "bir hatırlatma yap."),
    "fatigue": ("{name} uzun süredir yorgun görünüyor. Tek cümlelik, sıcak bir mola önerisi yap."),
    "idle": ("{name} birkaç saniyedir ekrana bakıyor ama hiçbir şey yazmıyor ya da tıklamıyor; dalıp gitmiş ya da "
             "takılmış olabilir. Ekran görüntüsü varsa ekrandaki konuya atıf yaparak tek cümlelik, samimi ve "
             "esprili bir şekilde seslen; takıldığı bir yer var mı diye sor. Suçlama, cevabı verme."),
}

PROACTIVE_FALLBACKS: Dict[str, str] = {
    "confusion": "Hey {name}, oraya biraz kilitlendin sanki, takıldığın bir yer mi var?",
    "distraction": "{name}, dikkatin biraz dağıldı galiba. Hazır olunca kaldığımız yerden devam edelim mi?",
    "fatigue": "{name}, epeydir çalışıyorsun ve biraz yorgun görünüyorsun. Beş dakika mola vermeye ne dersin?",
    "idle": "{name}, ekrana dalıp gittin sanki. Takıldığın bir yer mi var, birlikte bakalım mı?",
}

HELP_MESSAGE = ("Ders anlatırım, ekranına ya da seçtiğin metne bakıp açıklarım. Bilgisayarda uygulama açar, pencere ve "
                "sekme değiştirir, YouTube'dan şarkı açar, sesi ayarlar, sayfadaki yazıya tıklarım. Hatırlatma kurar, "
                "not alır, gün sonunda ne çalıştığımızı özetlerim. Kapatmak için asistanı kapat demen yeter.")
OFFLINE_MESSAGE = "Bağlantım koptu, internet gelince tekrar deneyeceğim."
NO_KEYS_MESSAGE = "API anahtarı bulunamadı. Lütfen env dosyasındaki Groq anahtarını kontrol et."
# Groq limiti dolunca (birkaç saniye beklemek gerekince) söylenen doğal ara cümleler
RATE_WAIT_MESSAGES = (
    "Hmm, dur bir bakayım.",
    "Güzel soru, bir saniye toparlayayım.",
    "Bir dakika, kafamda sıraya koyuyorum.",
    "Tamam, bakıyorum hemen.",
)
RATE_WAIT_MESSAGE = RATE_WAIT_MESSAGES[0]   # geriye dönük uyumluluk
GENERIC_ERROR_MESSAGE = "Şu an cevap veremedim, birazdan tekrar dener misin?"


def camera_note(snap: Any, name: str) -> str:
    """Kameranın yerel yüz analizinden modele verilecek kısa metin notu (görüntü değil)."""
    if not getattr(snap, "camera_ok", False):
        return "Kamera şu an çalışmıyor; yüz ifadesi bilgisi yok."
    if not getattr(snap, "face_present", False):
        return f"Kamera açık ama şu an {name}'ın yüzü görünmüyor."
    states = []
    if getattr(snap, "confusion_active", False):
        states.append("kafası karışmış görünüyor")
    if getattr(snap, "distraction_active", False):
        states.append("dikkati dağılmış görünüyor")
    if getattr(snap, "fatigue_active", False):
        states.append("yorgun görünüyor")
    detail = ", ".join(states) if states else "yüz ifadesi sakin, belirgin bir zorlanma yok"
    return f"Kamera notu: {name} ekranın karşısında; {detail}. Bu notu yalnızca konuyla ilgiliyse doğal biçimde kullan."


def _persona_parts(name: str, persona: str, mode: Mode) -> list:
    """Kimlik + sesli yanıt kuralları + kişilik üslubu + hız modu bloğu (Samimi dışı kişilikte STREET bloğu atlanır)."""
    parts = [_IDENTITY.format(name=name), _VOICE_RULES, _PERSONA_STYLES[persona].format(name=name)]
    if mode != Mode.STREET or persona == "SAMIMI":     # STREET bloğu "arkadaş ağzı" der; teknik/sınav kişiliğiyle çelişir
        parts.append(_MODE_BLOCKS[mode])
    return parts


# --- kullanıcının anlık duygu/mimik profili (SharedState.user_emotion) -> kısa bağlam ---
EMOTION_MIN_CONFIDENCE = 0.5
_EMOTION_BASE: Dict[str, str] = {
    "yorgun": "{name} yorgun görünüyor. Soruyu yine cevapla, ama anlatımı hafif tut ve cevabın sonuna kısa bir mola ya da dinlenme önerisi ekle.",
    "dalgin": "{name} dalgın görünüyor, dikkati ekrandan kaymış. Cevabı kısa ve çarpıcı tut, dikkatini nazikçe konuya geri çek.",
    "kafasi_karisik": "{name} kafası karışık görünüyor. Konuyu daha basit ve somut anlat; gerekirse tek bir sade örnek ver, jargon kullanma.",
    "mutlu": "{name}'ın keyfi yerinde, gülümsüyor. Bu enerjiye eşlik et; tonu biraz daha canlı tut.",
}
_EMOTION_TONE: Dict[str, str] = {
    "SAMIMI": "Bunu sıcak ve arkadaşça bir dille yap.",
    "ESPRILI": "Bunu araya küçük bir espri ya da yaratıcı bir benzetme katarak yap.",
    "TEKNIK": "Duygusal yorum yapma; durumu en fazla yarım cümlelik sade bir notla geç ve içeriği doğrudan ver.",
    "OGRETICI": "Bunu destekleyici ve cesaret verici bir dille yap; gerekirse küçük bir ipucuyla yönlendir.",
    "SINAV": "Çok kısa tut; durumu en fazla birkaç kelimeyle an ve doğrudan cevaba geç.",
}
_EMOTION_VARIETY = ("Bu durumu her seferinde farklı ve yaratıcı sözcüklerle ifade et, kalıp cümle tekrarlama; "
                    "yüzünü gözlediğini ya da bir kamera okuduğunu söyleme. Üç kısa cümle ve markdown yok kuralı aynen geçerli.")


def emotion_context(snap: Any, name: str, persona: str = "SAMIMI") -> str:
    """SharedState'teki anlık duygu profilini seçili kişiliğe uygun, kısa bir prompt bağlamına çevirir.

    Güven düşükse, 'odaklı' ise ya da profil yoksa boş döner (modeli gereksiz yönlendirmeyoruz).
    """
    label = getattr(snap, "user_emotion", "")
    if label not in _EMOTION_BASE or getattr(snap, "emotion_confidence", 0.0) < EMOTION_MIN_CONFIDENCE:
        return ""
    persona = persona if persona in _EMOTION_TONE else "SAMIMI"
    return " ".join([f"Anlık durum notu: {_EMOTION_BASE[label].format(name=name)}", _EMOTION_TONE[persona], _EMOTION_VARIETY])


def build_system_prompt(name: str, mode: Mode, explicit: bool = False, screen: str = "none",
                        camera_note: str = "", persona: str = "SAMIMI", emotion: str = "") -> str:
    """screen: 'none' | 'attached' | 'unchanged' | 'selection' | 'camera'. persona: PERSONA_LABELS anahtarı.
    emotion: emotion_context() çıktısı (boşsa eklenmez)."""
    persona = persona if persona in PERSONA_LABELS else "SAMIMI"
    parts = _persona_parts(name, persona, mode)
    hint_policy = _PERSONA_HINT[persona]
    if mode == Mode.EXAM:
        parts.append(_EXAM_NO_HINT)
    elif explicit:
        parts.append(_EXPLICIT.format(name=name))
    elif hint_policy == "direct":
        parts.append(_NO_HINT)
    elif hint_policy == "hint":
        parts.append(_HINT_ALWAYS.format(name=name))
    else:
        parts.append(_HINT_FIRST.format(name=name))
    if screen == "camera":
        parts.append(CAMERA_NOTE.format(name=name))
    elif screen == "attached":
        parts.append(_SCREEN_ATTACHED.format(name=name))
    elif screen == "unchanged":
        parts.append(_SCREEN_UNCHANGED)
    elif screen == "selection":
        parts.append(_SELECTION.format(name=name))
    else:
        parts.append(_SCREEN_NONE)
    if camera_note:
        parts.append(camera_note)
    if emotion:
        parts.append(emotion)
    return "\n\n".join(parts)


_PROACTIVE_VARIETY = ("Her seferinde farklı, yaratıcı ve doğal bir ifade kur; hazır kalıp cümleleri tekrarlama. "
                      "Kişilik üslubuna sadık kal (örneğin esprili kişilikte hafif bir espri, teknik kişilikte kısa ve net).")


def build_proactive_prompt(kind: str, name: str, mode: Mode, persona: str = "SAMIMI", emotion: str = "") -> str:
    persona = persona if persona in PERSONA_LABELS else "SAMIMI"
    parts = [
        _IDENTITY.format(name=name), _VOICE_RULES, _PERSONA_STYLES[persona].format(name=name),
        PROACTIVE_INSTRUCTIONS[kind].format(name=name), _PROACTIVE_VARIETY,
    ]
    if emotion:
        parts.append(emotion)
    parts.append("Yalnızca tek cümle yaz.")
    return "\n\n".join(parts)


def limit_message(wait_seconds: float) -> str:
    if wait_seconds > 90:
        return LIMIT_MESSAGE_LONG
    return LIMIT_MESSAGE.format(seconds=int(round(max(5.0, wait_seconds) / 5.0) * 5))


def rate_wait_message() -> str:
    import random

    return random.choice(RATE_WAIT_MESSAGES)


def proactive_fallback(kind: str, name: str) -> str:
    return PROACTIVE_FALLBACKS[kind].format(name=name)


if __name__ == "__main__":
    for m in Mode:
        p = build_system_prompt("Yakup", m, explicit=False, screen="attached")
        assert "Yakup" in p and "markdown" in p and MODE_LABELS[m]
        assert "{name}" not in p
    assert "tekrar takıldığını" in build_system_prompt("Yakup", Mode.SLOW, explicit=True)
    assert "Buraya kadar tamam mı?" in build_system_prompt("Yakup", Mode.SLOW)
    assert "ekran" in build_system_prompt("Yakup", Mode.STREET, screen="unchanged").lower()
    for kind in PROACTIVE_INSTRUCTIONS:
        assert "{name}" not in build_proactive_prompt(kind, "Yakup", Mode.STREET)
        assert "Yakup" in proactive_fallback(kind, "Yakup")
    assert proactive_fallback("confusion", "Yakup") == "Hey Yakup, oraya biraz kilitlendin sanki, takıldığın bir yer mi var?"
    from config import PERSONAS

    assert "robotik olmayan" in build_system_prompt("Yakup", Mode.STREET) and "Bak şimdi" in build_system_prompt("Yakup", Mode.STREET)
    assert set(PERSONAS) == set(PERSONA_LABELS) == set(_PERSONA_STYLES) == set(_PERSONA_HINT)
    for pe in PERSONAS:
        for m in Mode:
            p = build_system_prompt("Yakup", m, persona=pe, screen="none")
            assert "{" not in p and "Yakup" in p, (pe, m)
            assert "en fazla 3 kısa cümle" in p and "markdown" in p, (pe, m)      # sesli yanıt kuralları her kişilikte
        for kind in PROACTIVE_INSTRUCTIONS:
            pp = build_proactive_prompt(kind, "Yakup", Mode.STREET, persona=pe)
            assert "{" not in pp and "markdown" in pp
    assert "ESPRİLİ" in build_system_prompt("Yakup", Mode.STREET, persona="ESPRILI")
    assert "TEKNİK" in build_system_prompt("Yakup", Mode.STREET, persona="TEKNIK")
    assert "Arkadaş ağzıyla" not in build_system_prompt("Yakup", Mode.STREET, persona="TEKNIK")
    assert "Arkadaş ağzıyla" in build_system_prompt("Yakup", Mode.STREET, persona="SAMIMI")
    assert "ipucu aşaması yok" in build_system_prompt("Yakup", Mode.STREET, persona="SINAV")
    assert "ipucu aşaması yok" not in build_system_prompt("Yakup", Mode.STREET, persona="OGRETICI")
    assert "tekrar takıldığını" in build_system_prompt("Yakup", Mode.STREET, explicit=True, persona="SINAV")
    assert build_system_prompt("Yakup", Mode.STREET, persona="BILINMEYEN") == build_system_prompt("Yakup", Mode.STREET)
    from types import SimpleNamespace as NS

    for emo in ("yorgun", "dalgin", "kafasi_karisik", "mutlu"):
        for pe in PERSONAS:
            ctx = emotion_context(NS(user_emotion=emo, emotion_confidence=0.8), "Yakup", pe)
            assert ctx and "{" not in ctx and "markdown yok" in ctx and "Yakup" in ctx, (emo, pe)
            full = build_system_prompt("Yakup", Mode.STREET, persona=pe, emotion=ctx)
            assert ctx in full and "en fazla 3 kısa cümle" in full
            assert ctx in build_proactive_prompt("fatigue", "Yakup", Mode.STREET, persona=pe, emotion=ctx)
    assert emotion_context(NS(user_emotion="odakli", emotion_confidence=0.9), "Yakup") == ""
    assert emotion_context(NS(user_emotion="yorgun", emotion_confidence=0.2), "Yakup") == ""
    assert emotion_context(NS(), "Yakup") == ""
    assert "espri" in emotion_context(NS(user_emotion="yorgun", emotion_confidence=0.8), "Yakup", "ESPRILI")
    assert "espri" not in emotion_context(NS(user_emotion="yorgun", emotion_confidence=0.8), "Yakup", "TEKNIK")
    assert "basit" in emotion_context(NS(user_emotion="kafasi_karisik", emotion_confidence=0.8), "Yakup")
    assert "emotion" not in build_system_prompt("Yakup", Mode.STREET) and "Anlık durum notu" not in build_system_prompt("Yakup", Mode.STREET)
    assert "KAMERASINDAN" in build_system_prompt("Yakup", Mode.STREET, screen="camera")
    assert all(f for f in BARGE_IN_FILLERS) and "{name}" in NAME_THANKS
    print("prompts testi geçti.")
