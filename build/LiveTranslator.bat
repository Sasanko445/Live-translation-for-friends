@echo off
rem Запуск установленного переводчика со сторожем автоперезапуска.
setlocal
cd /d "%~dp0"
title Live Translator
"%~dp0runtime\python.exe" "%~dp0app\watchdog.py" %*
if errorlevel 1 pause
