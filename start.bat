@echo off
setlocal

rem ---------------------------------------------------------------------------
rem  Kucatoo-Code CLI launcher
rem
rem  Activates the local virtual environment and runs the CLI (app.py).
rem  Every argument is forwarded to the CLI, for example:
rem      start.bat
rem      start.bat ask "Explain recursion with a short example"
rem      start.bat agent "Add a Flask endpoint" --mode write_test -w .
rem      start.bat doctor
rem      start.bat models
rem ---------------------------------------------------------------------------

rem Always work from the project root: app.py loads .env from the current directory.
cd /d "%~dp0"

if not exist "venv\Scripts\activate.bat" (
    echo [ERROR] Virtual environment not found: "%~dp0venv"
    echo         Run create_venv.bat once to create it, then run start.bat again.
    echo.
    pause
    endlocal
    exit /b 1
)

echo Activating virtual environment...
call "venv\Scripts\activate.bat"
if errorlevel 1 (
    echo [ERROR] Failed to activate the virtual environment.
    echo.
    pause
    endlocal
    exit /b 1
)

echo Starting Kucatoo-Code CLI...
echo.

python app.py %*

set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] CLI exited with code %EXIT_CODE%.
    echo.
    pause
)

rem Keep the window open after an interactive session (no arguments) so the
rem final output stays readable when the file is double-clicked.
if "%~1"=="" (
    echo.
    pause
)

endlocal & exit /b %EXIT_CODE%
