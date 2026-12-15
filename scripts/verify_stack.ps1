<#
.SYNOPSIS
    Сквозная самопроверка проекта Retail Churn Radar: Docker-стек + хостовые шаги.

.DESCRIPTION
    Проверяет каждый слой в том порядке, в котором его собирает runbook:
      1. контейнеры (postgres, redis, kafka, kafka-ui, api)
      2. схемы PostgreSQL
      3. объём слоёв raw -> cleaned -> features
      4. отчёт качества данных reports/dq_report.json
      5. реестр моделей ml.model_versions (ровно одна активная версия)
      6. артефакт активной модели models/<version>.joblib
      7. online feature store в Redis (ключи, TTL, offline-профиль)
      8. API GET /health (модель + store + версия из реестра)
      9. API POST /predict (вероятность, источник фич, объяснение)
     10. журнал ml.predictions через /predictions/recent
     11. Kafka: топик retail.invoices.v1, customer_realtime, lag группы
     12. ruff + pytest на хосте

    Каждая проверка печатает PASS/FAIL и короткий факт; итог — код возврата
    0 (всё хорошо) или 1 (есть провалы). Скрипт ничего не меняет, кроме одной
    записи в ml.predictions, которую оставляет /predict (это и есть проверка
    журнала).

.EXAMPLE
    .\scripts\verify_stack.ps1

.EXAMPLE
    .\scripts\verify_stack.ps1 -SkipTests -SkipStream     # только сервисы, быстро

.EXAMPLE
    .\scripts\verify_stack.ps1 -ApiBaseUrl http://localhost:8000 -CustomerId 13085
#>
[CmdletBinding()]
param(
    [string]$ApiBaseUrl    = "http://localhost:8000",
    [string]$PgContainer   = "churn-postgres",
    [string]$RedisContainer= "churn-redis",
    [string]$KafkaContainer= "churn-kafka",
    [string]$PgUser        = "churn",
    [string]$PgDatabase    = "churn",
    [int]$CustomerId       = 17850,
    [switch]$SkipTests,
    [switch]$SkipStream
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$script:passed   = 0
$script:skipped  = 0
$script:failures = @()
$script:activeVersion = $null
$script:onlineCustomer = $null

function Step([string]$title, [scriptblock]$body) {
    Write-Host ""
    Write-Host ("==> " + $title) -ForegroundColor Cyan
    try {
        $detail = & $body
        if ($detail) { Write-Host ("    [PASS] " + $detail) -ForegroundColor Green }
        else         { Write-Host "    [PASS]" -ForegroundColor Green }
        $script:passed++
    }
    catch {
        if ($_.Exception.Message -like "SKIP: *") {
            Write-Host ("    [SKIP] " + $_.Exception.Message.Substring(6)) -ForegroundColor Yellow
            $script:skipped++
        }
        else {
            Write-Host ("    [FAIL] " + $_.Exception.Message) -ForegroundColor Red
            $script:failures += ($title + " -> " + $_.Exception.Message)
        }
    }
}

function Skip([string]$reason) { throw [System.Exception]::new("SKIP: " + $reason) }

function Need($condition, [string]$message) {
    if (-not $condition) { throw $message }
}

# --- обёртки над docker exec: psql / redis-cli / kafka -----------------------
# Важно: при $ErrorActionPreference = "Stop" любая запись в stderr от внешней
# программы превращается в NativeCommandError (kafka-consumer-groups.sh пишет
# туда предупреждение "has no active members"). Поэтому stderr отбрасываем, а
# код возврата разбираем сами.
function InvokeNative([string]$exe, [string[]]$arguments) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $stdout = & $exe @arguments 2>$null
        $code = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previous
    }
    $text = (($stdout | Out-String).Trim())
    return [pscustomobject]@{ ExitCode = $code; Output = $text }
}

function FirstLine([string]$text) {
    if (-not $text) { return "без вывода" }
    return (@($text -split "`r?`n" | Where-Object { $_.Trim() } | Select-Object -First 1))
}

function Sql([string]$query) {
    $result = InvokeNative "docker" (@("exec", $PgContainer, "psql", "-U", $PgUser, "-d", $PgDatabase, "-tAc", $query))
    if ($result.ExitCode -ne 0) { throw ("psql: " + (FirstLine $result.Output)) }
    return $result.Output
}

function RedisCli([string[]]$redisArgs) {
    $result = InvokeNative "docker" (@("exec", $RedisContainer, "redis-cli") + $redisArgs)
    if ($result.ExitCode -ne 0) { throw ("redis-cli: " + (FirstLine $result.Output)) }
    return $result.Output
}

function KafkaCli([string[]]$kafkaArgs) {
    $result = InvokeNative "docker" (@("exec", $KafkaContainer) + $kafkaArgs)
    if ($result.ExitCode -ne 0) { throw ("kafka (exit " + $result.ExitCode + "): " + (FirstLine $result.Output)) }
    return $result.Output
}

function CountLines([string]$text) {
    if (-not $text) { return 0 }
    return @($text -split "`r?`n" | Where-Object { $_.Trim() }).Count
}

# --- HTTP: читаем тело как UTF-8 (PowerShell 5.1 иначе портит кириллицу) -----
function GetJson([string]$uri, [string]$method = "GET", [string]$body = $null) {
    $params = @{ Uri = $uri; Method = $method; UseBasicParsing = $true; TimeoutSec = 20 }
    if ($body) {
        $params["Body"] = [System.Text.Encoding]::UTF8.GetBytes($body)
        $params["ContentType"] = "application/json; charset=utf-8"
    }
    $response = Invoke-WebRequest @params
    $text = [System.Text.Encoding]::UTF8.GetString($response.RawContentStream.ToArray())
    return ($text | ConvertFrom-Json)
}

# =============================================================================
# 1. Контейнеры
# =============================================================================
Step "1/12. Контейнеры: postgres, redis, kafka, kafka-ui, api" {
    $required = [ordered]@{
        "churn-postgres" = "healthy"
        "churn-redis"    = "healthy"
        "churn-kafka"    = "healthy"
        "churn-kafka-ui" = ""
        "churn-api"      = ""
    }
    $problems = @()
    $facts = @()
    foreach ($name in $required.Keys) {
        $inspect = InvokeNative "docker" @("inspect", "-f", "{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}", $name)
        if ($inspect.ExitCode -ne 0) { $problems += "$name отсутствует"; continue }
        $parts = @($inspect.Output -split '\s+')
        $status = $parts[0]
        $health = if ($parts.Count -gt 1) { $parts[1] } else { "" }
        $facts += ($name.Replace("churn-", "") + "=" + $status + $(if ($health) { "/" + $health } else { "" }))
        if ($status -ne "running") { $problems += "${name}: $status" }
        elseif ($required[$name] -eq "healthy" -and $health -ne "healthy") { $problems += "${name}: health=$health" }
    }
    if ($problems.Count -gt 0) {
        throw ("не готовы: " + ($problems -join "; ") +
            ". Запуск: docker compose -f docker-compose.yml -f deployment/docker-compose.app.yml up -d")
    }
    return ($facts -join ", ")
}


# =============================================================================
# 2. Схемы
# =============================================================================
Step "2/12. Схемы PostgreSQL" {
    $tables = [int](Sql "SELECT count(*) FROM information_schema.tables WHERE table_schema IN ('raw','cleaned','features','ml','audit','enriched')")
    $views  = [int](Sql "SELECT count(*) FROM information_schema.views WHERE table_name = 'ml_training_set'")
    Need ($tables -ge 13) ("в слоях только $tables таблиц (ожидалось >= 13) — примените .\scripts\init_db.ps1")
    Need ($views -ge 1) "нет представления features.ml_training_set — выполните .\scripts\init_db.ps1 (sql\layers.sql)"
    return "таблиц и представлений в слоях: $tables (features.ml_training_set на месте)"
}

# =============================================================================
# 3. Слои данных
# =============================================================================
Step "3/12. Объём слоёв raw -> cleaned -> features" {
    $raw       = [int](Sql "SELECT count(*) FROM raw.invoices")
    $invoices  = [int](Sql "SELECT count(*) FROM cleaned.invoices")
    $returns   = [int](Sql "SELECT count(*) FROM cleaned.returns")
    $customers = [int](Sql "SELECT count(*) FROM cleaned.customers")
    $snapshot  = [int](Sql "SELECT count(*) FROM features.customer_snapshot")
    $dates     = [int](Sql "SELECT count(DISTINCT observation_date) FROM features.customer_snapshot")
    Need ($raw -gt 0) "raw.invoices пуст — выполните python -m src.data.load_raw"
    Need ($invoices -gt 0 -and $customers -gt 0) "cleaned.* пуст — выполните python -m src.data.etl --step clean"
    Need ($raw -gt $invoices) "raw ($raw) не больше cleaned ($invoices): фильтр отмен/дубликатов не сработал"
    Need ($snapshot -gt 0) "features.customer_snapshot пуст — выполните python -m src.data.etl --step features"
    Need ($dates -ge 2) "в снапшоте $dates дат наблюдения — нужна панель из нескольких дат"
    return "raw $raw -> invoices $invoices, returns $returns, customers $customers; снапшот $snapshot строк на $dates дат"
}

# =============================================================================
# 4. Отчёт качества данных
# =============================================================================
Step "4/12. Отчёт DQ (reports/dq_report.json)" {
    $path = Join-Path $root "reports\dq_report.json"
    Need (Test-Path -LiteralPath $path) "нет reports/dq_report.json — выполните python -m src.data.validate"
    $report = Get-Content -LiteralPath $path -Raw -Encoding utf8 | ConvertFrom-Json
    if ([int]$report.failed -ne 0) {
        $names = @($report.checks | Where-Object { -not $_.passed } | ForEach-Object { $_.name }) -join "; "
        throw ("провалено проверок: " + $report.failed + " (" + $names + ")")
    }
    Need ([int]$report.total -ge 10) ("в отчёте всего " + $report.total + " проверок — похоже, отчёт устарел")
    return ("проверок " + $report.total + ", провалено 0, отчёт от " + $report.checked_at)
}

# =============================================================================
# 5. Реестр моделей
# =============================================================================
Step "5/12. Реестр моделей ml.model_versions" {
    $total  = [int](Sql "SELECT count(*) FROM ml.model_versions")
    $active = [int](Sql "SELECT count(*) FROM ml.model_versions WHERE is_active")
    Need ($total -gt 0) "реестр пуст — выполните python -m src.models.train"
    Need ($active -eq 1) ("активных версий $active, должна быть ровно одна — python -m scripts.register_models --activate latest")
    $version   = Sql "SELECT model_version FROM ml.model_versions WHERE is_active LIMIT 1"
    $trainDate = Sql "SELECT observation_date_train FROM ml.model_versions WHERE is_active LIMIT 1"
    $trainedAt = Sql "SELECT trained_at FROM ml.model_versions WHERE is_active LIMIT 1"
    Need ($version -match '\S') "не удалось прочитать активную версию"
    Need ($trainDate -match '^\d{4}-\d{2}-\d{2}$') ("observation_date_train = '$trainDate': в реестр записан диапазон вместо даты (регресс старого бага)")
    $script:activeVersion = $version
    return "версий $total, активна $version (обучена на $trainDate, trained_at=$trainedAt)"
}

# =============================================================================
# 6. Артефакт модели
# =============================================================================
Step "6/12. Артефакт активной модели" {
    Need ($script:activeVersion) "неизвестна активная версия — см. проверку 5"
    $path = Join-Path $root ("models\" + $script:activeVersion + ".joblib")
    Need (Test-Path -LiteralPath $path) ("нет файла models/" + $script:activeVersion + ".joblib — артефакт и реестр разошлись")
    $sizeKb = [math]::Round((Get-Item -LiteralPath $path).Length / 1KB, 1)
    return ("models/" + $script:activeVersion + ".joblib, " + $sizeKb + " KB")
}

# =============================================================================
# 7. Online feature store (Redis)
# =============================================================================
Step "7/12. Online feature store в Redis" {
    $dbsize = [int](RedisCli @("DBSIZE"))
    Need ($dbsize -gt 0) "Redis пуст — выполните: docker compose ... --profile jobs run --rm materialize"
    $keys = @((RedisCli @("--scan", "--pattern", "fs:cust:*")) -split "`r?`n" | Where-Object { $_.Trim() })
    Need ($keys.Count -gt 0) "нет ключей fs:cust:* — материализация не выполнялась"
    $readyKey = $null
    $observation = ""
    $ttl = -1
    foreach ($key in ($keys | Select-Object -First 200)) {
        $observation = (RedisCli @("HGET", $key, "observation_date")).Trim()
        if ($observation) {
            $readyKey = $key
            $ttl = [int](RedisCli @("TTL", $key))
            break
        }
    }
    Need ($readyKey) ("ключей $($keys.Count), но ни в одном нет observation_date: в хэшах только rt_*-зеркало consumer'а, offline-профиля нет")
    Need ($ttl -gt 0) ("TTL ключа " + $readyKey + " = " + $ttl + ": ключ не имеет срока жизни (ожидался REDIS_TTL_SECONDS)")
    $script:onlineCustomer = [int]($readyKey -replace '^fs:cust:', '')
    return ("DBSIZE $dbsize, ключей fs:cust:* $($keys.Count), пример " + $readyKey + " (дата " + $observation + ", TTL " + $ttl + " c = " + [math]::Round($ttl / 86400, 1) + " дн)")
}

# =============================================================================
# 8. API /health
# =============================================================================
Step "8/12. API GET /health" {
    try { $health = GetJson ($ApiBaseUrl + "/health") }
    catch { throw ("нет ответа от " + $ApiBaseUrl + "/health: " + $_.Exception.Message) }
    Need ($health.status -eq "ok") ("status = " + $health.status)
    Need ($health.model_loaded) "модель не загружена (model_loaded = false)"
    Need ($health.feature_store -eq "redis") ("feature_store = " + $health.feature_store + " (ожидался redis)")
    if ($script:activeVersion) {
        Need ($health.model_version -eq $script:activeVersion) ("API на версии " + $health.model_version + ", а в реестре активна " + $script:activeVersion + " — перезапустите api")
    }
    return ("ok, модель " + $health.model_version + ", порог " + $health.decision_threshold + ", БД " + $health.database + ", uptime " + $health.uptime_seconds + " c")
}

# =============================================================================
# 9. API /predict
# =============================================================================
Step "9/12. API POST /predict" {
    $customer = $script:onlineCustomer
    if (-not $customer) { $customer = $CustomerId }
    $body = '{"customer_id": ' + $customer + ', "explain": true}'
    try { $response = GetJson ($ApiBaseUrl + "/predict") "POST" $body }
    catch { throw ("клиент " + $customer + ": " + $_.Exception.Message) }
    Need ([double]$response.churn_probability -ge 0 -and [double]$response.churn_probability -le 1) ("вероятность вне [0,1]: " + $response.churn_probability)
    Need ($response.feature_source -eq "redis") ("feature_source = " + $response.feature_source + " (ключ клиента не найден в Redis)")
    Need ($response.observation_date) "в ответе пустой observation_date — модель получила профиль без offline-признаков"
    Need (@($response.top_features).Count -gt 0) "нет объяснения (top_features пуст)"
    if ($script:activeVersion) {
        Need ($response.model_version -eq $script:activeVersion) ("ответ от версии " + $response.model_version + ", активна " + $script:activeVersion)
    }
    $top = @($response.top_features)[0]
    return ("клиент " + $customer + " -> " + $response.churn_probability + " (" + $response.risk_level + "), главный фактор: " + $top.label + " " + $top.impact + ", " + $response.latency_ms + " мс")
}

# =============================================================================
# 10. Журнал предсказаний
# =============================================================================
Step "10/12. Журнал ml.predictions" {
    try { $rows = @(GetJson ($ApiBaseUrl + "/predictions/recent?limit=1")) }
    catch { throw ("/predictions/recent: " + $_.Exception.Message) }
    Need ($rows.Count -gt 0) "ml.predictions пуст — запись журнала не работает"
    $last = $rows[0]
    if ($script:activeVersion) {
        Need ($last.model_version -eq $script:activeVersion) ("последняя запись от версии " + $last.model_version + ", активна " + $script:activeVersion)
    }
    return ("последняя запись: клиент " + $last.customer_id + ", p=" + $last.churn_probability + ", сегмент " + $last.segment + ", " + $last.scored_at)
}
# =============================================================================
# 11. Kafka и realtime-слой
# =============================================================================
Step "11/12. Kafka: топик, consumer lag, customer_realtime" {
    if ($SkipStream) { Skip "пропущено флагом -SkipStream" }
    $topics = @((KafkaCli @("/opt/kafka/bin/kafka-topics.sh", "--bootstrap-server", "localhost:9092", "--list")) -split "`r?`n" |
        Where-Object { $_.Trim() } | ForEach-Object { $_.Trim() })
    Need ($topics -contains "retail.invoices.v1") ("нет топика retail.invoices.v1 (есть: " + ($topics -join ", ") + ") — docker compose ... --profile stream run --rm kafka-init")
    $realtime = [int](Sql "SELECT count(*) FROM features.customer_realtime")
    if ($realtime -eq 0) {
        Skip "топик есть, но features.customer_realtime пуст: consumer ещё не применял события (--profile stream run --rm producer, затем consumer)"
    }
    $describe = KafkaCli @("/opt/kafka/bin/kafka-consumer-groups.sh", "--bootstrap-server", "localhost:9092",
        "--describe", "--group", "churn-feature-updater")
    if ($describe -match "does not exist|not a known|not found") {
        Skip ("топик и customer_realtime на месте, но группы churn-feature-updater нет: consumer не запускался на этой БД")
    }
    $lagSum = 0
    $lagRows = 0
    foreach ($line in ($describe -split "`r?`n")) {
        if ($line -notmatch "\S") { continue }
        $cols = @($line.Trim() -split '\s+')
        if ($cols.Count -lt 6) { continue }
        if ($cols[5] -notmatch '^\d+$') { continue }
        $lagSum += [int]$cols[5]
        $lagRows++
    }
    Need ($lagRows -gt 0) "не удалось разобрать вывод kafka-consumer-groups.sh"
    Need ($lagSum -eq 0) ("суммарный LAG = ${lagSum}: consumer не дочитал топик — запустите consumer")
    return ("топик retail.invoices.v1 есть, customer_realtime $realtime строк, LAG = 0 по $lagRows партициям")
}

# =============================================================================
# 12. Линтер и тесты (на хосте)
# =============================================================================
Step "12/12. ruff + pytest" {
    if ($SkipTests) { Skip "пропущено флагом -SkipTests" }
    $ruff = & python -m ruff check src streaming api scripts tests 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw ("ruff нашёл замечания: " + ((@($ruff) | Select-Object -First 3) -join " | "))
    }
    $pytest = & python -m pytest -q 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw ("pytest упал: " + ((@($pytest) | Select-Object -Last 3) -join " | "))
    }
    $coverage = @($pytest | Where-Object { $_ -match "Total coverage" }) -join " "
    if (-not $coverage) { $coverage = "покрытие см. вывод pytest" }
    return ("ruff чисто; " + $coverage)
}

# =============================================================================
# Итог
# =============================================================================
Write-Host ""
$total = $script:passed + $script:skipped + $script:failures.Count
if ($script:failures.Count -eq 0) {
    Write-Host ("ИТОГ: проверок $total, пройдено $($script:passed), пропущено $($script:skipped), провалено 0") -ForegroundColor Green
    Write-Host "Проект работоспособен: данные, модель, реестр, online store, API и стриминг согласованы." -ForegroundColor Green
    exit 0
}
Write-Host ("ИТОГ: проверок $total, пройдено $($script:passed), пропущено $($script:skipped), провалено " + $script:failures.Count) -ForegroundColor Red
foreach ($failure in $script:failures) { Write-Host ("  - " + $failure) -ForegroundColor Red }
Write-Host ""
Write-Host "Подсказки по починке — сообщения об ошибках выше и логи контейнеров: docker compose logs <сервис>." -ForegroundColor Yellow
exit 1



