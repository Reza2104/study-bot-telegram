@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul
cd /d "%~dp0"

set "PYTHONUTF8=1"

echo ========================================================
echo   Study Bot - Setup Otomatis (Windows)
echo ========================================================
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python tidak ditemukan di PATH!
    echo Silakan install Python 3.11+ dari https://www.python.org/downloads/
    echo Pastikan mencentang "Add python.exe to PATH" saat instalasi.
    pause
    exit /b 1
)

python -c "import sys; exit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (
    echo [ERROR] Dibutuhkan Python 3.11 atau lebih baru.
    python --version
    pause
    exit /b 1
)

echo [1/4] Mengecek virtual environment (venv)...
if not exist "venv\Scripts\python.exe" (
    echo       Membuat virtual environment baru...
    python -m venv venv
    if errorlevel 1 (
        echo [ERROR] Gagal membuat virtual environment.
        pause
        exit /b 1
    )
) else (
    echo       Virtual environment sudah ada, melanjutkan...
)

echo.
echo [2/4] Memperbarui pip...
"venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 (
    echo [PERINGATAN] Gagal memperbarui pip, mencoba lanjut memasang dependensi...
)

echo.
echo [3/4] Memasang seluruh library dari requirements.txt...
"venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Gagal memasang dependensi. Pastikan koneksi internet aktif dan tidak terblokir firewall.
    pause
    exit /b 1
)

echo.
echo [4/4] Menyiapkan file konfigurasi .env...
if not exist ".env" (
    copy ".env.example" ".env" >nul
    echo       File .env berhasil dibuat dari .env.example.
) else (
    echo       File .env sudah ada (tidak ditimpa).
)

echo.
echo ========================================================
echo   SETUP SELESAI! Langkah terakhir sebelum menjalankan:
echo ========================================================
echo   1. Buat bot Telegram di @BotFather (/newbot) dan salin TOKEN-nya.
echo   2. Buat API Key GRATIS di https://aistudio.google.com/ (tanpa kartu kredit).
echo   3. Buka file .env dengan Notepad, lalu isi:
echo        TELEGRAM_BOT_TOKEN=...
echo        GEMINI_API_KEY=...
echo        GEMINI_MODEL=gemini-3.5-flash-lite
echo   4. Klik dua kali run_bot.bat, kirim /id ke bot-mu di Telegram,
echo      masukkan angka ID-mu ke ALLOWED_USER_IDS di .env, lalu restart bot!
echo ========================================================
echo.
pause
endlocal
