@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
if not exist "data\auto_log" mkdir "data\auto_log"
set LOGF=data\auto_log\auto.log

rem ---- single instance lock via lock_guard.py (auto-recovers stale locks) ----
python lock_guard.py acquire
if errorlevel 1 (
  echo [%date% %time%] lock busy or error, skip >> "%LOGF%"
  exit /b 1
)

if /i "%~1"=="collect" goto collect
if /i "%~1"=="send" goto send
if /i "%~1"=="prepare" goto prepare
goto usage

:prepare
echo [%date% %time%] prepare start >> "%LOGF%"
python main.py browser >> "%LOGF%" 2>&1
ping -n 7 127.0.0.1 >nul
python check_visible.py >> "%LOGF%" 2>&1
if errorlevel 1 (
  echo [%date% %time%] ABORT: window hidden or not logged in >> "%LOGF%"
python lock_guard.py release >nul 2>&1
  exit /b 1
)
echo [%date% %time%] prepare ok >> "%LOGF%"
python lock_guard.py release >nul 2>&1
exit /b 0

:collect
call "%~f0" prepare
if errorlevel 1 exit /b 1
echo [%date% %time%] collect start >> "%LOGF%"
python collect_cdp.py --pages 16 >> "%LOGF%" 2>&1
python collect_cdp.py --pages 16 >> "%LOGF%" 2>&1
python rank_cdp.py >> "%LOGF%" 2>&1
echo [%date% %time%] collect done >> "%LOGF%"
python lock_guard.py release >nul 2>&1
exit /b 0

:send
call "%~f0" prepare
if errorlevel 1 exit /b 1
set LIMIT=%~2
if "%LIMIT%"=="" set LIMIT=8
echo [%date% %time%] send start limit=%LIMIT% >> "%LOGF%"
python send_cdp.py --limit %LIMIT% >> "%LOGF%" 2>&1
echo [%date% %time%] send done >> "%LOGF%"
python lock_guard.py release >nul 2>&1
exit /b 0

:usage
echo usage:
echo    AUTO.bat prepare        start Chrome + self check
echo    AUTO.bat collect        collect 2 rounds + rank
echo    AUTO.bat send [N]       send N messages (default 8)
python lock_guard.py release >nul 2>&1
exit /b 2
