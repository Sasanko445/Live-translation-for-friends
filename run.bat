@echo off
cd /d "%~dp0"
title Live Translator
rem Сторож перезапускает приложение, если оно упало, и пишет причину в logs\crash.log.
".venv\Scripts\python.exe" "app\watchdog.py" %*
pause
