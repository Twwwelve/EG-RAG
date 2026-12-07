param([int]$Port=8767)
$ErrorActionPreference='Stop'
$taskRoot=Split-Path $PSScriptRoot -Parent
$taskListener=Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($taskListener) {
    try {$taskHealth=Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 3}
    catch {throw "端口 $Port 已占用或模型仍在初始化，请等待后检查 /health。"}
    if ($taskHealth.model -ne 'qwen2.5-1.5b-instruct' -or -not $taskHealth.ready) {throw '端口不是预期本地模型服务。'}
    @{already_running=$true;port=$Port} | ConvertTo-Json
    return
}
$taskLogs=Join-Path $taskRoot 'runtime\local-qwen'
New-Item -ItemType Directory -Force -Path $taskLogs | Out-Null
$taskStamp=Get-Date -Format 'yyyyMMdd-HHmmss'
# Child owns its log files, so closing the launching terminal does not break stdout.
$taskLaunch=Join-Path $PSScriptRoot 'run_local_lora.ps1'
$taskArguments="-NoProfile -ExecutionPolicy Bypass -File `"$taskLaunch`" -Arguments `"-m eg_rag.integrations.local_qwen --port $Port`""
$taskProcess=Start-Process -FilePath 'powershell.exe' -ArgumentList $taskArguments -WorkingDirectory $taskRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $taskLogs "$taskStamp.out.log") -RedirectStandardError (Join-Path $taskLogs "$taskStamp.err.log") -PassThru
@{launcher_pid=$taskProcess.Id;port=$Port;logs=$taskLogs} | ConvertTo-Json
