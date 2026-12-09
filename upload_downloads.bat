@echo off
cd /d "%~dp0"
echo Download files aur review files GitHub par bhej raha hoon...
if not exist downloads_uploads mkdir downloads_uploads
git add -A downloads_uploads review_uploads
if exist downloads.xlsx git add downloads.xlsx
git commit -m "Downloads update (laptop)"
git pull --rebase --autostash
git push
echo.
echo Ho gaya. 2-3 minute baad dashboard par Ctrl + F5 dabayein.
pause
