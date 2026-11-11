@echo off
REM ===========================================================================
REM start-voxta.cmd — start the Voxta server only if it is not already running.
REM
REM Used as the voxta-voice plugin's `start_command`. The client runs it when a
REM request gets a refused connection, so a server that was stopped (or whose
REM restart did not take) comes back instead of surfacing Errno 10061 to the
REM user as "Read aloud failed".
REM
REM Never kills anything: unlike restart-voxta.cmd this must not interrupt a
REM live chat, and it is safe to call while the server is starting.
REM ===========================================================================
setlocal

set "VOXTA_DIR=%LOCALAPPDATA%\Voxta"
set "VOXTA_EXE=%VOXTA_DIR%\Voxta.Server.exe"

if not exist "%VOXTA_EXE%" (
  echo start-voxta: not found: %VOXTA_EXE% 1>&2
  exit /b 1
)

REM Already up? Exit quietly. curl ships with Windows 10+.
curl -s -o nul -m 2 http://127.0.0.1:5384/ >nul 2>&1
if not errorlevel 1 exit /b 0

REM Voxta must start from ITS directory — launched from elsewhere it dies at
REM startup with "No Serilog:Using configuration section is defined".
REM Start-Process, not `start /B`: start shares the caller's console and job, so
REM a caller reading our output over a pipe blocks until the SERVER exits.
powershell -NoProfile -WindowStyle Hidden -Command ^
  "Start-Process -FilePath '%VOXTA_EXE%' -WorkingDirectory '%VOXTA_DIR%' -WindowStyle Hidden"

exit /b 0
