@echo off
REM Henter og scorer nye stillinger uten a apne appen.
REM Nyttig hvis appen allerede kjorer i et annet vindu - da er det bare a
REM oppdatere nettleseren etterpa.
cd /d "%~dp0"
title Jobbsok - oppdatering

REM Pakken er installert i .venv, ikke i system-Python. Kjorer du
REM "python -m jobsearch.oppdater" rett i et PowerShell-vindu, faar du
REM "No module named 'jobsearch'" - bruk denne fila i stedet.
if not exist ".venv\Scripts\python.exe" (
    echo Fant ikke .venv - kjor forst:
    echo     python -m venv .venv
    echo     .venv\Scripts\python.exe -m pip install -r requirements.txt
    echo     .venv\Scripts\python.exe -m pip install -e .
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -m jobsearch.oppdater
echo.
pause
