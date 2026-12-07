@echo off
REM start_audiobooksdotcom.bat

cd /d "%~dp0"

where python >nul 2>nul
if %ERRORLEVEL% neq 0 (
    echo Python could not be found. Please install it.
    pause
    exit /b 1
)

echo Checking requirements...
python -m pip install -r requirements.txt --quiet

python -c "import playwright" >nul 2>nul
if %ERRORLEVEL% neq 0 (
    echo Installing Playwright...
    python -m pip install playwright
    python -m playwright install chromium
)

python audiobooksdotcom_dl.py %*
