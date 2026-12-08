@echo off
cd /d "%~dp0"
python recorder\server.py
if errorlevel 1 pause
