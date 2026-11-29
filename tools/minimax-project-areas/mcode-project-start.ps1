# Запускает изолированный экземпляр MiniMax Code для ОДНОГО проекта.
#
# Что даёт изоляцию (проверено D-168, G535/G538): оба параметра сразу —
#   --user-data-dir=<dataDir>\electron   (снимает single-instance lock)
#   MINIMAX_DATA_DIR / MAVIS_DATA_DIR    (свои auth, сессии, настройки)
# Одного из двух — недостаточно.
#
# Что даёт различимость в панели задач:
#   --app-user-model-id=MiniMaxCode.<slug>  (своя AUMID -> окна не группируются)
#   + переименование окна в "<Проект> — MiniMax Code" (mcode-project-title.ps1)
#
# Использование: powershell -ExecutionPolicy Bypass -File C:\Users\valstan\bin\mcode-project-start.ps1 -Project gonba

param(
    [Parameter(Mandatory = $true)][string]$Project,
    # ⚠️ Пути — параметрами (со значениями по умолчанию): иначе скрипт нельзя
    # проверить по-настоящему (приёмка — test_area_start_script.py).
    [string]$ConfigFile = 'C:\Users\valstan\bin\mcode-project-areas.json',
    [string]$AreasRoot = '',
    [string]$Exe = 'C:\Users\valstan\AppData\Local\Programs\MiniMax Code\MiniMax Code.exe',
    # Проба: область готовим (вход кладём в неё), приложение не запускаем.
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

if (-not $AreasRoot) { $AreasRoot = "$env:USERPROFILE\.minimax-areas" }

$cfg   = (Get-Content $ConfigFile -Raw -Encoding UTF8 | ConvertFrom-Json)
$proj  = $cfg.projects | Where-Object { $_.slug -eq $Project }
if (-not $proj) {
    Write-Host "Проект '$Project' не найден в $ConfigFile"
    Write-Host ("Доступные: " + (($cfg.projects.slug) -join ', '))
    exit 1
}
if (-not (Test-Path $Exe)) { Write-Host "Не найден MiniMax Code.exe"; exit 1 }
if (-not (Test-Path $proj.folder)) { Write-Host "Папка проекта не найдена: $($proj.folder)"; exit 1 }

$dataDir = Join-Path $AreasRoot ("p-" + $proj.slug)

# Каталог данных проекта: свои сессии, свои настройки.
if (-not (Test-Path $dataDir)) {
    New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
}

# Ключ записи входа выводится из пути каталога `auth` области:
#   com.minimax.mcode.oauth.prod.en\0<base64url(sha256(<область>/auth + "\0" + "mcode-public"))>
# Рантайм ищет запись **по этому ключу** ⇒ копия файла целиком (с чужим ключом)
# для него невидима: область стартует, а входа не видит (живой случай 29.11).
function Get-AreaStoreKey([string]$AreaDir) {
    $authHome = [System.IO.Path]::GetFullPath((Join-Path $AreaDir 'auth'))
    $payload  = $authHome + [char]0 + 'mcode-public'
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $hash = $sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($payload))
    } finally {
        $sha.Dispose()
    }
    $b64 = [System.Convert]::ToBase64String($hash).TrimEnd('=').Replace('+', '-').Replace('/', '_')
    return "com.minimax.mcode.oauth.prod.en" + [char]0 + $b64
}

# JSON без BOM: рантайм читает стор как JSON, а BOM в начале — не JSON.
function Write-Utf8NoBom([string]$Path, [string]$Text) {
    [System.IO.File]::WriteAllText($Path, $Text, (New-Object System.Text.UTF8Encoding($false)))
}

# Авторизация: копируем вход из уже авторизованной области — иначе каждый
# новый проект требовал бы отдельного входа (device-flow, по одному за раз).
#
# ⚠️ Живой случай 29.11: в списке областей ключ `authTemplate` **потерялся**
# (список областей — локальная вещь машины), и `Join-Path` с пустым путём
# **ронял весь скрипт** ⇒ область не поднималась вообще (в журнале программы:
# «десктоп minigen — старт (процесс не виден)»). Поэтому:
#   * шаблон ищем тремя путями: список областей → любая местная область с
#     готовым входом → ничего;
#   * отсутствие шаблона — **предупреждение**, а не повод сорвать запуск;
#   * запись кладём **под ключ своей области** (Get-AreaStoreKey), а не копией
#     файла целиком.
$authSrc = ''
$template = [string]$cfg.authTemplate
if ($template) {
    $candidate = Join-Path $template 'auth\prod\en\mcode-public'
    if (Test-Path (Join-Path $candidate 'auth.json')) {
        $authSrc = $candidate
    }
}
if (-not $authSrc) {
    if ($template) {
        Write-Host "  шаблон авторизации из списка областей не годен ($template) — ищем другой"
    }
    $found = Get-ChildItem -Path $AreasRoot -Directory -ErrorAction SilentlyContinue |
             Where-Object { Test-Path (Join-Path $_.FullName 'auth\prod\en\mcode-public\auth.json') } |
             Select-Object -First 1
    if ($found) {
        $authSrc = Join-Path $found.FullName 'auth\prod\en\mcode-public'
        Write-Host "  шаблон авторизации: $($found.FullName)"
    }
}

$authDst  = Join-Path $dataDir 'auth\prod\en\mcode-public'
$authJson = Join-Path $authDst 'auth.json'
if (-not (Test-Path $authJson)) {
    if ($authSrc) {
        New-Item -ItemType Directory -Force -Path $authDst | Out-Null
        $src = Get-Content (Join-Path $authSrc 'auth.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        $rec = $null
        foreach ($prop in $src.records.PSObject.Properties) {
            if ($prop.Value -and $prop.Value.accessToken) { $rec = $prop.Value; break }
        }
        if ($rec) {
            $records = [ordered]@{}
            $records[(Get-AreaStoreKey $dataDir)] = $rec
            $store = [ordered]@{ schemaVersion = 1; records = $records }
            Write-Utf8NoBom $authJson ($store | ConvertTo-Json -Depth 8)
            # Состояние входа — «вошёл»: без него перезапущенный десктоп
            # продолжит считать себя вышедшим из аккаунта, даже с новым стором.
            $state = [ordered]@{
                schemaVersion = 2; status = 'authenticated'; storeKind = 'file'
                clientId = 'mcode-public'; scopes = @('agent.default')
                audience = 'agent-backend'; buildEnv = 'prod'; region = 'en'
                generation = [int64]$rec.generation; expiresAtMs = [int64]$rec.expiresAtMs
            }
            Write-Utf8NoBom (Join-Path $authDst 'auth-state.json') ($state | ConvertTo-Json -Depth 8)
            Write-Host "  вход области поставлен под её ключ (поколение $($rec.generation))"
        } else {
            Write-Host "  ВНИМАНИЕ: в шаблоне нет записи входа — нужен вход в этой области"
        }
    } else {
        Write-Host "  ВНИМАНИЕ: шаблон авторизации не найден — нужен вход в этой области"
    }
}

if ($DryRun) {
    Write-Host "ПРОБА: приложение не запускается"
    Write-Host "  проект         : $($proj.title)"
    Write-Host "  папка проекта  : $($proj.folder)"
    Write-Host "  каталог данных : $dataDir"
    exit 0
}

$env:MINIMAX_DATA_DIR = $dataDir
$env:MAVIS_DATA_DIR   = $dataDir

$userData = Join-Path $dataDir 'electron'
$aumid    = "MiniMaxCode.$($proj.slug)"
$winTitle = "$($proj.title) — MiniMax Code"

$argList = @(
    "--user-data-dir=`"$userData`"",
    "--app-user-model-id=$aumid",
    "`"$($proj.folder)`""
)

$p = Start-Process -FilePath $Exe -ArgumentList $argList -PassThru -WindowStyle Normal

# Переименование окна: приложение ставит заголовок "MiniMax Code" само,
# поэтому метку в панели задач ставим мы (Win32 SetWindowText).
$tagger = 'C:\Users\valstan\bin\mcode-project-title.ps1'
if (Test-Path $tagger) {
    # Заголовок содержит пробелы — Start-Process склеивает аргументы без кавычек,
    # поэтому кавычки проставляем явно (иначе фоновый теггер падает на разборе args).
    $taggerArgs = @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden',
        '-File', ('"{0}"' -f $tagger),
        '-TargetPid', $p.Id,
        '-Title', ('"{0}"' -f $winTitle)
    )
    Start-Process -FilePath 'powershell.exe' -ArgumentList $taggerArgs -WindowStyle Hidden | Out-Null
}

Write-Host "Запущен проект: $($proj.title)"
Write-Host "  папка проекта : $($proj.folder)"
Write-Host "  каталог данных: $dataDir"
Write-Host "  имя в панели  : $winTitle"
Write-Host "  pid           : $($p.Id)"
