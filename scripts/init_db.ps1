<#
.SYNOPSIS
    Применяет DDL и SQL-функции проекта к контейнеру PostgreSQL.

.DESCRIPTION
    Используется, если docker-том уже существовал (initdb не выполнялся)
    или если нужно пересоздать функции после правок sql/layers.sql.
    Скрипт идемпотентный: CREATE ... IF NOT EXISTS / CREATE OR REPLACE.

.EXAMPLE
    .\scripts\init_db.ps1
    .\scripts\init_db.ps1 -Container churn-postgres -User churn -Database churn
#>
[CmdletBinding()]
param(
    [string]$Container = "churn-postgres",
    [string]$User      = "churn",
    [string]$Database  = "churn"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

$files = @(
    "sql\schema.sql",
    "sql\layers.sql"
)

Write-Host "Проект: $root" -ForegroundColor Cyan

# 1. Проверяем, что контейнер запущен
$running = docker ps --filter "name=$Container" --format "{{.Names}}"
if ($running -notcontains $Container) {
    throw "Контейнер '$Container' не запущен. Выполните: docker compose up -d"
}

# 2. Копируем файлы внутрь контейнера (docker cp не меняет байты -> UTF-8 сохраняется)
foreach ($relative in $files) {
    $local = Join-Path $root $relative
    if (-not (Test-Path -LiteralPath $local)) {
        throw "Не найден файл: $local"
    }

    $name = Split-Path -Leaf $relative
    Write-Host "==> Копирую $name в контейнер ..." -ForegroundColor Yellow
    docker cp $local "${Container}:/tmp/$name"

    Write-Host "==> Применяю $name ..." -ForegroundColor Yellow
    docker exec $Container psql -v ON_ERROR_STOP=1 -U $User -d $Database -f "/tmp/$name"
    if ($LASTEXITCODE -ne 0) {
        throw "Ошибка применения $name (exit code $LASTEXITCODE)"
    }
}

Write-Host "==> Проверка схем:" -ForegroundColor Cyan
docker exec $Container psql -U $User -d $Database -c "\dn"

Write-Host "==> Проверка функций:" -ForegroundColor Cyan
docker exec $Container psql -U $User -d $Database -c "\df features.fn_*"

Write-Host "Готово." -ForegroundColor Green
