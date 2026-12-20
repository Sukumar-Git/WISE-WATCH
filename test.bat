@echo off
rem One command for all tests, with coverage:  test.bat    (extra words go to pytest, e.g. test.bat -k roles)
setlocal
cd /d "%~dp0"
set "PY="
for %%V in (3.12 3.11 3.13) do (
  if not defined PY (
    py -%%V --version >nul 2>nul && set "PY=py -%%V"
  )
)
if not defined PY set "PY=python"
if not exist ".venv\Scripts\python.exe" (
  %PY% -m venv .venv
  if errorlevel 1 exit /b 1
)
".venv\Scripts\python.exe" -m pip install -q -r requirements-dev.txt
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m pytest --cov %*
exit /b %errorlevel%
