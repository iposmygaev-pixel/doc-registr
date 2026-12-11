@echo off
rem Локальная сборка DocRegistry.exe на Windows (нужен Python 3.10+)
chcp 65001 >nul
python -m pip install -r requirements-dev.txt || goto :error
python -m PyInstaller --noconfirm --onefile --windowed --name DocRegistry --paths src run.py || goto :error
echo.
echo Готово: dist\DocRegistry.exe
pause
exit /b 0
:error
echo Ошибка сборки.
pause
exit /b 1
