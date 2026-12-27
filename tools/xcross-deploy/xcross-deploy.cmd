@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
if exist "%SCRIPT_DIR%.venv\Scripts\python.exe" (
    "%SCRIPT_DIR%.venv\Scripts\python.exe" "%SCRIPT_DIR%xcross_deploy.py" %*
) else (
    python "%SCRIPT_DIR%xcross_deploy.py" %*
)
exit /b %ERRORLEVEL%
