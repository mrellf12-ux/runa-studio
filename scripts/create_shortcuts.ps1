[CmdletBinding()]
param(
    [switch]$NoDesktop,
    [switch]$NoStartMenu
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Launch = Join-Path $PSScriptRoot "launch.ps1"
$DesktopScript = Join-Path $PSScriptRoot "run_desktop.py"
$PowerShell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
$Pythonw = Join-Path $Root ".venv\Scripts\pythonw.exe"
$BrowserArguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Launch`""
$NativeArguments = "`"$DesktopScript`""
$Icon = Join-Path $Root "src\runa_studio\web\favicon.ico"
if (-not (Test-Path $Icon)) {
    $Icon = Join-Path $env:SystemRoot "System32\shell32.dll"
}

function New-RunaShortcut([string]$Path, [string]$Target, [string]$Arguments) {
    $folder = Split-Path -Parent $Path
    New-Item -ItemType Directory -Force -Path $folder | Out-Null
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($Path)
    $shortcut.TargetPath = $Target
    $shortcut.Arguments = $Arguments
    $shortcut.WorkingDirectory = $Root
    $shortcut.Description = "Руна — локальная студия озвучки и аудиокниг"
    $shortcut.IconLocation = $Icon
    $shortcut.Save()
    Write-Host "Создан ярлык: $Path"
}

if (-not $NoDesktop) {
    if (Test-Path $Pythonw) {
        New-RunaShortcut (Join-Path ([Environment]::GetFolderPath("Desktop")) "Руна — студия озвучки.lnk") $Pythonw $NativeArguments
    } else {
        Write-Host "pythonw.exe не найден — ярлык будет открывать браузерный режим."
        New-RunaShortcut (Join-Path ([Environment]::GetFolderPath("Desktop")) "Руна — студия озвучки.lnk") $PowerShell $BrowserArguments
    }
}
if (-not $NoStartMenu) {
    $programs = [Environment]::GetFolderPath("Programs")
    if (Test-Path $Pythonw) {
        New-RunaShortcut (Join-Path $programs "Руна — студия озвучки.lnk") $Pythonw $NativeArguments
    } else {
        New-RunaShortcut (Join-Path $programs "Руна — студия озвучки.lnk") $PowerShell $BrowserArguments
    }
    New-RunaShortcut (Join-Path $programs "Руна — открыть в браузере.lnk") $PowerShell $BrowserArguments
}
