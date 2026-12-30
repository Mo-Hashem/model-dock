@echo off
rem ============================================================
rem  Build a portable Model Dock folder in dist\model-dock\
rem  Copy dist\model-dock\ anywhere and run model-dock.exe.
rem ============================================================
setlocal
set "APP_DIR=%~dp0"
set "VENV_DIR=%APP_DIR%.build-venv"
set "WORK_DIR=%APP_DIR%.pyinstaller-build"
set "DIST_DIR=%APP_DIR%dist"
set "OUT_DIR=%DIST_DIR%\model-dock"
set "PY=%VENV_DIR%\Scripts\python.exe"

where python >nul 2>nul
if errorlevel 1 (
    echo Python was not found on PATH.
    exit /b 1
)

if not exist "%PY%" (
    echo Creating build virtual environment in .build-venv ...
    python -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo Failed to create .build-venv.
        exit /b 1
    )
)

"%PY%" -m PyInstaller --version >nul 2>nul
if errorlevel 1 (
    echo Installing PyInstaller into .build-venv ...
    "%PY%" -m pip install --upgrade pip pyinstaller
    if errorlevel 1 (
        echo Failed to install PyInstaller.
        exit /b 1
    )
)

if exist "%WORK_DIR%" rmdir /s /q "%WORK_DIR%"
if exist "%OUT_DIR%" rmdir /s /q "%OUT_DIR%"

echo Building standalone bundle ...
"%PY%" -m PyInstaller --noconfirm --clean --distpath "%DIST_DIR%" --workpath "%WORK_DIR%" "%APP_DIR%packaging\model-dock.spec"
if errorlevel 1 (
    echo PyInstaller build failed.
    exit /b 1
)

echo Copying runtime companion files ...
copy /y "%APP_DIR%config.example.json" "%OUT_DIR%\config.example.json" >nul
if errorlevel 1 goto :copy_fail
copy /y "%APP_DIR%README.md" "%OUT_DIR%\README.md" >nul
if errorlevel 1 goto :copy_fail

robocopy "%APP_DIR%launchers" "%OUT_DIR%\launchers" /E /XD __pycache__ /XF *.log /NFL /NDL /NJH /NJS /NP
if errorlevel 8 goto :copy_fail

robocopy "%APP_DIR%demo" "%OUT_DIR%\demo" /E /XD __pycache__ /XF *.pyc /NFL /NDL /NJH /NJS /NP
if errorlevel 8 goto :copy_fail

if exist "%WORK_DIR%" rmdir /s /q "%WORK_DIR%"

echo.
echo Build complete:
echo   %OUT_DIR%
echo.
echo Copy that entire folder to any deployment path and run model-dock.exe.
echo Note: config.json and logs\ are NOT copied; they are created on first run.
endlocal & exit /b 0

:copy_fail
echo Failed to copy runtime companion files into %OUT_DIR%.
exit /b 1
