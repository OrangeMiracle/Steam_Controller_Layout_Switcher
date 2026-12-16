@echo off
setlocal
set "APP_DIR=%~dp0"

where pythonw.exe >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    start "" /D "%APP_DIR%" pythonw.exe "%APP_DIR%main.py" %*
    exit /b 0
)

if exist "%LOCALAPPDATA%\Programs\Python\Python314\pythonw.exe" (
    start "" /D "%APP_DIR%" "%LOCALAPPDATA%\Programs\Python\Python314\pythonw.exe" "%APP_DIR%main.py" %*
    exit /b 0
)

where pyw.exe >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    start "" /D "%APP_DIR%" pyw.exe "%APP_DIR%main.py" %*
    exit /b 0
)

start "" /D "%APP_DIR%" python.exe "%APP_DIR%main.py" %*
exit /b 0
