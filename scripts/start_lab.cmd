@echo off
rem ============================================================================
rem  3D-AICIVS Offline Lab - double-click launcher (Windows)
rem  Wraps start_lab.ps1: auto-elevates via UAC, then keeps the window open.
rem  Put this .cmd next to start_lab.ps1 and double-click it.
rem  Optional args are forwarded, e.g.:  start_lab.cmd -Status
rem ============================================================================
setlocal EnableExtensions
title AICIVS Lab Launcher

set "PS1=%~dp0start_lab.ps1"
if not exist "%PS1%" (
  echo [AICIVS] start_lab.ps1 not found next to this .cmd:
  echo          %PS1%
  echo          Copy BOTH files into the same folder and try again.
  echo.
  pause
  exit /b 1
)

rem Use pushd so a UNC path (\\wsl.localhost\...) also works.
pushd "%~dp0" >nul 2>&1

echo [AICIVS] Starting lab (a UAC prompt may appear) ...
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%PS1%" -Pause %*
set "RC=%errorlevel%"

echo.
if not "%RC%"=="0" (
  echo [AICIVS] Exit code %RC% - please copy the red lines above.
) else (
  echo [AICIVS] Done.
)

popd >nul 2>&1
exit /b %RC%
