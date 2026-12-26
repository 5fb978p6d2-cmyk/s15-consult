@echo off
rem Builds both apps into dist\ on this PC. Releases are built by GitHub Actions.
cd /d "%~dp0"
py -m pip install --upgrade pyinstaller pyserial
py -m PyInstaller --noconfirm --onefile --name "S15 Register Scan" scan_registers.py
py -m PyInstaller --noconfirm --onefile --name "S15 Consult" --add-data "dashboard.html;." dashboard.py
echo.
echo Done. Apps are in %~dp0dist
pause
