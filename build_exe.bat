@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Устанавливаю зависимости...
python -m pip install --upgrade pyinstaller -r requirements.txt || goto :err
echo Собираю MusicTagger.exe...
python -m PyInstaller --noconfirm --onefile --windowed --name MusicTagger music_tagger.py || goto :err
echo.
echo Готово: dist\MusicTagger.exe
pause
exit /b 0
:err
echo Ошибка сборки.
pause
exit /b 1
