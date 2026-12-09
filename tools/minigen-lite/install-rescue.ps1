# -*- coding: utf-8 -*-
"""Установка спасательного восстановителя лайт-версии (Планировщик Windows).

Что ставит:

  * задачу планировщика **«MiniGen-Lite-Rescue»** — повтор **каждые 5 минут**
    (плюс запуск при входе в систему с задержкой), команда:
    `pythonw.exe minigen_lite_rescue.py --once` ⇒ **без окна консоли**;
  * сам восстановитель — в ту же папку `%LOCALAPPDATA%\Programs\minigen-lite`,
  где живёт лайт-версия.

Почему **задача планировщика**, а не отдельный процесс рядом с лайтом:

  * задача **переживает падение**: восстановитель нужен именно тогда, когда
    лайт-версия зависла или умерла — а процесс, запущенный из того же
    контура, мог бы умереть вместе с ним;
  * задача **видна и отключается** одной командой (то же, что
    «Bunny - Purge archived sessions» — уже работающий на этой машине
    способ);
  * **без окна консоли** (`pythonw.exe`) — консольное окно не мигает;
  * права администратора **не нужны** (запуск от пользователя,
    `RunLevel=Limited`).

⚠️ **Запуск раз в 5 минут — это ровно частота пульса.** Восстановитель за
один проход и шлёт пульс, и проверяет, дошёл ли он до лайт-версии. Поэтому
частота задачи и частота пульса совпадают по смыслу, а не случайно.

Использование:

    powershell -ExecutionPolicy Bypass -File install-rescue.ps1
    powershell -ExecutionPolicy Bypass -File install-rescue.ps1 -Disable
    powershell -ExecutionPolicy Bypass -File install-rescue.ps1 -Enable
"""

param(
    # Период повтора задачи (минуты) — 5 минут (частота пульса).
    [int]$EveryMinutes = 5,
    # Задержка после входа в систему (секунды) — чтобы не мешать загрузке.
    [int]$DelaySeconds = 90,
    # Отключить задачу.
    [switch]$Disable,
    # Включить обратно.
    [switch]$Enable
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}

$TaskName = 'MiniGen-Lite-Rescue'
$AppDir = $env:LOCALAPPDATA + '\Programs\minigen-lite'
$Script = Join-Path $AppDir 'minigen_lite_rescue.py'

# ── 0. Найти pythonw.exe (без окна консоли) ──────────────────────────────
$pythonw = $null
foreach ($cand in @('pythonw.exe', 'python.exe')) {
    $cmd = Get-Command $cand -ErrorAction SilentlyContinue
    if ($cmd -and -not $pythonw) { $pythonw = $cmd.Source }
}
if ($pythonw) {
    $guess = Join-Path (Split-Path -Parent $pythonw) 'pythonw.exe'
    if (Test-Path $guess) { $pythonw = $guess }
}
if (-not $pythonw) {
    throw 'Python не найден в PATH — восстановитель не ставим.'
}

# ── 1. Отключить/включить ────────────────────────────────────────────────
if ($Disable) {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($task) {
        Disable-ScheduledTask -TaskName $TaskName | Out-Null
        Write-Host "Задача '$TaskName' отключена (спасательный восстановитель выключен)." -ForegroundColor Yellow
    } else {
        Write-Host "Задача '$TaskName' не найдена — отключать нечего."
    }
    exit 0
}
if ($Enable) {
    Enable-ScheduledTask -TaskName $TaskName -ErrorAction Stop | Out-Null
    Write-Host "Задача '$TaskName' включена." -ForegroundColor Green
    exit 0
}

# ── 2. Проверить, что скрипт на месте ────────────────────────────────────
if (-not (Test-Path $Script)) {
    throw "Не найден $Script. Сначала установите лайт-версию (install.ps1)."
}

# ── 3. Зарегистрировать задачу ───────────────────────────────────────────
# ⚠️ Триггеры: (а) при входе в систему с задержкой; (б) повтор каждые N минут
# (одна задача, много прогонов — как у «Bunny - Purge archived sessions»).
$triggerClass = Get-CimClass -ClassName MSFT_TaskLogonTrigger -Namespace 'Root/Microsoft/Windows/TaskScheduler'
$logon = New-CimInstance -CimClass $triggerClass -ClientOnly
$logon.Delay = 'PT{0}S' -f $DelaySeconds
$logon.UserId = $env:USERNAME
$logon.Enabled = $true

$repeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes $EveryMinutes) `
    -RepetitionDuration ([TimeSpan]::FromDays(3650))

$action = New-ScheduledTaskAction -Execute $pythonw `
    -Argument ('"{0}" --once' -f $Script) -WorkingDirectory $AppDir
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
# ⚠️ MultipleInstances=IgnoreNew: если проход затянулся (например, висит
# проверка связи) — следующий не плодит ещё один процесс.
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::FromMinutes(10))

$task = New-ScheduledTask -Action $action -Trigger @($logon, $repeat) -Principal $principal -Settings $settings `
    -Description 'МиниГен лайт: спасательный восстановитель (пульс связи каждые 5 минут; при потере связи или заминке по 50110 — поднимает лайт-версию и будит главного агента).'

Register-ScheduledTask -TaskName $TaskName -InputObject $task -Force | Out-Null

Write-Host ''
Write-Host "Задача '$TaskName' зарегистрирована:" -ForegroundColor Green
Write-Host "  запуск      : при входе в систему + $DelaySeconds с; повтор каждые $EveryMinutes мин"
Write-Host "  команда     : $pythonw `"$Script --once`""
Write-Host "  отключить   : Disable-ScheduledTask -TaskName '$TaskName'"
Write-Host "  включить    : Enable-ScheduledTask  -TaskName '$TaskName'"
Write-Host ''
Write-Host '  Проверка: powershell -ExecutionPolicy Bypass -File install-rescue.ps1 -Status' -ForegroundColor Cyan
Write-Host ''
