@echo off
REM LABEL: LLMFIT Dashboard
REM DESCRIPTION: Hardware and model-fit dashboard with Ollama downloads
setlocal
cd /d "%~dp0"
if not defined LLMFIT_DASHBOARD_PORT set LLMFIT_DASHBOARD_PORT=5000
set PYTHONUNBUFFERED=1
title LLMFIT Dashboard
echo LLMFIT Dashboard
echo Browser dashboard: http://127.0.0.1:%LLMFIT_DASHBOARD_PORT%
echo Backend API:       http://127.0.0.1:8787 (used by the dashboard)
echo.

if not exist ".venv_llmfit\Scripts\python.exe" (
    echo Creating virtual environment .venv_llmfit ...
    py -m venv .venv_llmfit
    if errorlevel 1 goto setup_failed
    call .venv_llmfit\Scripts\activate
    echo Installing LLMFIT Dashboard in editable mode ...
    python -m pip install -e ".[dev]"
    if errorlevel 1 goto setup_failed
) else (
    call .venv_llmfit\Scripts\activate
)

:run
REM Run the dashboard server, which starts or reuses the LLMFIT backend.
py -m server

echo.
echo ----------------------------------------
echo  Dashboard stopped.
choice /C RQ /N /M "Press [R] to restart, [Q] to quit: "
if errorlevel 2 goto :end
if errorlevel 1 goto :run

:end
exit /b 0

:setup_failed
echo Failed to prepare the dashboard environment. Check the error above.
pause
exit /b 1
