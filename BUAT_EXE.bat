@echo off
cd /d "%~dp0"
call .venv\Scripts\activate
pip install pyinstaller
pyinstaller --noconfirm --name "TST AUTO DETECTOR" --collect-all ultralytics --hidden-import obsws_python --hidden-import PyATEMMax app.py
copy config.json "dist\TST AUTO DETECTOR\"
pause
