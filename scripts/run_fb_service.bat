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
2>nul ( 9>"data\locks\fb_service.lock" call "%~f0" locked )
exit /b
:loop
echo [%date% %time%] starting facebook service >> data\logs\fb_service.log
python -m carhunt.fb_service --per-cycle 3 --rest 900 --scrolls 30 >> data\logs\fb_service.log 2>&1
echo [%date% %time%] facebook service exited, restarting in 120s >> data\logs\fb_service.log
timeout /t 120 /nobreak > nul
goto loop
