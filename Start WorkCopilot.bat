@echo off
rem WorkCopilot does not run on Windows directly yet: it needs Linux file protections.
rem This starts it inside the Windows Subsystem for Linux (WSL).
cd /d "%~dp0"
where wsl >nul 2>nul
if errorlevel 1 (
  echo WorkCopilot needs the Windows Subsystem for Linux, which is not installed.
  echo Follow https://learn.microsoft.com/windows/wsl/install then open this file again.
  pause
  exit /b 1
)
wsl bash ./start-workcopilot.sh
echo Inside WSL, install uv and Google Chrome there. If no browser opens, use the link shown above.
pause
