@echo off
rem Run the suite no matter where you are: switch to this file's folder first.
cd /d "%~dp0"
python -m pytest -q %*
