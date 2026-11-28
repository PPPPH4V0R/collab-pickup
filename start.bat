@echo off
rem One-click start for local runs on Windows: double-click this file.
rem   1. starts the private PostgreSQL instance (port 5434) if it is not running
rem   2. applies any new migrations
rem   3. asks whether to reset the demo data (answers No after 5 seconds)
rem   4. opens two more windows: MockPay, the payment provider (port 4000),
rem      and the payment worker
rem   5. opens the customer site and the staff site (two browser tabs) and
rem      starts the service on http://127.0.0.1:8000
rem Press Ctrl+C here to stop the service, and close the MockPay and worker
rem windows. The database keeps running; stop.bat stops it.
setlocal
cd /d "%~dp0"
set PY=.venv\Scripts\python.exe
set PGBIN=C:\Program Files\PostgreSQL\18\bin

echo [1/5] Database
"%PGBIN%\pg_ctl.exe" -D .pgdata status >nul 2>&1
if errorlevel 1 (
    "%PGBIN%\pg_ctl.exe" -D .pgdata -l .pgdata.log -o "-p 5434" -w start
) else (
    echo   already running
)

echo [2/5] Migrations
%PY% migrate.py || goto :failed

echo [3/5] Demo data
choice /C YN /T 5 /D N /M "  Reset the demo data (all orders are deleted)"
if errorlevel 2 (
    echo   kept as it is
) else (
    %PY% seed.py || goto :failed
)

echo [4/5] Payment provider and payment worker
start "MockPay (port 4000)" cmd /k %PY% -m uvicorn mockpay.app:app --host 127.0.0.1 --port 4000 --no-access-log
start "Payment worker" cmd /k %PY% -m app.worker

echo [5/5] Service
echo   Customer site: http://127.0.0.1:8000/customer
echo   Staff site:    http://127.0.0.1:8000/staff
echo   Contract:      http://127.0.0.1:8000/docs
echo   Press Ctrl+C to stop.
rem Open both sites a few seconds later, once the service is listening.
rem Each tab keeps its own login, so one can be a customer and the other staff.
start "" /b cmd /c "timeout /t 3 /nobreak >nul & start http://127.0.0.1:8000/customer & start http://127.0.0.1:8000/staff"
%PY% -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log
goto :eof

:failed
echo.
echo Something went wrong (see the message above).
pause
