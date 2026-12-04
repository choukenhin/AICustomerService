@echo off
cd /d "%~dp0backend"

if exist ".venv\Scripts\python.exe" goto run

echo [First run] Creating Python environment and installing packages...
python -m venv .venv
if errorlevel 1 goto nopython
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail

:run
echo.
echo  AI Customer Service backend is starting...
echo  Chat page : http://localhost:8000
echo  Admin page: http://localhost:8000/admin
echo  Close this window to stop the server.
echo  Edits to backend\*.py are reloaded automatically (--reload, development only).
echo.
start "" http://localhost:8000
".venv\Scripts\python.exe" -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload
pause
exit /b 0

:nopython
echo Python not found. Please install Python 3.10 or later first.
:fail
pause
exit /b 1
