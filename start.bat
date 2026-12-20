@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo Creating virtual environment...
    py -3 -m venv .venv >nul 2>&1
    if not exist "%PY%" python -m venv .venv
)
if not exist "%PY%" goto fail
"%PY%" -c "import fastapi, uvicorn, websockets, numpy, cv2, PIL, httpx, laspy, trimesh, openpyxl, reportlab" >nul 2>&1
if not errorlevel 1 goto launch
echo Installing dependencies via pip...
"%PY%" -m pip install -r requirements.txt
if errorlevel 1 goto fail
"%PY%" -c "from app.server import api"
if errorlevel 1 goto fail
:launch
"%PY%" run.py %*
if errorlevel 1 goto fail
exit /b 0
:fail
echo.
echo Start failed. Please check the messages above or see README.md.
pause
exit /b 1