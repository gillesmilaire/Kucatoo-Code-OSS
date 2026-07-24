@echo off
REM ============================================================
REM  Model Harness — web app launcher (Windows)
REM  Activates the project venv, ensures the supervisor
REM  (server_manager.py on :5001) is up, then asks it to start
REM  the Flask app. Run "python run_webapp.py" directly if you
REM  want the old foreground behaviour.
REM ============================================================
setlocal

REM Resolve the directory this script lives in, so it works no matter
REM what the current working directory is when it's invoked.
cd /d "%~dp0"

REM Activate the virtual environment (Windows layout: venv\Scripts\).
if not exist "venv\Scripts\activate.bat" (
    echo [start.bat] venv not found at "venv\Scripts\activate.bat".
    echo             Create it first with: python -m venv venv
    exit /b 1
)
call "venv\Scripts\activate.bat"

REM Ensure the supervisor is running (detached, minimized window).
curl -s -m 2 http://127.0.0.1:5001/server/status >nul 2>&1
if errorlevel 1 (
    start /min "" "venv\Scripts\python.exe" server_manager.py
    REM Give the manager a moment to bind :5001.
    timeout /t 2 /nobreak >nul
)

REM Ask the supervisor to start the web server. PORT/HOST can be
REM overridden from the environment for the server itself.
curl -s -X POST http://127.0.0.1:5001/server/start
echo.
echo [start.bat] Web UI: http://127.0.0.1:5000  (manager: http://127.0.0.1:5001)

endlocal
