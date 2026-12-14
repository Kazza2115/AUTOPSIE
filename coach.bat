@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Autopsie — Coach
where py >nul 2>nul && (py autopsie.py --coach) || (python autopsie.py --coach)
pause
