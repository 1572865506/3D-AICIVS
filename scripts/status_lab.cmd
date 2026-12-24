@echo off
rem Double-click health check for the 3D-AICIVS lab (read-only, no changes).
setlocal EnableExtensions
title AICIVS Lab Status
call "%~dp0start_lab.cmd" -Status
exit /b %errorlevel%
