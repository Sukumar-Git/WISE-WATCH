@echo off
rem WiseWatch in Docker, one step: makes .env with your own password, builds, starts and opens the page.
rem   docker-start.bat            start        docker-start.bat stop      stop (your data is kept)
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\docker-start.ps1" %*
set "RC=%errorlevel%"
if "%WISEWATCH_NO_PAUSE%"=="" pause
exit /b %RC%
