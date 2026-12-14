@echo off
rem =====================================================================
rem  AUTOPSIE - lancement en un double-clic
rem  Premier lancement : cree l'environnement Python et installe l'outil.
rem  Ensuite : ingere les nouvelles parties, genere le tableau de bord
rem  et l'ouvre dans le navigateur. Aucune commande a taper.
rem =====================================================================
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo Python est introuvable. Installe-le depuis https://python.org/downloads
    echo en cochant "Add Python to PATH", puis relance ce fichier.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Premiere installation : creation de l'environnement Python...
    python -m venv .venv || (pause & exit /b 1)
    ".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
    echo Installation d'AUTOPSIE et de ses dependances...
    ".venv\Scripts\python.exe" -m pip install --quiet -e ".[dev]" || (pause & exit /b 1)
)

".venv\Scripts\python.exe" -m autopsie.app
endlocal
