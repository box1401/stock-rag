@echo off
D:
cd D:\Stock_RAG_Project

:: 檢查 Ollama 是否在運行，沒有就自動啟動
tasklist /FI "IMAGENAME eq ollama.exe" 2>NUL | find /I "ollama.exe" >NUL
if errorlevel 1 (
    echo [INFO] Ollama not running, starting...
    start "" "C:\Users\douga\AppData\Local\Programs\Ollama\ollama.exe" serve
    timeout /t 5 /nobreak >NUL
)

:: 執行報告
python auto_report.py
