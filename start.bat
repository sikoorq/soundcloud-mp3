@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe py -3 -m venv .venv || python -m venv .venv
if not exist .venv\Scripts\python.exe (
  echo Zainstaluj Python 3.10 lub nowszy z python.org i uruchom ponownie.
  pause
  exit /b 1
)
.venv\Scripts\python.exe -m pip install -q --disable-pip-version-check -U -r requirements.txt
.venv\Scripts\python.exe app.py
pause
