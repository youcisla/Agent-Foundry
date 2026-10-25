@echo off
REM install.bat — Windows CMD wrapper that delegates to install.js (Node).
REM Uses a sibling install.js when running from a checkout or installed package;
REM otherwise acquires the published package explicitly through npx.

setlocal

REM Find Node.js in PATH or standard locations
set "NODE="
where node >nul 2>nul
if %errorlevel% equ 0 set "NODE=node"
if not defined NODE if exist "%ProgramFiles%\nodejs\node.exe" set "NODE=%ProgramFiles%\nodejs\node.exe"
if not defined NODE if exist "%LOCALAPPDATA%\Programs\nodejs\node.exe" set "NODE=%LOCALAPPDATA%\Programs\nodejs\node.exe"

if not defined NODE (
    echo Node.js 22.14+ is required. Install from https://nodejs.org/
    exit /b 1
)

"%NODE%" -e "const [a,b]=process.versions.node.split('.').map(Number);process.exit(a>22||(a===22&&b>=14)?0:1)"
if errorlevel 1 (
    echo Node.js 22.14+ is required. Install from https://nodejs.org/
    exit /b 1
)

REM Resolve the install.js path relative to this script
set "SCRIPT_DIR=%~dp0"

if exist "%SCRIPT_DIR%install.js" (
    "%NODE%" "%SCRIPT_DIR%install.js" %*
) else (
    where npx >nul 2>nul
    if errorlevel 1 (
        echo npx not found. Install Node.js 22.14+ ^(includes npm and npx^) from https://nodejs.org/
        exit /b 1
    )
    call npx --yes --package @youcisla/agent-foundry agent-foundry-install %*
)

REM Propagate the installer's exit code: endlocal alone can reset it.
set "CODE=%errorlevel%"
endlocal & exit /b %CODE%
