@echo off
cd /d "C:\Users\User\Desktop\Car Hunt"
if not exist data\logs mkdir data\logs
set PYTHONUNBUFFERED=1
rem Single instance. The scheduled task only starts this file and returns, so
rem every extra start (watchdog, Resume, a second logon) used to add one more
rem loop: 330 of them on 2026-12-05. Handle 9 keeps the lock file open for
rem writing while the loop runs; a second copy cannot open it and exits here.
if not exist data\locks mkdir data\locks
if "%~1"=="locked" goto loop
2>nul ( 9>"data\locks\monitor.lock" call "%~f0" locked )
exit /b
:loop
echo [%date% %time%] starting channel monitor >> data\logs\monitor.log
python -m carhunt.telegram_monitor >> data\logs\monitor.log 2>&1
echo [%date% %time%] monitor exited, restarting in 60s >> data\logs\monitor.log
timeout /t 60 /nobreak > nul
goto loop
