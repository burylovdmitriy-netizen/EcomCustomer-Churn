<#
.SYNOPSIS
    Скачивает датасет UCI Online Retail через Kaggle CLI в data\raw.

.DESCRIPTION
    Требует файл C:\Users\<user>\.kaggle\kaggle.json (Kaggle -> Settings -> API -> Create New Token).
    Если Kaggle CLI не установлен: pip install kaggle.
    Если скачать через API не удалось — скрипт подскажет ручной путь (UCI / Kaggle UI).

.EXAMPLE
    .\scripts\download_data.ps1
    .\scripts\download_data.ps1 -Dataset carrie1/ecommerce-data
#>
[CmdletBinding()]
param(
    [string]$Dataset  = "carrie1/ecommerce-data",
    [string]$DestDir  = "data\raw"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$dest = Join-Path $root $DestDir

Write-Host "Проект:  $root" -ForegroundColor Cyan
Write-Host "Датасет: $Dataset" -ForegroundColor Cyan

# 1. Проверяем Kaggle credentials
$kaggleJson = Join-Path $env:USERPROFILE ".kaggle\kaggle.json"
if (-not (Test-Path -LiteralPath $kaggleJson)) {
    Write-Warning "Не найден $kaggleJson"
    Write-Host "Скачайте токен: https://www.kaggle.com/settings -> API -> Create New Token" -ForegroundColor Yellow
    Write-Host "и положите kaggle.json в $env:USERPROFILE\.kaggle\" -ForegroundColor Yellow
}

# 2. Проверяем Kaggle CLI
$kaggle = Get-Command kaggle -ErrorAction SilentlyContinue
if (-not $kaggle) {
    Write-Warning "Kaggle CLI не найден, пробую python -m kaggle ..."
}

# 3. Каталог назначения
if (-not (Test-Path -LiteralPath $dest)) {
    New-Item -ItemType Directory -Path $dest -Force | Out-Null
}

# 4. Скачивание
Push-Location $root
try {
    if ($kaggle) {
        Write-Host "==> kaggle datasets download -d $Dataset" -ForegroundColor Yellow
        kaggle datasets download -d $Dataset -p $dest --unzip
    }
    else {
        python -m kaggle datasets download -d $Dataset -p $dest --unzip
    }
}
catch {
    Write-Warning "Автоматическая загрузка не удалась: $_"
    Write-Host "Ручные варианты:" -ForegroundColor Yellow
    Write-Host " 1) https://www.kaggle.com/datasets/carrie1/ecommerce-data -> Download -> распакуйте data.csv в $dest"
    Write-Host " 2) https://archive.ics.uci.edu/dataset/352/online+retail -> Online Retail.xlsx -> сохраните как $dest\data.csv"
}
finally {
    Pop-Location
}

# 5. Проверка результата
$csv = Join-Path $dest "data.csv"
if (Test-Path -LiteralPath $csv) {
    $sizeMb = [math]::Round((Get-Item -LiteralPath $csv).Length / 1MB, 1)
    Write-Host "==> Найден $csv ($sizeMb МБ)" -ForegroundColor Green
    Write-Host "==> Проверка структуры:" -ForegroundColor Cyan
    python -c "import pandas as pd; df = pd.read_csv(r'$csv', encoding='ISO-8859-1'); print(df.shape); print(df.columns.tolist())"
}
else {
    Write-Warning "Файл data.csv не найден в $dest — проверьте архив вручную."
}
