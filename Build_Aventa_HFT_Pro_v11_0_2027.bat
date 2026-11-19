@echo off
setlocal
cd /d "%~dp0"

title Build Aventa HFT Pro v11.0 2027

set "PYTHON=%~dp0venv\Scripts\python.exe"
set "SPEC=%~dp0Aventa_HFT_Pro_v11_0_2027.spec"
set "OUTPUT=%~dp0dist\Aventa_HFT_Pro_v11_0_2027.exe"

echo ============================================================
echo  BUILD AVENTA HFT PRO v11.0 2027
echo ============================================================
echo.

if not exist "%PYTHON%" (
    echo [ERROR] Python project tidak ditemukan: "%PYTHON%"
    echo Pastikan folder venv tersedia.
    goto FAILED
)

if not exist "%SPEC%" (
    echo [ERROR] File spesifikasi build tidak ditemukan: "%SPEC%"
    goto FAILED
)

if not exist "%~dp0assets\aventa.ico" (
    echo [ERROR] Icon tidak ditemukan: "%~dp0assets\aventa.ico"
    goto FAILED
)

"%PYTHON%" -c "import PyInstaller" >nul 2>&1
if errorlevel 1 (
    echo [INFO] Memasang PyInstaller...
    "%PYTHON%" -m pip install "pyinstaller==6.19.0"
    if errorlevel 1 (
        echo [ERROR] PyInstaller gagal dipasang.
        goto FAILED
    )
)

echo [INFO] Build dimulai. Proses pertama kali dapat memerlukan waktu cukup lama.
echo [INFO] Jangan tutup jendela ini sampai build selesai.
echo.

"%PYTHON%" -m PyInstaller --noconfirm --clean "%SPEC%"
if errorlevel 1 (
    echo.
    echo [ERROR] Build gagal. Periksa pesan error di atas.
    goto FAILED
)

echo.
echo ============================================================
echo  BUILD BERHASIL
echo  File: "%OUTPUT%"
echo ============================================================
echo.
pause
exit /b 0

:FAILED
echo.
pause
exit /b 1
