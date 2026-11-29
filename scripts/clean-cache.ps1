param([switch]$Apply)
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$targets = @()
foreach ($name in @('eg_rag', 'tests', 'checks', 'scripts')) {
    $base = Join-Path $root $name
    $targets += Get-ChildItem -LiteralPath $base -Directory -Recurse -Force | Where-Object { $_.Name -eq '__pycache__' }
    $targets += Get-ChildItem -LiteralPath $base -File -Recurse -Filter '*.pyc'
}
foreach ($name in @('.pytest_cache', '.mypy_cache', '.ruff_cache')) {
    $candidate = Join-Path $root $name
    if (Test-Path -LiteralPath $candidate) { $targets += Get-Item -LiteralPath $candidate -Force }
}
# Files first; directories are removed after their contents.
$targets = @($targets | Sort-Object FullName -Descending -Unique)
foreach ($target in $targets) {
    $resolved = [IO.Path]::GetFullPath($target.FullName)
    if (-not $resolved.StartsWith($root + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) { throw 'Target outside workspace' }
    if ($target.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Refusing linked cache target' }
    if ($Apply) { Remove-Item -LiteralPath $resolved -Recurse -Force }
    Write-Output $resolved
}
Write-Output "Cache targets: $($targets.Count); applied: $Apply"
