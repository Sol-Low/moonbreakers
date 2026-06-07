@echo off
rem ── Moon Breakers LAN client launcher ───────────────────────────────────────
rem Double-click this (do NOT run mb_lan.exe directly): the "standalone-build" arg
rem is what selects the standalone / UberNet-client mode.
rem
rem Place this file next to mb_lan.exe inside your Steam install:
rem   ...\steamapps\common\Moon Breakers\
rem mb_lan.exe is built per-server with build_lan_client.sh (it bakes in the
rem server's LAN IP — that address is NOT in this .bat). All other files it needs
rem (media/, DLLs incl. the debug CRT, steam_appid.txt) already ship in the depot.
rem The backend must be running on the server:  ./run_server.sh --lan
cd /d "%~dp0"
mb_lan.exe standalone-build
