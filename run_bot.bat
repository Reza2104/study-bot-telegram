@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul
cd /d "%~dp0"

set "PYTHON_EXE=venv\Scripts\python.exe"
set "PYTHONUTF8=1"

if not exist "%PYTHON_EXE%" (
    echo [ERROR] Virtual environment tidak ditemukan di "%PYTHON_EXE%".
    echo Jalankan dulu: python -m venv venv ^&^& venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)

if not exist ".env" (
    echo [ERROR] File .env belum ditemukan.
    echo Salin .env.example menjadi .env lalu isi konfigurasi wajibnya.
    pause
    exit /b 1
)

echo ========================================================
echo   Study Bot - Auto-Restart Runner (Windows)
echo   Tekan Ctrl+C dua kali atau tutup jendela untuk stop.
echo ========================================================
echo.

:loop
echo [%date% %time%] Menjalankan Study Bot...
"%PYTHON_EXE%" -m app.main
set "EXIT_CODE=!errorlevel!"

if "!EXIT_CODE!"=="0" (
    echo [%date% %time%] Study Bot berhenti secara normal (exit code 0).
    goto :end
)

echo.
echo [%date% %time%] Study Bot berhenti dengan kode error !EXIT_CODE!.
echo Detail teknis tersimpan di logs\bot.log.
echo Memulai ulang otomatis dalam 5 detik... (Ctrl+C untuk batal)
timeout /t 5 /nobreak >nul
echo.
goto :loop

:end
endlocal
