[CmdletBinding()]
param(
    [int]$Port = 8787,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$ServerScript = Join-Path $PSScriptRoot "run_server.py"
$Logs = Join-Path $Root "logs"
$Url = "http://127.0.0.1:$Port/"
$StatusUrl = "http://127.0.0.1:$Port/api/status"

function Show-RunaError([string]$Text) {
    try {
        Add-Type -AssemblyName PresentationFramework
        [System.Windows.MessageBox]::Show($Text, "Руна — студия озвучки") | Out-Null
    } catch {
        Write-Error $Text
    }
}

function Test-RunaServer {
    try {
        $response = Invoke-WebRequest -Uri $StatusUrl -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
        return $response.StatusCode -eq 200
    } catch {
        return $false
    }
}

if (-not (Test-RunaServer)) {
    if (-not (Test-Path $Python)) {
        Show-RunaError (
            "Не найдено окружение .venv.`n`n" +
            "Запустите один раз скрипт:`n" +
            "scripts\setup.ps1`n`n" +
            "Он установит зависимости и скачает модель."
        )
        exit 1
    }
    New-Item -ItemType Directory -Force -Path $Logs | Out-Null
    try {
        Start-Process -FilePath $Python `
            -ArgumentList @("`"$ServerScript`"", "--host", "127.0.0.1", "--port", "$Port", "--log-level", "warning") `
            -WorkingDirectory $Root `
            -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $Logs "server.out.log") `
            -RedirectStandardError (Join-Path $Logs "server.err.log") | Out-Null
    } catch {
        Show-RunaError "Не удалось запустить сервер.`n$($_.Exception.Message)"
        exit 1
    }

    $deadline = (Get-Date).AddSeconds(50)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
        if (Test-RunaServer) { break }
    }
    if (-not (Test-RunaServer)) {
        Show-RunaError (
            "Сервер не ответил за 50 секунд.`n`n" +
            "Посмотрите логи:`n" +
            (Join-Path $Logs "server.err.log") + "`n" +
            (Join-Path $Logs "server.out.log")
        )
        exit 1
    }
}

if (-not $NoBrowser) {
    Start-Process $Url | Out-Null
}
