@echo off
rem Moon Breakers LAN client. Double-click this (not mb_lan.exe directly).
rem It asks for the server's IP — press Enter to keep the last one — then re-points
rem mb_lan.exe and launches. The backend must be up on the server: ./run_server.sh --lan
rem
rem This is a reference copy; build_lan_client.sh regenerates this plus mb_setip.ps1
rem (which carries the binary offsets) and an initial mb_server_ip.txt into the game dir.
cd /d "%~dp0"
set "CUR="
if exist "%~dp0mb_server_ip.txt" set /p CUR=<"%~dp0mb_server_ip.txt"
if defined CUR (
  set /p "NEWIP=Server IP [%CUR%]: "
) else (
  set /p "NEWIP=Enter server IP (e.g. 192.168.1.50): "
)
if not defined NEWIP set "NEWIP=%CUR%"
if not defined NEWIP echo No IP entered. & pause & exit /b 1
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0mb_setip.ps1" -Ip "%NEWIP%"
if errorlevel 1 echo Could not set server IP. & pause & exit /b 1
mb_lan.exe standalone-build
