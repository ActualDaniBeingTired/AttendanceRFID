@echo off
title Attendance RFID server
cd /d "%~dp0server"

if not exist .env (
  copy .env.example .env >nul
  echo Created server\.env - fill in your PostgreSQL password, then run this file again.
  notepad .env
  pause
  exit /b
)

rem ---- pick the newest Python that is installed (3.9 or newer) ----
set "PYCMD="
for %%V in (3.13 3.12 3.11 3.10 3.9) do (
  if not defined PYCMD (
    py -%%V -c "import sys" >nul 2>&1 && set "PYCMD=py -%%V"
  )
)
if not defined PYCMD set "PYCMD=py"

rem ---- throw away an old environment that was built with a very old Python ----
if exist .venv\Scripts\python.exe (
  .venv\Scripts\python.exe -c "import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>&1
  if errorlevel 1 (
    echo Removing the old Python environment...
    rmdir /s /q .venv
  )
)

if not exist .venv (
  echo First run: creating Python environment with: %PYCMD%
  %PYCMD% -m venv .venv
  if errorlevel 1 (
    echo.
    echo Could not create the Python environment. Install Python 3.12 from python.org
    echo ^(tick "Add python.exe to PATH"^) and run this file again.
    pause
    exit /b
  )
)

call .venv\Scripts\activate.bat
python -c "import sys; print('Python', sys.version.split()[0])"
python -c "import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>&1
if errorlevel 1 (
  echo.
  echo WARNING: your Python is very old. If anything fails, install Python 3.12 from
  echo python.org, then run this file again.
  echo.
)

python -m pip install --upgrade pip -q
pip install -r requirements.txt -q
if errorlevel 1 (
  echo.
  echo Installing the packages failed. Check your internet connection and read the error above.
  pause
  exit /b
)

python setup_db.py %*
if errorlevel 1 ( pause & exit /b )
python run.py
pause
