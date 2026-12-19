@echo off
setlocal
cd /d "%~dp0"
title WiseWatch

rem ---- find Python (3.12 is best, 3.11 and 3.13 work too)
set "PY="
for %%V in (3.12 3.11 3.13) do (
  if not defined PY (
    py -%%V --version >nul 2>nul && set "PY=py -%%V"
  )
)
if not defined PY (
  python --version >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo.
  echo  Python is not installed yet.
  echo  Install Python 3.12 from https://www.python.org/downloads/
  echo  and tick "Add python.exe to PATH" on the first screen. Then double-click start.bat again.
  echo.
  pause
  exit /b 1
)

rem ---- first start: make a private Python folder and install the packages once
if not exist ".venv\installed-2.txt" (
  echo.
  echo  First start: setting up WiseWatch. This needs the internet once,
  echo  downloads about 1 GB and takes 5 to 15 minutes. Later starts take seconds.
  echo.
  if not exist ".venv\Scripts\python.exe" (
    %PY% -m venv .venv
    if errorlevel 1 goto fail
  )
  ".venv\Scripts\python.exe" -m pip install --upgrade pip
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 goto fail
  echo done> ".venv\installed-2.txt"
)

rem ---- your phone number and key live in .env, never in the code
if not exist ".env" copy ".env.example" ".env" >nul

echo.
echo  Starting WiseWatch. Your browser opens by itself in a few seconds.
echo  Keep this window open while you use it. Close it to stop WiseWatch.
echo.
".venv\Scripts\python.exe" -m app
echo.
echo  WiseWatch stopped.
pause
exit /b 0

:fail
echo.
echo  Setup did not finish. Check the internet connection and double-click start.bat again.
echo  If it fails again, delete the .venv folder and try once more.
echo.
pause
exit /b 1
