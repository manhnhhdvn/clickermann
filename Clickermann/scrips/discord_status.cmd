@echo off
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 "%~dp0discord_status.py" %*
) else (
  python "%~dp0discord_status.py" %*
)
