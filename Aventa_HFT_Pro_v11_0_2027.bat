@echo off
setlocal EnableExtensions
cd /d "%~dp0"

title AVENTA HFT PRO v11.0 2027

echo ============================================================
echo  AVENTA HFT PRO v11.0 2027 - AUTO ENV LAUNCHER
echo ============================================================
echo.

set "INSTALL_DEPS=0"

if not exist "venv\Scripts\python.exe" goto CREATE_VENV
goto CHECK_ARGUMENTS

:CREATE_VENV
echo [INFO] Virtual environment tidak ditemukan.

where python >nul 2>&1
if errorlevel 1 goto PYTHON_ERROR

echo [INFO] Membuat virtual environment...
python -m venv venv
if errorlevel 1 goto VENV_ERROR

set "INSTALL_DEPS=1"

:CHECK_ARGUMENTS
if /I "%~1"=="--install-deps" set "INSTALL_DEPS=1"

if "%INSTALL_DEPS%"=="1" goto INSTALL_DEPENDENCIES
goto CHECK_MAIN

:INSTALL_DEPENDENCIES
if not exist "requirements.txt" goto REQUIREMENTS_ERROR

echo [INFO] Menyiapkan dependency...
"venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto PIP_ERROR

"venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto DEPENDENCY_ERROR

:CHECK_MAIN
if not exist "main.py" goto MAIN_ERROR

echo.
echo [INFO] Menjalankan AVENTA HFT PRO v11.0 2027...
echo ============================================================
echo.

"venv\Scripts\python.exe" -u main.py

set "APP_EXIT_CODE=%ERRORLEVEL%"

echo.
if "%APP_EXIT_CODE%"=="0" (
    echo [INFO] Aplikasi sudah berhenti.
) else (
    echo [ERROR] Aplikasi berhenti dengan kode %APP_EXIT_CODE%.
)

echo.
echo Tekan tombol apa saja untuk menutup launcher...
pause >nul

exit /b %APP_EXIT_CODE%


:PYTHON_ERROR
echo [ERROR] Python tidak terdeteksi di sistem.
goto FAILED

:VENV_ERROR
echo [ERROR] Gagal membuat virtual environment.
goto FAILED

:REQUIREMENTS_ERROR
echo [ERROR] requirements.txt tidak ditemukan.
goto FAILED

:PIP_ERROR
echo [ERROR] Gagal memperbarui pip.
goto FAILED

:DEPENDENCY_ERROR
echo [ERROR] Dependency gagal diinstall.
goto FAILED

:MAIN_ERROR
echo [ERROR] main.py tidak ditemukan.
goto FAILED

:FAILED
echo.
echo ============================================================
echo  AVENTA HFT PRO - LAUNCHER ERROR
echo ============================================================
echo.
pause
exit /b 1