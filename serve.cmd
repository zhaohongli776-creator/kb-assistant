@echo off
rem KB Assistant: start the API on 8000 no matter where you call this from.
rem The window stays in the foreground on purpose -- close it (or Ctrl+C) to stop.
rem Tests do not need this: they use TestClient and their own temp upload dirs.
cd /d "%~dp0"
setlocal

netstat -ano | findstr /r /c:":8000 .*LISTENING" >nul 2>&1
if not errorlevel 1 (
    echo Port 8000 is already taken. Whoever owns it is serving this app:
    echo     curl.exe -s http://127.0.0.1:8000/health
    echo Stop that process first if you want a fresh one.
    pause
    exit /b 1
)

echo KB Assistant -> http://127.0.0.1:8000/docs
echo Swagger UI is self-hosted, no internet needed.
echo Press Ctrl+C to stop.
echo.
python -m uvicorn main:app --port 8000
pause
