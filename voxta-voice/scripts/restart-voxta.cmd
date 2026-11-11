@echo off
REM ===========================================================================
REM restart-voxta.cmd — restart the Voxta server to free its VRAM.
REM
REM Used as the voxta-voice plugin's `restart_command` when the unload timer
REM fires. Voxta's own unload endpoint (DELETE /api/runtime) is role-gated and
REM returns 403 for an API key, so a clean stop/start is the only mechanism
REM that actually returns the VRAM from an app-scoped key.
REM
REM Measured on this host: ~6.5 GB -> ~2.7 GB resident after the stop.
REM Costs a cold start on the next request (TTS tens of seconds, STT ~94 s),
REM which is why the plugin defaults to not doing this.
REM ===========================================================================
setlocal

set "VOXTA_DIR=%LOCALAPPDATA%\Voxta"
set "VOXTA_EXE=%VOXTA_DIR%\Voxta.Server.exe"

if not exist "%VOXTA_EXE%" (
  echo restart-voxta: not found: %VOXTA_EXE% 1>&2
  exit /b 1
)

REM Stop the server; /T takes the module workers (chatterbox, sensevoice) with it.
REM Never pattern-match python.exe: Hermes's own gateway runs on that image name.
taskkill /F /T /IM Voxta.Server.exe >nul 2>&1

REM ping, not timeout: a GNU coreutils `timeout` earlier on PATH would eat /t.
ping -n 4 127.0.0.1 >nul 2>&1

REM Voxta must start from ITS directory — launched from elsewhere it dies at
REM startup with "No Serilog:Using configuration section is defined".
REM Start-Process, not `start /B`: start shares the caller's console and job, so
REM a caller reading our output over a pipe (Python subprocess with PIPE) blocks
REM until the SERVER exits. Start-Process creates a genuinely detached process.
powershell -NoProfile -WindowStyle Hidden -Command ^
  "Start-Process -FilePath '%VOXTA_EXE%' -WorkingDirectory '%VOXTA_DIR%' -WindowStyle Hidden"

exit /b 0
