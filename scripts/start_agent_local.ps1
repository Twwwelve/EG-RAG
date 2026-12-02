param([int]$Port=8765)
$ErrorActionPreference='Stop'
$taskRoot=Split-Path $PSScriptRoot -Parent
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
    try {$taskBootstrap=Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/bootstrap" -TimeoutSec 5}
    catch {throw "端口 $Port 已占用且不是可用的 Agent 服务。"}
    if (-not $taskBootstrap.settings) {throw '端口未返回 Agent 公开设置。'}
    @{already_running=$true;url="http://127.0.0.1:$Port"} | ConvertTo-Json
    return
}
$taskLogs=Join-Path $taskRoot 'runtime\local-qwen'
New-Item -ItemType Directory -Force -Path $taskLogs | Out-Null
$taskStamp=Get-Date -Format 'yyyyMMdd-HHmmss'
$taskPython=Join-Path $taskRoot '.venv\Scripts\python.exe'
$taskProcess=Start-Process -FilePath $taskPython -ArgumentList "-m eg_rag web --port $Port" -WorkingDirectory $taskRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $taskLogs "$taskStamp.agent.out.log") -RedirectStandardError (Join-Path $taskLogs "$taskStamp.agent.err.log") -PassThru
@{pid=$taskProcess.Id;url="http://127.0.0.1:$Port"} | ConvertTo-Json
