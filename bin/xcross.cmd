@echo off
setlocal
set "PYTHONUTF8=1"
for %%I in ("%~dp0..") do set "XCROSS_ROOT=%%~fI"
python "%XCROSS_ROOT%\tools\xcross-cli\xcross.py" %*
exit /b %ERRORLEVEL%
