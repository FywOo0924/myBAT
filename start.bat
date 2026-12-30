@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>&1
if errorlevel 1 (set "BA_PYTHON=python") else (set "BA_PYTHON=py -3")
%BA_PYTHON% -c "import sys; assert sys.version_info >= (3, 10)"
if errorlevel 1 goto failed
set "PYTHONPATH=%CD%\.deps;%PYTHONPATH%"
%BA_PYTHON% -c "import fastapi, uvicorn, numpy, PIL" >nul 2>&1
if errorlevel 1 (
  %BA_PYTHON% -m pip install --disable-pip-version-check --target .deps "fastapi>=0.115" "uvicorn>=0.30" "numpy>=1.26" "Pillow>=9"
  if errorlevel 1 goto failed
)
if "%~1"=="" (
  %BA_PYTHON% -m ba_analyzer prepare --scan
) else (
  %BA_PYTHON% -m ba_analyzer prepare --replay "%~1"
)
if errorlevel 1 goto failed
%BA_PYTHON% -m ba_analyzer serve --open-browser --watch-replays
exit /b %errorlevel%

:failed
echo Preparation failed. Check the error above and Python 3.10+.
pause
exit /b 1
