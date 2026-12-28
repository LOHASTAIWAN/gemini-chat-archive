@echo off
chcp 65001 >nul
schtasks /Delete /F /TN "Antigravity_Gemini_Archive_2200"
if %ERRORLEVEL% EQU 0 (
  echo [OK] Daily 22:00 task Antigravity_Gemini_Archive_2200 removed.
) else (
  echo [INFO] Task was not registered or already removed.
)
pause
