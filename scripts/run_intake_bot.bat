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
2>nul ( 9>"data\locks\intake_bot.lock" call "%~f0" locked )
exit /b
:loop
echo [%date% %time%] starting intake bot >> data\logs\intake_bot.log
python -m carhunt.intake_bot >> data\logs\intake_bot.log 2>&1
echo [%date% %time%] intake bot exited, restarting in 30s >> data\logs\intake_bot.log
timeout /t 30 /nobreak > nul
goto loop
