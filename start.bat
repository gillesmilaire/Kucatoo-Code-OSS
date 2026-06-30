@echo off
setlocal enabledelayedexpansion

echo ============================================
echo   Apps-Pids — Development Process Monitor
echo ============================================
echo.

REM Activate the virtual environment
if not exist "venv\Scripts\activate.bat" (
    echo [ERROR] Virtual environment not found at venv\Scripts\activate.bat
    echo Run create_venv.bat first to set up the environment.
    pause
    exit /b 1
)

echo Activating virtual environment...
call "venv\Scripts\activate.bat"

REM Load .env (dotenv handles this, but explicit set for clarity)
if exist ".env" (
    for /f "usebackq tokens=1,2 delims==" %%A in (".env") do (
        if not "%%A"=="" if not "%%A"=="REM" if not "%%A"=="# " (
            set "%%A=%%B"
        )
    )
)

REM Start the app
echo.
echo Starting Apps-Pids on port %PORT% (default: 5050)...
echo Press Ctrl+C to stop.
echo.

python app.py

endlocal
