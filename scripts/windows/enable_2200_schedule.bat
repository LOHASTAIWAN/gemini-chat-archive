@echo off
chcp 65001 >nul
echo ============================================================
echo   Register Daily 22:00 Task: Antigravity_Gemini_Archive_2200
echo   (Standard User Privilege - No Admin Required)
echo ============================================================
set "PS_SCRIPT=%~dp0run_sync.ps1"
schtasks /Create /F /SC DAILY /ST 22:00 /TN "Antigravity_Gemini_Archive_2200" /TR "powershell.exe -WindowStyle Hidden -NoProfile -ExecutionPolicy Bypass -File \"%PS_SCRIPT%\""
if %ERRORLEVEL% EQU 0 (
  echo.
  echo [OK] Scheduled daily at 22:00 successfully!
  schtasks /Query /TN "Antigravity_Gemini_Archive_2200" /FO LIST
) else (
  echo.
  echo [ERROR] Failed to register schedule. Error code: %ERRORLEVEL%
)
pause
