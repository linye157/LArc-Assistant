@echo off
setlocal
cd /d "%~dp0"
set "LARC_PYTHON=.venv\Scripts\python.exe"
if exist "%LARC_PYTHON%" goto run

python -c "import sys; assert sys.version_info >= (3, 11)" >nul 2>nul
if errorlevel 1 (
  echo Python 3.11+ x64 is required.
  goto error
)
python -m venv .venv
if errorlevel 1 goto error
"%LARC_PYTHON%" -m pip install -r requirements.txt
if errorlevel 1 goto error

:run
"%LARC_PYTHON%" -m larc %*
if errorlevel 1 goto error
exit /b 0
:error
pause
exit /b 1
