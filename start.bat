@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo  BUG 回報工具
echo  本機開啟： http://localhost:8100
echo  同事連線： http://[你的內網IP]:8100
echo  停止服務： 按 Ctrl+C
echo ============================================
echo.
call conda activate GPTAction

python app.py
echo.
echo 服務已停止（若是意外結束，上面會有錯誤訊息）。
pause
