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
$python = $null
foreach ($cand in @('python.exe', 'py.exe')) {
    $cmd = Get-Command $cand -ErrorAction SilentlyContinue
    if ($cmd) { $python = $cmd.Source; break }
}
if (-not $python) {
    throw 'Python 3.9+ not found in PATH. Install it and run this installer again.'
}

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
                 'minigen_lite_daemon.py', 'Запустить.cmd', 'README.md')) {
    $p = Join-Path $src $f
    if (Test-Path $p) { Copy-Item $p $dst -Force }
}

# --- 3. Ярлыки ---
$shell = New-Object -ComObject WScript.Shell
$lnk = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'МиниГен — лайт (обслуживание входа).lnk'))
$lnk.TargetPath = $python
$lnk.Arguments = '"' + (Join-Path $dst 'minigen_lite_gui.py') + '"'
$lnk.WorkingDirectory = $dst
$lnk.Description = 'MiniGen light: keeps the default desktop logged in'
$lnk.Save()

$startMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
$lnk2 = $shell.CreateShortcut((Join-Path $startMenu 'МиниГен — лайт (обслуживание входа).lnk'))
$lnk2.TargetPath = $python
$lnk2.Arguments = '"' + (Join-Path $dst 'minigen_lite_gui.py') + '"'
$lnk2.WorkingDirectory = $dst
$lnk2.Description = 'MiniGen light: keeps the default desktop logged in'
$lnk2.Save()

Write-Host '  installed. Shortcut: "МиниГен — лайт (обслуживание входа)"' -ForegroundColor Green
Write-Host '  Start it and press "Включить обслуживание".' -ForegroundColor Green
Write-Host ''
