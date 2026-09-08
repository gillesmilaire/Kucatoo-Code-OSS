@echo off
REM Check if Python is available
python --version >nul 2>&1
if errorlevel 1 (
    echo Error: Python is not found in PATH.
    echo Please install Python or add it to your system PATH.
    pause
    exit /b 1
)

REM Create virtual environment if it doesn't exist
if not exist "venv\" (
    echo Creating virtual environment...
    python -m venv venv
) else (
    echo Virtual environment already exists.
)

REM Activate virtual environment
echo Activating virtual environment...
call venv\Scripts\activate

REM Upgrade pip
echo Upgrading pip...
python -m pip install --upgrade pip

REM Install requirements
echo Installing requirements from requirements.txt...
pip install -r requirements.txt

echo.
echo Virtual environment setup complete!
echo.
echo Starting new command prompt with virtual environment activated...
echo To exit, type 'deactivate' or close this window.
echo.
cmd /k