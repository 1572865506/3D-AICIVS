@echo off
rem One-click: register a Windows Scheduled Task that runs start_lab.ps1 at every logon.
rem Double-click this once (UAC will be requested). Uninstall: uninstall_autostart.cmd
setlocal EnableExtensions
title AICIVS Lab - Install Auto-Start
echo [AICIVS] Registering scheduled task "AICIVS-Lab-Start" ...
echo.
call "%~dp0start_lab.cmd" -InstallTask -NoDaemon
set "RC=%errorlevel%"
echo.
if "%RC%"=="0" (echo [AICIVS] Auto-start installed. It will run at next logon.) else (echo [AICIVS] Failed, exit code %RC%.)
exit /b %RC%
