@echo off
rem Einmal ausfuehren, solange alles in Ordnung ist (braucht Internet, Docker Desktop und age).
cd /d "%~dp0"
where docker >nul 2>nul || (echo Docker Desktop fehlt: https://www.docker.com & pause & exit /b 1)
where age >nul 2>nul || (echo age fehlt: in PowerShell "winget install FiloSottile.age" & pause & exit /b 1)
set DB_PASSWORD=nur-zum-bauen
docker compose pull db || goto fehler
docker compose build app || goto fehler
echo Fertig. Der PC ist vorbereitet.
pause
exit /b 0
:fehler
echo Fehler - siehe oben.
pause
exit /b 1
