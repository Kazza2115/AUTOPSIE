@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Forge de Autopsie.exe (operation unique, ~2-3 minutes)...
where py >nul 2>nul && (set PY=py) || (set PY=python)
%PY% -m pip install --quiet --upgrade pyinstaller || goto :err
%PY% -m PyInstaller --onefile --name Autopsie --distpath . --workpath forge_tmp --specpath forge_tmp launcher.py || goto :err
rmdir /s /q forge_tmp
echo.
echo   Autopsie.exe est pret. Les .bat deviennent facultatifs.
pause
exit /b 0
:err
echo Echec - verifie que Python est installe (python.org, "Add to PATH").
pause
