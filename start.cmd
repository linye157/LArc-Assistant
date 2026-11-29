@echo off
setlocal
cd /d "%~dp0"
set "LARC_PYTHON=.venv\Scripts\python.exe"
if exist "%LARC_PYTHON%" goto dependencies

for %%V in (3.12 3.11) do (
  py -%%V -c "import struct, tkinter; assert struct.calcsize('P') == 8" >nul 2>nul
  if not errorlevel 1 (
    py -%%V -m venv .venv
    if not errorlevel 1 goto dependencies
  )
)
python -c "import struct, sys, tkinter; assert sys.version_info[:2] in [(3, 11), (3, 12)] and struct.calcsize('P') == 8" >nul 2>nul
if errorlevel 1 (
  echo Python 3.11 or 3.12 x64 with Tk is required. https://www.python.org/downloads/windows/
  goto error
)
python -m venv .venv
if errorlevel 1 goto error

:dependencies
"%LARC_PYTHON%" -c "import tkinter"
if errorlevel 1 goto error
"%LARC_PYTHON%" -c "from PIL import Image, ImageTk; from rapidocr_onnxruntime import RapidOCR" >nul 2>nul
if errorlevel 1 (
  "%LARC_PYTHON%" -m pip --version >nul 2>nul
  if errorlevel 1 "%LARC_PYTHON%" -m ensurepip
  if errorlevel 1 goto error
  "%LARC_PYTHON%" -m pip install -r requirements.txt
  if errorlevel 1 goto error
)
"%LARC_PYTHON%" -m arc_assistant %*
if errorlevel 1 goto error
exit /b 0
:error
pause
exit /b 1
