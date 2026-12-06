#!/usr/bin/env bash
# Hoca - tek komutla çalıştırma (macOS/Linux): sanal ortam oluştur, bağımlılıkları kur, uygulamayı başlat.
set -e
cd "$(dirname "$0")"

# 1) Sanal ortam (Python 3.10-3.12 tercih edilir)
if [ ! -x ".venv/bin/python" ]; then
    echo "[Hoca] Sanal ortam oluşturuluyor..."
    PY=""
    for cand in python3.12 python3.11 python3.10 python3; do
        if command -v "$cand" >/dev/null 2>&1; then PY="$cand"; break; fi
    done
    if [ -z "$PY" ]; then echo "[HATA] Python 3.10-3.12 bulunamadı."; exit 1; fi
    "$PY" -m venv .venv
fi

# 2) Bağımlılıklar (requirements.txt değiştiyse yeniden kurar)
if ! cmp -s requirements.txt .venv/requirements.installed; then
    echo "[Hoca] Bağımlılıklar kuruluyor, birkaç dakika sürebilir..."
    .venv/bin/python -m pip install --upgrade pip
    .venv/bin/python -m pip install -r requirements.txt
    cp requirements.txt .venv/requirements.installed
fi

# 3) .env kontrolü
if [ ! -f ".env" ]; then
    cp .env.example .env
    echo
    echo "[UYARI] .env dosyası oluşturuldu. Aç ve GROQ_API_KEYS satırına kendi Groq anahtarlarını yaz:"
    echo "        $(pwd)/.env"
    echo "        Sonra ./run.sh komutunu tekrar çalıştır."
    exit 0
fi

# 4) Çalıştır
exec .venv/bin/python main.py "$@"
