@echo off
setlocal
cd /d "%~dp0"
if not defined SONORA_DESKTOP_PY set "SONORA_DESKTOP_PY=%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe"
if not exist "%SONORA_DESKTOP_PY%" (
  echo Sonora desktop requires the installed 64-bit Python 3.14 runtime.
  echo Try repairing that Python installation, then run this launcher again.
  pause
  exit /b 1
)
"%SONORA_DESKTOP_PY%" -c "import webview, clr" >nul 2>nul
if errorlevel 1 (
  echo Installing Sonora's small WebView2 desktop dependency...
  "%SONORA_DESKTOP_PY%" -m pip install "pywebview==6.2.1"
  if errorlevel 1 (
    echo Could not install pywebview. Check your internet connection and try again.
    pause
    exit /b 1
  )
)
set "SONORA_APP=%~dp0"
if not exist "%SONORA_APP%\start_sonora.py" (
  echo Sonora desktop files are missing from %SONORA_APP%.
  echo Keep the make-music project files in their project folder, then retry.
  pause
  exit /b 1
)
"%SONORA_DESKTOP_PY%" "%SONORA_APP%\start_sonora.py"
if errorlevel 1 pause
endlocal
