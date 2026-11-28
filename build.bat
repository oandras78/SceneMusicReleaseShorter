@echo off
setlocal
cd /d "%~dp0"
rem Builds the Windows exe files with PyInstaller.
rem   build.bat        window version only (SceneMp3Sorter.exe)  - the quick default
rem   build.bat cli    command line version only (scenesorter.exe)
rem   build.bat all    both
rem Needs Python 3.9+ (python.org: tick "Add python.exe to PATH" and "tcl/tk and IDLE").
rem The first run downloads PyInstaller (about a minute); later runs reuse it and are much faster.

set "TARGET=%~1"
if "%TARGET%"=="" set "TARGET=gui"

set "PY="
rem Try the py launcher first, then python. Each one is actually run, because Windows ships a fake
rem python.exe (Microsoft Store shortcut) that opens the Store instead of running Python.
py -3 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if not defined PY (
    python -c "import sys" >nul 2>nul
    if not errorlevel 1 set "PY=python"
)
if not defined PY (
    echo Python was not found. Install Python 3.9+ from python.org and run this again.
    goto :fail
)

if not exist ".venv-build\Scripts\python.exe" (
    echo Creating the build environment...
    %PY% -m venv .venv-build
    if errorlevel 1 goto :fail
)
set "VPY=.venv-build\Scripts\python.exe"

"%VPY%" -c "import PyInstaller, mutagen" >nul 2>nul
if errorlevel 1 (
    echo Installing PyInstaller, first run only...
    "%VPY%" -m pip install --disable-pip-version-check -q pyinstaller mutagen
    if errorlevel 1 goto :fail
)
"%VPY%" -c "import tkinter" >nul 2>nul
if errorlevel 1 (
    echo tkinter is missing. Run the Python installer again, choose Modify and tick "tcl/tk and IDLE".
    goto :fail
)

set "ICONARGS="
set "ADDARGS="
if not exist "assets\icon.ico" if exist "tools\make_icon.py" (
    echo Drawing the icon, first run only...
    "%VPY%" -m pip install --disable-pip-version-check -q pillow
    "%VPY%" tools\make_icon.py
)
if exist "assets\icon.ico" (
    set ICONARGS=--icon assets\icon.ico
    set ADDARGS=--add-data "assets\icon.ico;assets"
)

if /i "%TARGET%"=="gui" goto :gui
if /i "%TARGET%"=="all" goto :gui
if /i "%TARGET%"=="cli" goto :cli
echo Unknown option "%TARGET%". Use: build.bat, build.bat cli or build.bat all
goto :fail

:gui
echo Building SceneMp3Sorter.exe ...
"%VPY%" -m PyInstaller --noconfirm --log-level WARN --onefile --windowed %ICONARGS% %ADDARGS% --name SceneMp3Sorter --paths src --hidden-import mutagen launcher_gui.py
if errorlevel 1 goto :fail
if /i "%TARGET%"=="all" goto :cli
goto :done

:cli
echo Building scenesorter.exe ...
"%VPY%" -m PyInstaller --noconfirm --log-level WARN --onefile --console %ICONARGS% --name scenesorter --paths src --hidden-import mutagen launcher_cli.py
if errorlevel 1 goto :fail

:done
echo.
echo Done:
dir /b dist\*.exe
if "%CI%"=="" pause
exit /b 0

:fail
echo.
echo BUILD FAILED - see the messages above.
if "%CI%"=="" pause
exit /b 1
