param([Parameter(Mandatory=$true)][string]$Arguments)
$ErrorActionPreference = 'Stop'
$taskRoot = Split-Path $PSScriptRoot -Parent
$condaRoot = 'G:\anaconda3\envs\Deep_Learn'
$start = [System.Diagnostics.ProcessStartInfo]::new()
$start.FileName = Join-Path $condaRoot 'python.exe'
$start.Arguments = $Arguments
$start.WorkingDirectory = $taskRoot
$start.UseShellExecute = $false
$start.CreateNoWindow = $true
$start.RedirectStandardOutput = $true
$start.RedirectStandardError = $true
$start.EnvironmentVariables.Clear()
foreach ($name in @('Path','SystemRoot','WINDIR','COMSPEC','TEMP','TMP','USERPROFILE','LOCALAPPDATA','APPDATA','PROGRAMFILES','PROGRAMDATA','PATHEXT','NUMBER_OF_PROCESSORS')) {
    $value = [Environment]::GetEnvironmentVariable($name)
    if ($value) { $start.EnvironmentVariables[$name] = $value }
}
$start.EnvironmentVariables['Path'] = "$condaRoot;$condaRoot\Library\bin;$condaRoot\Scripts;" + $start.EnvironmentVariables['Path']
$start.EnvironmentVariables['HF_HOME'] = Join-Path $taskRoot 'runtime\hf-cache'
$start.EnvironmentVariables['HF_HUB_OFFLINE'] = '1'
$start.EnvironmentVariables['HF_HUB_DISABLE_IMPLICIT_TOKEN'] = '1'
$start.EnvironmentVariables['PYTHONIOENCODING'] = 'utf-8'
$start.EnvironmentVariables['PYTHONUNBUFFERED'] = '1'
$process = [System.Diagnostics.Process]::Start($start)
$errors = $process.StandardError.ReadToEndAsync()
while (-not $process.StandardOutput.EndOfStream) {
    Write-Output $process.StandardOutput.ReadLine()
}
$process.WaitForExit()
if ($errors.Result) { Write-Output $errors.Result }
exit $process.ExitCode
