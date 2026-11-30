@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"

echo ==========================================
echo  BOSS auto apply - morning start
echo ==========================================
echo.

echo [1/3] start Chrome with data\chrome_profile
python main.py browser
if errorlevel 1 goto fail

echo.
echo [2/3] self check: window visibility + login
python check_visible.py
if errorlevel 1 (
  echo.
  echo   >>> Fix the problems above first: restore the Chrome window, do NOT minimize <<<
  echo.
  pause
)

echo.
echo [3/3] ready. run these:
echo.
echo    python collect_cdp.py --pages 16     collect round 1 (~6 min)
echo    python collect_cdp.py --pages 16     collect round 2
echo    python rank_cdp.py                    rank and filter
echo    python send_cdp.py --limit 10         send (~2 min each)
echo.
echo   Keep the Chrome window visible during the whole run.
echo ==========================================
pause
exit /b 0

:fail
echo.
echo [FAIL] Chrome did not start. Check:
echo   1. port 9222 already in use by another Chrome
echo   2. data\chrome_profile locked by another program
echo   3. restore backup: copy data\archive\chrome_profile_backup_20261127
echo      back to data\chrome_profile
pause
exit /b 1
