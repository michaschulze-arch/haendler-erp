@echo off
cd /d "%~dp0"
echo ACHTUNG: Ab jetzt meldet DIESER PC an Amazon, eBay, DHL usw.
echo Nur fortfahren, wenn der Hauptserver AUS ist und nach einem Angriff alle Passwoerter neu sind.
set /p OK=Zum Fortfahren ONLINE eingeben:
if not "%OK%"=="ONLINE" exit /b 1
set ERP_OFFLINE=0
docker compose up -d --no-build
pause
