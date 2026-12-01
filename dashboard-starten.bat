@echo off
setlocal

:: ===== Pizzeria Pinocchio - Dashboard starten (Silent Printing) =====
::
:: Was das hier macht:
::   1. Startet das Backend (uvicorn, main.py) auf Port 8000 - falls es nicht
::      schon laeuft.
::   2. Startet einen einfachen lokalen Webserver fuer das Frontend auf Port
::      8080 - falls er nicht schon laeuft (ersetzt das manuelle Starten von
::      z.B. VS Code Live Server).
::   3. Oeffnet dashboard.html in einem EIGENEN Microsoft-Edge-Profil mit
::      --kiosk-printing. Dadurch druckt window.print() direkt auf dem
::      Windows-Standarddrucker, OHNE Druckdialog.
::
:: Es wird sonst NICHTS am System veraendert: keine Installation, keine
:: Windows-Einstellung, kein neuer Dienst. Nur dieses eine .bat hier im
:: Projektordner plus ein neuer, leerer Browser-Profilordner unter
:: %LocalAppData%\PinocchioDashboardProfil (ausschliesslich fuer dieses
:: Dashboard-Fenster - euer normales Edge/Chrome bleibt unberuehrt).
::
:: WICHTIG, EINMALIG VORHER PRUEFEN:
::   Windows-Einstellungen -> Drucker & Scanner -> der richtige Kuechen-/
::   Kassendrucker muss dort als STANDARDDRUCKER eingestellt sein.
::   --kiosk-printing druckt immer auf genau diesen Standarddrucker, ohne
::   Rueckfrage. Das aendert dieses Skript nicht selbst - das einmal von
::   Hand in Windows einstellen.
::
:: Falls der Druckdialog trotzdem noch erscheint: ALLE Edge-Fenster schliessen
:: (notfalls im Task-Manager den Prozess "msedge.exe" beenden) und dieses
:: .bat erneut starten - --kiosk-printing wirkt nur, wenn fuer dieses Profil
:: noch kein Edge-Prozess laeuft.

cd /d "%~dp0"

where python >nul 2>&1
if errorlevel 1 (
    set PYTHON_CMD=py
) else (
    set PYTHON_CMD=python
)

echo Pruefe Backend (Port 8000) ...
netstat -ano | findstr ":8000" | findstr "LISTENING" >nul
if errorlevel 1 (
    echo   Starte Backend ...
    start /min "Pinocchio Backend" cmd /k "cd /d "%~dp0backend" && %PYTHON_CMD% -m uvicorn main:app --host 127.0.0.1 --port 8000"
) else (
    echo   Backend laeuft bereits.
)

echo Pruefe Frontend-Webserver (Port 8080) ...
netstat -ano | findstr ":8080" | findstr "LISTENING" >nul
if errorlevel 1 (
    echo   Starte Frontend-Webserver ...
    start /min "Pinocchio Frontend" cmd /k "cd /d "%~dp0" && %PYTHON_CMD% -m http.server 8080 --bind 127.0.0.1"
) else (
    echo   Frontend-Webserver laeuft bereits.
)

echo Warte kurz, bis beide Server bereit sind ...
timeout /t 3 /nobreak >nul

echo Oeffne Dashboard (Silent Printing aktiv) ...

set DASHBOARD_URL=http://127.0.0.1:8080/dashboard.html
set EDGE_PROFIL=%LocalAppData%\PinocchioDashboardProfil
set KIOSK_FLAGS=--kiosk-printing --no-first-run --no-default-browser-check --disable-session-crashed-bubble --user-data-dir="%EDGE_PROFIL%"

if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" (
    start "" "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" %KIOSK_FLAGS% "%DASHBOARD_URL%"
) else if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" (
    start "" "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" %KIOSK_FLAGS% "%DASHBOARD_URL%"
) else if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" (
    echo   Edge nicht gefunden - verwende Google Chrome statt dessen ...
    start "" "%ProgramFiles%\Google\Chrome\Application\chrome.exe" %KIOSK_FLAGS% "%DASHBOARD_URL%"
) else if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" (
    echo   Edge nicht gefunden - verwende Google Chrome statt dessen ...
    start "" "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" %KIOSK_FLAGS% "%DASHBOARD_URL%"
) else if exist "%LocalAppData%\Google\Chrome\Application\chrome.exe" (
    echo   Edge nicht gefunden - verwende Google Chrome statt dessen ...
    start "" "%LocalAppData%\Google\Chrome\Application\chrome.exe" %KIOSK_FLAGS% "%DASHBOARD_URL%"
) else (
    echo.
    echo   FEHLER: Weder Microsoft Edge noch Google Chrome gefunden.
    echo   Bitte pruefen, ob eines der beiden installiert ist.
    echo.
    pause
)

endlocal
