[CmdletBinding()]
param([int]$Port = 8787)

$ErrorActionPreference = "Stop"
try {
    $connection = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop |
        Select-Object -First 1
} catch {
    Write-Host "«Руна» не запущена (порт $Port свободен)."
    exit 0
}

$processId = $connection.OwningProcess
$process = Get-CimInstance Win32_Process -Filter "ProcessId = $processId"
if ($null -eq $process) {
    Write-Host "Процесс на порту $Port уже не существует."
    exit 0
}

$commandLine = [string]$process.CommandLine
if ($commandLine -notmatch "runa_studio|run_server\.py|run_desktop\.py") {
    Write-Error "Порт $Port слушает другой процесс (PID $processId). Остановка отменена."
    exit 1
}

Stop-Process -Id $processId -Force
Write-Host "Сервер «Руны» остановлен (PID $processId)."
