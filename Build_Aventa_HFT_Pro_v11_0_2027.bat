@echo off
setlocal
cd /d "%~dp0"

title Build Aventa HFT Pro v11.0 2027

set "PYTHON=%~dp0venv\Scripts\python.exe"
set "SPEC=%~dp0Aventa_HFT_Pro_v11_0_2027.spec"
set "OUTPUT_DIR=%~dp0dist\Aventa_HFT_Pro_v11_0_2027"
set "OUTPUT_EXE=%OUTPUT_DIR%\Aventa_HFT_Pro_v11_0_2027.exe"
set "ISS=%~dp0Aventa_HFT_Pro_v11_0_2027.iss"
set "INSTALLER=%~dp0dist\Aventa_HFT_Pro_v11_0_2027_Setup.exe"
set "ISCC="

echo ============================================================
echo  BUILD AVENTA HFT PRO v11.0 2027
echo  FORMAT: ONE-FOLDER (ONEDIR)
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

if not exist "%ISS%" (
    echo [ERROR] File installer tidak ditemukan: "%ISS%"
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

echo [INFO] Membuat seri build dan timestamp...
"%PYTHON%" "%~dp0generate_build_info.py"
if errorlevel 1 (
    echo [ERROR] Metadata build gagal dibuat.
    goto FAILED
)

echo [INFO] Build dimulai. Proses pertama kali dapat memerlukan waktu cukup lama.
echo [INFO] Jangan tutup jendela ini sampai build selesai.
echo.

"%PYTHON%" -m PyInstaller --noconfirm --clean --distpath "%~dp0dist" --workpath "%~dp0build" "%SPEC%"
if errorlevel 1 (
    echo.
    echo [ERROR] Build gagal. Periksa pesan error di atas.
    goto FAILED
)

if not exist "%OUTPUT_EXE%" (
    echo.
    echo [ERROR] File aplikasi hasil build tidak ditemukan: "%OUTPUT_EXE%"
    goto FAILED
)

if not exist "%OUTPUT_DIR%\_internal" (
    echo.
    echo [ERROR] Folder runtime "_internal" tidak ditemukan.
    echo [ERROR] Pastikan PyInstaller spec menghasilkan bundle one-folder.
    goto FAILED
)

echo.
echo ============================================================
echo  BUILD BERHASIL
echo  Format: ONE-FOLDER (ONEDIR)
echo  Aplikasi: "%OUTPUT_EXE%"
echo  Folder aplikasi: "%OUTPUT_DIR%"
echo ============================================================
echo.

if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" (
    set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
)
if not defined ISCC if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" (
    set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
)
if not defined ISCC (
    for /f "delims=" %%I in ('where ISCC.exe 2^>nul') do if not defined ISCC set "ISCC=%%I"
)

if defined ISCC (
    echo [INFO] Membuat installer dengan Inno Setup...
    "%ISCC%" "%ISS%"
    if errorlevel 1 (
        echo [ERROR] Kompilasi installer gagal. Periksa pesan error di atas.
        goto FAILED
    )
    if not exist "%INSTALLER%" (
        echo [ERROR] File installer hasil kompilasi tidak ditemukan: "%INSTALLER%"
        goto FAILED
    )
    echo [INFO] Installer: "%INSTALLER%"
) else (
    echo [INFO] Inno Setup tidak ditemukan; folder aplikasi sudah siap.
    echo [INFO] Jalankan file ISS berikut setelah Inno Setup tersedia: "%ISS%"
)

echo.
pause
exit /b 0

:FAILED
echo.
pause
exit /b 1
