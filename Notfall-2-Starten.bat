@echo off
rem Sicherung einspielen (nur beim ersten Mal) und OFFLINE starten: es geht nichts nach draussen.
rem Aufruf: Sicherungsdatei und Schluesseldatei zusammen auf diese Datei ziehen.
cd /d "%~dp0"
set ERP_OFFLINE=1
if exist config.yaml goto start
if exist data\* (echo Ein frueherer Versuch ist abgebrochen: "docker compose down -v" ausfuehren und den Ordner neu entpacken. & pause & exit /b 1)
if "%~2"=="" (echo Bitte Sicherungsdatei UND Schluesseldatei auf diese Datei ziehen. & pause & exit /b 1)
set DATEI=%~1
set KEY=%~2
echo %~1| findstr /e /c:".age" >nul || (set DATEI=%~2& set KEY=%~1)
mkdir wieder 2>nul
age -d -i "%KEY%" -o wieder\sicherung.tar.gz "%DATEI%" || goto fehler
tar -xzf wieder\sicherung.tar.gz -C wieder db.sql.gz data config.yaml .env || goto fehler
move wieder\data data >nul || goto fehler
move wieder\.env .env >nul || goto fehler
rem Offline auch dann, wenn jemand spaeter "docker compose up" von Hand startet
echo.>> .env
echo ERP_OFFLINE=1>> .env
docker compose up -d db || goto fehler
:warten
timeout /t 5 /nobreak >nul
docker compose exec -T db pg_isready -U erp -d erp >nul 2>nul || goto warten
timeout /t 5 /nobreak >nul
docker compose cp wieder\db.sql.gz db:/tmp/db.sql.gz || goto fehler
docker compose exec -T db sh -c "gunzip -c /tmp/db.sql.gz | psql -q -v ON_ERROR_STOP=1 -U erp erp && rm /tmp/db.sql.gz" || goto fehler
rem config.yaml zuletzt: erst dann gilt die Wiederherstellung als gelungen
move wieder\config.yaml config.yaml >nul || goto fehler
rmdir /s /q wieder
:start
docker compose up -d --no-build || goto fehler
echo.
echo Laeuft OFFLINE: http://localhost:8000
start http://localhost:8000
pause
exit /b 0
:fehler
echo Fehler - siehe oben. Nichts wurde nach draussen gesendet.
pause
exit /b 1
