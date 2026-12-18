# install.ps1 — установка/обновление лайт-версии МиниГена на этом компьютере.
#
# Что делает:
#   * копирует утилиту в `%LOCALAPPDATA%\Programs\minigen-lite` (одна копия
#     на машине — чтобы не путаться в версиях, как у net-monitor);
#   * кладёт ярлык «МиниГен — лайт» на рабочий стол и в меню «Пуск»;
#   * проверяет, что Python на месте.
#
# Права администратора не нужны: всё в профиле пользователя.
# Установщик НЕ запускает сервис и НЕ трогает профиль MiniMax Code — запуск
# обслуживания делает владелец кнопкой в окне.

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}

$AppName = 'minigen-lite'
$src = $PSScriptRoot
$dst = Join-Path $env:LOCALAPPDATA "Programs\$AppName"

function Get-VersionFrom([string]$path) {
    if (-not (Test-Path $path)) { return $null }
    $m = [regex]::Match([System.IO.File]::ReadAllText($path, [System.Text.Encoding]::UTF8),
                        "(?m)^\`$AppVersion\s*=\s*'([^']+)'")
    if ($m.Success) { return $m.Groups[1].Value }
    return $null
}

# --- 0. Python ---
# ⚠️ Ищем И `pythonw.exe` (без окна консоли), а не только `python.exe`:
#    заказ владельца 07.12.2026 — «окно терминала не появлялось». Ярлык на
#    `python.exe` открывает чёрное окно консоли; `pythonw.exe` не создаёт
#    консоль вовсе.
$python = $null
$pythonw = $null
foreach ($cand in @('python.exe', 'py.exe')) {
    $cmd = Get-Command $cand -ErrorAction SilentlyContinue
    if ($cmd -and -not $python) { $python = $cmd.Source }
}
if (-not $python) {
    throw 'Python 3.9+ not found in PATH. Install it and run this installer again.'
}
# pythonw.exe лежит рядом с python.exe — того же интерпретатора.
$pywGuess = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
if (Test-Path $pywGuess) {
    $pythonw = $pywGuess
} else {
    $cmdw = Get-Command 'pythonw.exe' -ErrorAction SilentlyContinue
    if ($cmdw) { $pythonw = $cmdw.Source }
}
if (-not $pythonw) {
    throw 'pythonw.exe not found (it must sit next to python.exe). The light version must start without a console window.'
}
Write-Host "  python : $python"
Write-Host "  pythonw: $pythonw  (launcher without a console window)"

# --- 1. Куда ставим ---
if ((Resolve-Path $src).Path -eq $dst) {
    throw 'The installer was started from the installed copy - there is nothing to install. Run it from the repository or the unpacked archive.'
}
Write-Host ''
Write-Host "minigen-lite: installing into $dst" -ForegroundColor Cyan

# Закрыть работающий экземпляр (он держит окно) — иначе файл занят.
$running = Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue |
           Where-Object { $_.CommandLine -match 'minigen_lite' }
foreach ($p in @($running)) {
    Write-Host "  closing a running instance (PID $($p.ProcessId))"
    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
}

# --- 2. Заместить файлы (настройки и журнал живут отдельно, в %LOCALAPPDATA%\mcode-web) ---
New-Item -ItemType Directory -Path $dst -Force | Out-Null
foreach ($f in @('minigen_lite_core.py', 'minigen_lite_gui.py', 'minigen_lite.py',
                 'minigen_lite_daemon.py', 'minigen_lite_autostart.py',
                 'minigen_lite_net.py', 'minigen_lite_pool.py',
                 'minigen_lite_pulse.py', 'minigen_lite_rescue.py',
                 'minigen_lite_policy.py', 'minigen_account_signal.py',
                 'install-autostart.ps1', 'install-rescue.ps1',
                 'Запустить.cmd', 'Запустить.vbs',
                 'launch.vbs', 'README.md')) {
    $p = Join-Path $src $f
    if (Test-Path $p) { Copy-Item $p $dst -Force }
}

# --- 3. Ярлыки ---
# ⚠️ Ярлык ведёт на **pythonw.exe**: консольное окно не создаётся вовсе
#    (заказ владельца 07.12.2026). На `python.exe` чёрное окно появлялось.
$shell = New-Object -ComObject WScript.Shell
$lnk = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'МиниГен — лайт (обслуживание входа).lnk'))
$lnk.TargetPath = $pythonw
$lnk.Arguments = '"' + (Join-Path $dst 'minigen_lite_gui.py') + '"'
$lnk.WorkingDirectory = $dst
$lnk.WindowStyle = 7          # свёрнуто в трей — вдруг что-то пойдёт не так
$lnk.Description = 'MiniGen light: keeps the default desktop logged in'
$lnk.Save()

$startMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
$lnk2 = $shell.CreateShortcut((Join-Path $startMenu 'МиниГен — лайт (обслуживание входа).lnk'))
$lnk2.TargetPath = $pythonw
$lnk2.Arguments = '"' + (Join-Path $dst 'minigen_lite_gui.py') + '"'
$lnk2.WorkingDirectory = $dst
$lnk2.WindowStyle = 7
$lnk2.Description = 'MiniGen light: keeps the default desktop logged in'
$lnk2.Save()

Write-Host '  installed. Shortcut: "МиниГен — лайт (обслуживание входа)"' -ForegroundColor Green
Write-Host '  Start it and press "Включить обслуживание".' -ForegroundColor Green
Write-Host ''
Write-Host '  Autostart with Windows (optional):' -ForegroundColor Cyan
Write-Host '    powershell -ExecutionPolicy Bypass -File install-autostart.ps1'
Write-Host '    (to turn it off:  ... -File install-autostart.ps1 -Disable)'
Write-Host ''
