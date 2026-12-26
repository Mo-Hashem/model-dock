@echo off
rem ============================================================
rem  Model Dock launcher
rem  Double-click, or run from any folder:  dock.cmd [--port 9000]
rem ============================================================
setlocal
set "APP_DIR=%~dp0"
cd /d "%APP_DIR%"

where python >nul 2>nul
if errorlevel 1 (
    echo Python was not found on PATH.
    echo Install Python 3.12 from https://www.python.org/ and tick
    echo "Add python.exe to PATH" during setup.
    echo.
    pause
    exit /b 1
)

python -m dock %*
set "EXITCODE=%errorlevel%"

if not "%EXITCODE%"=="0" (
    echo.
    echo Model Dock exited with code %EXITCODE%.
    echo.
    pause
)

endlocal & exit /b %EXITCODE%
