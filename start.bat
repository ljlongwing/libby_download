@echo off
REM start.bat -- one launcher for every downloader. Extra args are passed through.
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if %ERRORLEVEL% neq 0 (
    echo Python could not be found. Please install it.
    pause
    exit /b
)

echo ===========================================
echo   Audiobook Downloaders
echo ===========================================
echo   1. Libby   (library loans)
echo   2. Chirp   (purchased books)
echo   3. Fabuly  (free public-domain classics)
echo   4. CloudLibrary (library loans)
echo.
set "CHOICE="
set /p "CHOICE=Pick a service [1-4]: "
if "%CHOICE%"=="1" set "TOOL=libby_dl.py"
if "%CHOICE%"=="2" set "TOOL=chirp_dl.py"
if "%CHOICE%"=="3" set "TOOL=fabuly_dl.py"
if "%CHOICE%"=="4" set "TOOL=cloudlibrary_dl.py"
if not defined TOOL (
    echo Invalid choice.
    pause
    exit /b
)

echo.
echo Folder layout inside MyBooks. Tokens: {title} {author} {author_initial} {narrator} {service} {slug}
echo e.g. {author}/{title}  or  {service}/{author}/{title}
set "TMPL={title}"
set /p "TMPL=Layout [{title}]: "

echo Checking requirements...
python -m pip install -r requirements.txt --quiet
if not "%TOOL%"=="fabuly_dl.py" python -m playwright install chromium

python %TOOL% --out "./MyBooks" --template "%TMPL%" %*
