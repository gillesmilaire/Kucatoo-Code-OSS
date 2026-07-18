@echo off
REM ============================================================
REM  Model Harness — web app launcher (Windows)
REM  Activates the project venv, then runs the Flask app.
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

REM Launch the web app. PORT/HOST can be overridden from the environment.
python run_webapp.py %*

endlocal
