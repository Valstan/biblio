# install-autostart.ps1 — автозапуск лайт-версии МиниГена вместе с Windows.
#
# Что ставит:
#   * задачу планировщика «MiniGen-Lite-Autostart» — триггер «при входе в
#     систему» с задержкой (по умолчанию 45 с, чтобы не мешать загрузке
#     системы и старту десктопа);
#   * запуск **без окна консоли**: `pythonw.exe` + `minigen_lite_autostart.py`.
#
# Почему задача планировщика, а не ярлык в папке автозагрузки:
#   * нужна **задержка** — ярлык в автозагрузке стартует ровно в момент входа
#     и мешает загрузке системы (а ещё не даёт выбрать «только при входе»);
#   * задача запускается от пользователя (RunLevel=Limited, без прав
#     администратора) и её видно/отключается в «Планировщике задач»;
#   * отключить её можно одной командой (см. -Disable ниже).
#
# Права администратора НЕ нужны: задача регистрируется от текущего
# пользователя с интерактивным запуском (LogonType=Interactive).
#
# Использование:
#   powershell -ExecutionPolicy Bypass -File install-autostart.ps1
#   powershell -ExecutionPolicy Bypass -File install-autostart.ps1 -DelaySeconds 45
#   powershell -ExecutionPolicy Bypass -File install-autostart.ps1 -Disable
#   powershell -ExecutionPolicy Bypass -File install-autostart.ps1 -Enable

param(
    # Задержка после входа в систему (секунды) — чтобы не мешать загрузке.
    [int]$DelaySeconds = 45,
    # Отключить задачу (быстро убрать автозапуск, если мешает).
    [switch]$Disable,
    # Включить обратно.
    [switch]$Enable
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}

$TaskName = 'MiniGen-Lite-Autostart'
$AppDir = $env:LOCALAPPDATA + '\Programs\minigen-lite'
$Script = Join-Path $AppDir 'minigen_lite_autostart.py'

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
    throw 'Python не найден в PATH — автозапуск не ставим.'
}

# ── 1. Отключить/включить ────────────────────────────────────────────────
if ($Disable) {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($task) {
        Disable-ScheduledTask -TaskName $TaskName | Out-Null
        Write-Host "Задача '$TaskName' отключена (автозапуск лайта выключен)." -ForegroundColor Yellow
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

# ── 2. Проверить, что скрипт автозапуска на месте ────────────────────────
if (-not (Test-Path $Script)) {
    throw "Не найден $Script. Сначала установите лайт-версию (install.ps1)."
}

# ── 3. Зарегистрировать задачу ───────────────────────────────────────────
# ⚠️ Триггер «при входе» с задержкой: класс MSFT_TaskLogonTrigger умеет Delay
# (в New-ScheduledTaskTrigger параметра -Delay нет в PowerShell 5.1, поэтому
# создаём триггер через CIM — так умеет и Task Scheduler, и планировщик задач).
$triggerClass = Get-CimClass -ClassName MSFT_TaskLogonTrigger -Namespace 'Root/Microsoft/Windows/TaskScheduler'
$trigger = New-CimInstance -CimClass $triggerClass -ClientOnly
$trigger.Delay = 'PT{0}S' -f $DelaySeconds
$trigger.UserId = $env:USERNAME
$trigger.Enabled = $true

$action = New-ScheduledTaskAction -Execute $pythonw -Argument ('"{0}"' -f $Script) -WorkingDirectory $AppDir
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
# ⚠️ Без ограничения по времени выполнения: служба лайта живёт долго, а
# ограничение по умолчанию (72 ч) её бы рано убило.
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)

$task = New-ScheduledTask -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
    -Description 'МиниГен лайт: автозапуск вместе с Windows (поднимает службу и окно, следит за аккаунтом и десктопом).'

Register-ScheduledTask -TaskName $TaskName -InputObject $task -Force | Out-Null

Write-Host ''
Write-Host "Задача '$TaskName' зарегистрирована:" -ForegroundColor Green
Write-Host "  запуск      : при входе в систему + $DelaySeconds с"
Write-Host "  команда     : $pythonw `"$Script`""
Write-Host "  отключить   : Disable-ScheduledTask -TaskName '$TaskName'"
Write-Host "  включить    : Enable-ScheduledTask  -TaskName '$TaskName'"
Write-Host ''
