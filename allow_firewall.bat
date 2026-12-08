@echo off
net session >nul 2>&1
if %errorlevel% neq 0 (
  echo Please right-click this file and choose "Run as administrator".
  pause
  exit /b
)
netsh advfirewall firewall delete rule name="AttendanceRFID" >nul 2>&1
netsh advfirewall firewall add rule name="AttendanceRFID" dir=in action=allow protocol=TCP localport=8000 profile=any
echo.
echo Port 8000 is now open for the ESP32.
pause
