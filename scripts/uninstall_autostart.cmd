@echo off
rem One-click: remove the logon auto-start scheduled task created by install_autostart.cmd.
setlocal EnableExtensions
title AICIVS Lab - Uninstall Auto-Start
echo [AICIVS] Removing scheduled task "AICIVS-Lab-Start" ...
echo.
call "%~dp0start_lab.cmd" -UninstallTask
set "RC=%errorlevel%"
exit /b %RC%
