@echo off
rem Hoca - tek tikla calistirma: sanal ortam olustur, bagimliliklari kur, uygulamayi baslat.
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem --- 1) Sanal ortam (Python 3.10-3.12) ---
if not exist ".venv\Scripts\python.exe" (
    echo [Hoca] Sanal ortam olusturuluyor...
    py -3.12 -m venv .venv 2>nul || py -3.11 -m venv .venv 2>nul || py -3.10 -m venv .venv 2>nul || python -m venv .venv
    if not exist ".venv\Scripts\python.exe" (
        echo [HATA] Sanal ortam olusturulamadi. Python 3.10-3.12 kurulu oldugundan emin ol: https://www.python.org/downloads/
        pause
        exit /b 1
    )
)

rem --- 2) Bagimliliklar (requirements.txt degistiyse yeniden kurar) ---
fc /b requirements.txt ".venv\requirements.installed" >nul 2>&1
if errorlevel 1 (
    echo [Hoca] Bagimliliklar kuruluyor, bu birkac dakika surebilir...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [HATA] Bagimlilik kurulumu basarisiz oldu. Yukaridaki hata mesajina bak.
        pause
        exit /b 1
    )
    copy /y requirements.txt ".venv\requirements.installed" >nul
)

rem --- 3) .env kontrolu ---
if not exist ".env" (
    copy ".env.example" ".env" >nul
    echo.
    echo [UYARI] .env dosyasi olusturuldu. Lutfen ac ve GROQ_API_KEYS satirina kendi Groq anahtarlarini yaz:
    echo         %~dp0.env
    echo         Sonra run.bat dosyasini tekrar calistir.
    pause
    exit /b 0
)

rem --- 4) Calistir ---
".venv\Scripts\python.exe" main.py %*
if errorlevel 1 pause
endlocal
