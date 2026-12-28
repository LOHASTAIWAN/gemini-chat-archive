@echo off
chcp 65001 >nul
echo ============================================================
echo   Gemini Chat Archive - Instant Encrypted Sync to GitHub
echo ============================================================
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_sync.ps1"
if %ERRORLEVEL% EQU 0 (
  echo.
  echo [DONE] Sync completed! Visit: https://lohastaiwan.github.io/gemini-chat-archive/
) else (
  echo.
  echo [ERROR] Sync exited with code %ERRORLEVEL%.
)
pause
