@echo off
setlocal
cd /d "%~dp0"
tasklist /FI "IMAGENAME eq OtherPOV.exe" 2>nul | find /I "OtherPOV.exe" >nul && (
  echo OtherPOV is still running. Right-click its icon by the clock, choose Quit, then run this again.
  pause & exit /b 1
)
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
set ISCC=
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not defined ISCC goto noinstaller
echo Making the installer...
for /f %%v in ('.build\Scripts\python -c "import otherpov; print(otherpov.__version__)"') do set VERSION=%%v
"%ISCC%" /Q "/DVersion=%VERSION%" installer.iss || goto failed
echo.
.build\Scripts\python server\pack.py || goto failed
echo Done. The installer is dist\OtherPOV-Setup.exe.
echo To publish it, make a GitHub release with the tag %VERSION% and attach these three files from dist:
echo   OtherPOV-Setup.exe   OtherPOV-Server.tar.gz   install-server.sh
explorer dist
pause
exit /b 0
:noinstaller
echo.
echo Done. Your app is dist\OtherPOV\OtherPOV.exe (keep it in that folder).
echo To also get OtherPOV-Setup.exe, which the Update button needs, run this once and build again:
echo   winget install JRSoftware.InnoSetup
explorer dist\OtherPOV
pause
exit /b 0
:failed
echo.
echo The build didn't finish. The reason is above.
pause
exit /b 1
