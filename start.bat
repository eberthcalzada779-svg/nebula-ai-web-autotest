@echo off
chcp 65001 >nul
title 智测星云 — AI辅助Web自动化测试平台一键启动
echo ============================================================
echo   智测星云 — 基于AI辅助生成的Web端自动化测试平台 (V3.4)
echo ============================================================
echo   [1] 答辩单进程模式（推荐：单窗口启动 http://127.0.0.1:8000）
echo   [2] 开发热更新模式（前后端双窗口：Vite 5173 + FastAPI 8000）
echo ============================================================
set /p choice=请输入模式编号 [1/2，默认 1]: 
if "%choice%"=="2" (
    powershell -ExecutionPolicy Bypass -File "%~dp0start.ps1" -Mode dev
) else (
    powershell -ExecutionPolicy Bypass -File "%~dp0start.ps1" -Mode demo
)
pause
