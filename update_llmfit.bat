@echo off
REM LABEL: Update LLMFIT
REM DESCRIPTION: Update the llmfit CLI with scoop
setlocal
title Update LLMFIT

where scoop >nul 2>nul
if errorlevel 1 (
    echo scoop was not found on PATH. Install llmfit updates manually.
    goto :done
)

echo Installed version:
llmfit --version
echo.

REM Windows cannot replace a running llmfit.exe, so stop the backend first.
tasklist /FI "IMAGENAME eq llmfit.exe" 2>nul | find /I "llmfit.exe" >nul
if not errorlevel 1 (
    echo Stopping running llmfit processes, including the dashboard backend ...
    taskkill /IM llmfit.exe /F >nul 2>nul
)

call scoop update
call scoop update llmfit
if errorlevel 1 (
    echo.
    echo Update failed. Check the error above.
    goto :done
)

echo.
echo New version:
llmfit --version
echo.
echo Restart the dashboard with run.bat. It starts the llmfit backend again.

:done
echo.
pause
exit /b 0
