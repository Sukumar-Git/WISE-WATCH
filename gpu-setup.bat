@echo off
rem Run this once on a computer with an NVIDIA graphics card. WiseWatch then uses the card by itself.
setlocal
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo  Start WiseWatch once with start.bat first, then run this again.
  pause & exit /b 1
)
nvidia-smi >nul 2>nul
if errorlevel 1 (
  echo  No NVIDIA graphics card or driver was found. WiseWatch keeps using the processor.
  pause & exit /b 1
)
echo  Downloading the graphics card version of PyTorch (about 3 GB, once)...
"%PY%" -m pip install "torch==2.16.0+cu132" "torchvision==0.29.2+cu132" --index-url https://download.pytorch.org/whl/cu132
if errorlevel 1 (
  echo  That did not work. Check the internet connection and run this again. WiseWatch still works without it.
  pause & exit /b 1
)
"%PY%" -c "import torch,sys; ok=torch.cuda.is_available(); print('  Ready:', torch.cuda.get_device_name(0) if ok else 'the card cannot be used, please update its driver'); sys.exit(not ok)"
pause
