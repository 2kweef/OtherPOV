@echo off
setlocal
cd /d "%~dp0"
set PY=py -3.12
%PY% --version >nul 2>&1 || (
  echo This needs Python 3.12. Get it from https://www.python.org/downloads/release/python-31210/
  echo Newer versions don't work yet, because the text reader has no build for them.
  pause & exit /b 1
)
if not exist .build ( %PY% -m venv .build || goto failed )
echo Installing what the build needs. The first time takes a few minutes.
.build\Scripts\python -m pip install -q -e ".[build]" || goto failed
if not exist bin\yt-dlp.exe ( .build\Scripts\python tools\fetch_bins.py || goto failed )
.build\Scripts\python -m PyInstaller --noconfirm OtherPOV.spec || goto failed
echo Checking the finished app...
set OTHERPOV_HOME=%TEMP%\OtherPOV-selftest
start /wait "" dist\OtherPOV\OtherPOV.exe --self-test
if errorlevel 1 ( type "%OTHERPOV_HOME%\self-test.txt" & goto failed )
echo.
echo Done. Your app is dist\OtherPOV\OtherPOV.exe (keep it in that folder).
explorer dist\OtherPOV
pause
exit /b 0
:failed
echo.
echo The build didn't finish. The reason is above.
pause
exit /b 1
