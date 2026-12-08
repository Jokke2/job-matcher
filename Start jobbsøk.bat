@echo off
REM Henter nye stillinger, scorer dem, og apner appen i nettleseren.
REM Dobbeltklikk denne fila. La vinduet sta apent mens du bruker appen -
REM lukker du det, stopper serveren.
cd /d "%~dp0"
title Jobbsok

echo ==========================================
echo   Henter og scorer nye stillinger
echo ==========================================
echo.
".venv\Scripts\python.exe" -m jobsearch.oppdater
if errorlevel 1 (
    echo.
    echo Noe gikk galt under oppdateringen. Se meldingen over.
    pause
    exit /b 1
)

echo.
echo ==========================================
echo   Apner http://localhost:8000
echo   Lukk dette vinduet for a stoppe appen.
echo ==========================================
echo.

REM Apner nettleseren noen sekunder etter at serveren har rukket a starte.
start "" /b cmd /c "timeout /t 3 >nul & start """" http://localhost:8000"
".venv\Scripts\python.exe" -m jobsearch.web

pause
