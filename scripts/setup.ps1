[CmdletBinding()]
param(
    [switch]$CpuOnly,
    [switch]$SkipModel,
    [switch]$SeedVoices,
    [string]$TorchIndexUrl = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Venv = Join-Path $Root ".venv"
$Python = Join-Path $Venv "Scripts\python.exe"

function Find-Uv {
    $command = Get-Command uv -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    foreach ($candidate in @("D:\AI\uv\uv.exe", "$env:USERPROFILE\.local\bin\uv.exe")) {
        if (Test-Path $candidate) { return $candidate }
    }
    return $null
}

$Uv = Find-Uv
if (-not $Uv) {
    Write-Error "Не найден uv. Установите uv (https://docs.astral.sh/uv/) и повторите попытку."
    exit 1
}

$env:UV_CACHE_DIR = Join-Path (Split-Path -Parent $Root) ".uv-cache"
Write-Host "Проект: $Root"
Write-Host "uv: $Uv"

if (-not (Test-Path $Python)) {
    Write-Host "Создаю виртуальное окружение Python 3.12…"
    & $Uv venv --python 3.12 $Venv
    if ($LASTEXITCODE -ne 0) { throw "Не удалось создать .venv" }
}

if ($CpuOnly) {
    $index = "https://download.pytorch.org/whl/cpu"
    $indexStrategy = "unsafe-best-match"
    $extras = @()
} else {
    $index = if ($TorchIndexUrl) { $TorchIndexUrl } else { "https://download.pytorch.org/whl/cu130" }
    $indexStrategy = "unsafe-best-match"
    $extras = @()
}

Write-Host "Устанавливаю PyTorch ($index)…"
if ($CpuOnly) {
    & $Uv pip install --python $Python --index-url $index "torch>=2.5" "torchaudio>=2.5"
} else {
    & $Uv pip install --python $Python --index-url $index --extra-index-url "https://pypi.org/simple" --index-strategy $indexStrategy "torch==2.9.1+cu130" "torchaudio==2.9.1+cu130"
}
if ($LASTEXITCODE -ne 0) { throw "Не удалось установить PyTorch" }

Write-Host "Устанавливаю приложение и зависимости…"
& $Uv pip install --python $Python -e $Root
if ($LASTEXITCODE -ne 0) { throw "Не удалось установить приложение" }

Write-Host "Устанавливаю зависимости движка VoxCPM2…"
& $Uv pip install --python $Python "transformers==4.57.3" "huggingface_hub>=0.34,<1.0" einops safetensors librosa
if ($LASTEXITCODE -ne 0) { throw "Не удалось установить зависимости VoxCPM2" }
& $Uv pip install --python $Python --no-deps "voxcpm==2.0.3"
if ($LASTEXITCODE -ne 0) { throw "Не удалось установить voxcpm" }

Write-Host "Устанавливаю компоненты нативного окна и трея…"
& $Uv pip install --python $Python "pywebview>=6" "pystray>=0.19" "Pillow>=10"
if ($LASTEXITCODE -ne 0) { throw "Не удалось установить компоненты нативного окна" }

# .NET Framework может считать файлы из рабочей папки «сетевыми» и блокировать
# загрузку Python.Runtime/WebView2. Этот стандартный переключатель разрешает
# загрузку локальных сборок; он нужен только для нативного окна pywebview.
try {
    $BasePython = (& $Python -c "import sys; print(sys._base_executable)").Trim()
    $BaseDir = Split-Path -Parent $BasePython
    $DotnetConfig = @'
<?xml version="1.0" encoding="utf-8"?>
<configuration>
  <startup useLegacyV2RuntimeActivationPolicy="true">
    <supportedRuntime version="v4.0" sku=".NETFramework,Version=v4.8"/>
  </startup>
  <runtime>
    <loadFromRemoteSources enabled="true"/>
  </runtime>
</configuration>
'@
    foreach ($Name in @("python.exe.config", "pythonw.exe.config")) {
        $ConfigPath = Join-Path $BaseDir $Name
        if (-not (Test-Path $ConfigPath)) {
            Set-Content -LiteralPath $ConfigPath -Value $DotnetConfig -Encoding UTF8
            Write-Host "Создана настройка .NET: $ConfigPath"
        }
    }
} catch {
    Write-Warning "Не удалось настроить .NET для нативного окна: $($_.Exception.Message)"
}

$ModelDir = Join-Path $Root "models\VoxCPM2"
$ModelFile = Join-Path $ModelDir "model.safetensors"
if (-not $SkipModel -and -not (Test-Path $ModelFile)) {
    Write-Host "Скачиваю веса openbmb/VoxCPM2 (около 5 ГБ)…"
    & $Python (Join-Path $PSScriptRoot "download_model.py")
    if ($LASTEXITCODE -ne 0) { throw "Не удалось скачать модель" }
}

Write-Host "Проверяю окружение…"
& $Python (Join-Path $PSScriptRoot "run_server.py") doctor
if ($SeedVoices) {
    Write-Host "Генерирую образцы базовых голосов…"
    & $Python (Join-Path $PSScriptRoot "seed_voices.py")
    if ($LASTEXITCODE -ne 0) { throw "Не удалось создать образцы голосов" }
}

Write-Host ""
Write-Host "Готово. Запуск: scripts\launch.ps1"
Write-Host "Если MP3/M4B недоступны, установите ffmpeg или укажите путь в переменной RUNA_FFMPEG."
