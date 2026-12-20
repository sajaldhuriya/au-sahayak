@echo off
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File local_tools\start.ps1 -Profile Chat
if errorlevel 1 pause
