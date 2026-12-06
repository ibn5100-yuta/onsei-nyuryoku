@echo off
chcp 65001 >nul
if not exist "%~dp0installer\uninstall.ps1" (
  echo.
  echo ZIP の中から直接開いています。
  echo 先に ZIP を右クリックして「すべて展開」を選び、展開したフォルダの中の アンインストール.bat を開いてください。
  echo.
  pause
  exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0installer\uninstall.ps1"
echo.
pause
