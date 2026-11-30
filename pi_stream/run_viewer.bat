@echo off
rem Starts the local LLM server if needed, then opens the viewer.
setlocal
cd /d "%~dp0"

set "PY=python"
where py >nul 2>nul && set "PY=py -3"
%PY% --version >nul 2>nul
if errorlevel 1 (
  echo Python 3 is not installed. Get it from https://www.python.org/downloads/
  pause
  exit /b 1
)

%PY% -c "import PIL" >nul 2>nul
if errorlevel 1 (
  echo Installing Pillow...
  %PY% -m pip install -r requirements.txt
)

curl -s -m 2 http://127.0.0.1:11434/api/version >nul 2>nul
if not errorlevel 1 goto viewer
where ollama >nul 2>nul
if errorlevel 1 (
  echo Ollama is not installed, so stone analysis will not work.
  echo Get it from https://ollama.com/download
  goto viewer
)
set "OLLAMA_FLASH_ATTENTION=1"
set "OLLAMA_KV_CACHE_TYPE=q8_0"
start "ollama" /min ollama serve
timeout /t 3 /nobreak >nul

:viewer
%PY% viewer.py
if errorlevel 1 pause
