@echo off
title Perp Desk - close this window to stop
cd /d "%~dp0"
python -X utf8 server.py
pause
