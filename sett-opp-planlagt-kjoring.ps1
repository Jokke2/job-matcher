# Setter opp daglig kjoring via Windows Task Scheduler.
# Kjor en gang, i et vanlig PowerShell-vindu (ikke som administrator):
#
#     powershell -ExecutionPolicy Bypass -File .\sett-opp-planlagt-kjoring.ps1
#
# Oppgaven kjorer kl. 06:00 hver dag og henter nye stillinger fra NAV,
# scorer dem mot profilen din og skriver dagens rapport. Den bruker ingen
# betalte tjenester - alt skjer lokalt.

$ErrorActionPreference = "Stop"

$prosjekt = $PSScriptRoot
$python   = Join-Path $prosjekt ".venv\Scripts\python.exe"
$navn     = "Jobbsok - daglig oppdatering"

if (-not (Test-Path $python)) {
    Write-Error "Fant ikke $python. Kjor forst:  python -m venv .venv"
}

# Kjor uten synlig vindu, med prosjektmappa som arbeidskatalog.
$handling = New-ScheduledTaskAction -Execute $python `
    -Argument "-m jobsearch.oppdater" -WorkingDirectory $prosjekt

# To utlosere, fordi Task Scheduler ikke kan slaa paa en avslaatt maskin:
#   1) hver morgen kl. 06:00 hvis PC-en staar paa
#   2) 10 minutter etter palogging, saa rapporten er fersk naar du setter deg
# Kjoringen tar rundt 11 sekunder og er trygg aa gjenta, saa begge kan sla til
# samme dag uten at det gjor noe.
$naar = @(
    (New-ScheduledTaskTrigger -Daily -At 06:00),
    (New-ScheduledTaskTrigger -AtLogOn)
)
$naar[1].Delay = "PT10M"

# -StartWhenAvailable tar igjen kjoringer som ble hoppet over mens PC-en var av.
# Vil du at maskinen skal vekkes fra dvale kl. 06:00, legg til -WakeToRun her
# (krever ogsaa at "Tillat vekketidtakere" er paa i strominnstillingene).
$innstillinger = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -DontStopIfGoingOnBatteries `
    -AllowStartIfOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2)

if (Get-ScheduledTask -TaskName $navn -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $navn -Confirm:$false
    Write-Host "Erstattet eksisterende oppgave."
}

Register-ScheduledTask -TaskName $navn -Action $handling -Trigger $naar `
    -Settings $innstillinger -Description `
    "Henter nye stillinger fra NAV, scorer mot profil og skriver rapport." | Out-Null

Write-Host ""
Write-Host "Ferdig. '$navn' kjorer 06:00 hver dag." -ForegroundColor Green
Write-Host ""
Write-Host "Kjor med en gang:   Start-ScheduledTask -TaskName '$navn'"
Write-Host "Se status:          Get-ScheduledTaskInfo -TaskName '$navn'"
Write-Host "Skru av:            Unregister-ScheduledTask -TaskName '$navn'"
