<#
.SYNOPSIS
    智测星云 — 基于AI辅助生成的Web端自动化测试平台 Windows 双模式一键启动脚本
.PARAMETER Mode
    demo : 答辩单进程模式（默认，访问 http://127.0.0.1:8000 同时使用测试平台、/mall演示商城与Allure报告）
    dev  : 开发热更新模式（同时启动 FastAPI 8000 与 Vite 5173）
#>
param(
    [ValidateSet("demo", "dev")]
    [string]$Mode = "demo"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host " 智测星云 · AI 辅助 Web 自动化测试平台 (启动模式: $Mode)" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

if ($Mode -eq "demo") {
    $DistIndex = Join-Path $Root "frontend\dist\index.html"
    if (-not (Test-Path $DistIndex)) {
        Write-Host "[1/2] 未检测到前端构建产物，正在执行 npm run build..." -ForegroundColor Yellow
        Push-Location (Join-Path $Root "frontend")
        npm run build
        Pop-Location
    }
    Write-Host "[2/2] 正在启动单进程答辩服务：http://127.0.0.1:8000" -ForegroundColor Green
    Write-Host "      演示商城入口：http://127.0.0.1:8000/mall/" -ForegroundColor Green
    Write-Host "      默认管理员账号：admin / 123456" -ForegroundColor Green
    Start-Job -ScriptBlock { Start-Sleep -Seconds 2; Start-Process "http://127.0.0.1:8000" } | Out-Null
    Set-Location (Join-Path $Root "backend")
    python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
}
else {
    Write-Host "[开发模式] 启动后端 FastAPI (8000) 与前端 Vite 热更新 (5173)..." -ForegroundColor Green
    $BackendDir = Join-Path $Root "backend"
    $FrontendDir = Join-Path $Root "frontend"
    Start-Process powershell -ArgumentList "-NoExit", "-Command", "Set-Location '$BackendDir'; python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload"
    Start-Process powershell -ArgumentList "-NoExit", "-Command", "Set-Location '$FrontendDir'; npm run dev"
    Start-Sleep -Seconds 3
    Start-Process "http://127.0.0.1:5173"
}
