param(
  [switch]$Status,
  [switch]$Check
)

# Индикатор сторожа TokenHarbor в DeepSeek Harness (DSH).
# Трей-иконка: зелёная — DSH жив и плагин обновляет состояние; жёлтая — есть
# замечание; красная — DSH не запущен или плагин не отвечает. Двойной клик —
# подробности, правый клик — меню (лог, запуск DSH, обновить, выход).
# Сам сторож — Host-плагин @local/minigen-tokenharbor-watch внутри DSH.

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$statePath = Join-Path $env:USERPROFILE '.minigen\dsh-tokenharbor-watch.json'
$logPath = Join-Path $env:USERPROFILE '.minigen\dsh-tokenharbor-watch.log'
$dshExe = Join-Path $env:LOCALAPPDATA 'Programs\DeepSeek Harness\DeepSeek Harness.exe'
$dshProcessName = 'DeepSeek Harness'
$trayTitle = 'Сторож TokenHarbor'

function ConvertTo-LocalTime([string]$value) {
  if ([string]::IsNullOrWhiteSpace($value)) { return $null }
  try {
    return [datetimeoffset]::Parse($value).LocalDateTime
  } catch {
    return $null
  }
}

function Get-LastLogLine {
  if (-not (Test-Path -LiteralPath $logPath)) { return $null }
  try {
    $line = Get-Content -LiteralPath $logPath -Tail 1 -Encoding UTF8 -ErrorAction Stop
    if ($line) { return [string]$line }
  } catch { }
  return $null
}

function Get-WatchdogStatus {
  $dshRunning = $null -ne (Get-Process -Name $dshProcessName -ErrorAction SilentlyContinue | Select-Object -First 1)
  $state = $null
  $stateMtime = $null
  if (Test-Path -LiteralPath $statePath) {
    try {
      $stateMtime = (Get-Item -LiteralPath $statePath).LastWriteTime
      $state = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json
    } catch {
      $state = $null
    }
  }

  $ageMinutes = $null
  if ($stateMtime) {
    $ageMinutes = [math]::Round(((Get-Date) - $stateMtime).TotalMinutes, 1)
  }
  $providers = if ($state -and $state.providers) { $state.providers } else { $null }
  $providerProps = if ($providers) { @($providers.PSObject.Properties) } else { @() }
  $providerCount = $providerProps.Count
  $lastProvider = $null
  $lastProviderId = $null
  $lastSwapAt = $null
  foreach ($prop in $providerProps) {
    $p = $prop.Value
    if ($p -and $p.lastSwapAt -and (-not $lastSwapAt -or $p.lastSwapAt -gt $lastSwapAt)) {
      $lastSwapAt = $p.lastSwapAt
      $lastProvider = $p
      $lastProviderId = $prop.Name
    }
  }
  $accountId = if ($lastProvider) { $lastProvider.accountId } else { $null }
  $lastSwapText = if ($lastSwapAt) { [DateTimeOffset]::FromUnixTimeMilliseconds([long]$lastSwapAt).LocalDateTime.ToString('dd.MM.yyyy HH:mm') } else { '—' }
  $lastError = if ($state) { $state.lastError } else { $null }
  $fresh = ($ageMinutes -ne $null -and $ageMinutes -le 6)
  $lastLine = Get-LastLogLine

  $level = 'gray'
  $label = 'Нет данных'
  if (-not $dshRunning) {
    $level = 'red'
    $label = 'DSH не запущен'
  } elseif (-not $state) {
    $level = 'yellow'
    $label = 'Плагин ещё не отвечал'
  } elseif (-not $fresh) {
    $level = 'red'
    $label = 'Плагин не обновляет состояние'
  } elseif ($lastError) {
    $level = 'yellow'
    $label = 'Работает, но есть ошибка'
  } else {
    $level = 'green'
    $label = 'Работает'
  }

  $stateText = if ($ageMinutes -eq $null) { 'состояние не найдено' } else { "состояние обновлено $ageMinutes мин назад" }
  $accountText = if ($accountId) { "#$accountId" } else { '—' }
  $providerText = if ($lastProviderId) { "$lastProviderId ($accountText)" } else { '—' }
  $errorText = if ($lastError) { [string]$lastError } else { '—' }

  $details = @(
    $trayTitle
    "Статус: $label"
    "DSH: $(if ($dshRunning) { 'запущен' } else { 'не запущен' })"
    "Плагин: $stateText"
    "Провайдеров под управлением: $providerCount"
    "Последний провайдер: $providerText"
    "Последняя подмена: $lastSwapText"
    "Последняя ошибка: $errorText"
    if ($lastLine) { "Последняя строка лога: $lastLine" }
    "Лог: $logPath"
  ) -join "`r`n"

  $tooltip = "$trayTitle`: $label"
  if ($accountId) { $tooltip += " (`#$accountId`)" }
  if ($tooltip.Length -gt 63) { $tooltip = $tooltip.Substring(0, 60) + '...' }

  [pscustomobject]@{
    Level = $level
    Label = $label
    Details = $details
    Tooltip = $tooltip
    DshRunning = $dshRunning
  }
}

function Get-LevelColor([string]$level) {
  switch ($level) {
    'green' { return [System.Drawing.Color]::FromArgb(46, 125, 50) }
    'yellow' { return [System.Drawing.Color]::FromArgb(249, 168, 37) }
    'red' { return [System.Drawing.Color]::FromArgb(198, 40, 40) }
    default { return [System.Drawing.Color]::FromArgb(117, 117, 117) }
  }
}

$script:iconCache = @{}
$script:iconBitmaps = @()

function Get-DotIcon([string]$level) {
  if ($script:iconCache.ContainsKey($level)) { return $script:iconCache[$level] }
  $color = Get-LevelColor $level
  $bmp = New-Object System.Drawing.Bitmap 16, 16
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  try {
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.Clear([System.Drawing.Color]::Transparent)
    $brush = New-Object System.Drawing.SolidBrush($color)
    $pen = New-Object System.Drawing.Pen([System.Drawing.Color]::White, 1.5)
    try {
      $g.FillEllipse($brush, 2, 2, 12, 12)
      $g.DrawEllipse($pen, 2, 2, 12, 12)
    } finally {
      $brush.Dispose()
      $pen.Dispose()
    }
    $icon = [System.Drawing.Icon]::FromHandle($bmp.GetHicon())
    $script:iconCache[$level] = $icon
    $script:iconBitmaps += $bmp
    return $icon
  } finally {
    $g.Dispose()
  }
}

function Show-StatusBox {
  $s = Get-WatchdogStatus
  [System.Windows.Forms.MessageBox]::Show(
    $s.Details,
    $trayTitle,
    [System.Windows.Forms.MessageBoxButtons]::OK,
    [System.Windows.Forms.MessageBoxIcon]::Information
  ) | Out-Null
}

if ($Check) {
  $s = Get-WatchdogStatus
  Write-Output $s.Details
  exit 0
}

if ($Status) {
  Show-StatusBox
  exit 0
}

$script:mutex = New-Object System.Threading.Mutex($false, 'Local\MiniGenDshWatchTray')
try {
  if (-not $script:mutex.WaitOne(0)) { exit 0 }
} catch [System.Threading.AbandonedMutexException] {
  # Предыдущий индикатор завершился аварийно — продолжается новый.
}

try {
  $script:notify = New-Object System.Windows.Forms.NotifyIcon
  $script:notify.Icon = Get-DotIcon 'gray'
  $script:notify.Text = $trayTitle
  $script:notify.Visible = $true

  $script:menu = New-Object System.Windows.Forms.ContextMenuStrip
  $statusItem = New-Object System.Windows.Forms.ToolStripMenuItem('Показать статус')
  $statusItem.Add_Click({ Show-StatusBox })
  $logItem = New-Object System.Windows.Forms.ToolStripMenuItem('Открыть лог')
  $logItem.Add_Click({
    if (Test-Path -LiteralPath $logPath) {
      Start-Process -FilePath 'notepad.exe' -ArgumentList @($logPath)
    } else {
      Show-StatusBox
    }
  })
  $dshItem = New-Object System.Windows.Forms.ToolStripMenuItem('Открыть DSH')
  $script:dshItem = $dshItem
  $dshItem.Add_Click({
    if (Test-Path -LiteralPath $dshExe) {
      Start-Process -FilePath $dshExe
    } else {
      [System.Windows.Forms.MessageBox]::Show(
        "Не найден DSH: $dshExe",
        $trayTitle,
        [System.Windows.Forms.MessageBoxButtons]::OK,
        [System.Windows.Forms.MessageBoxIcon]::Warning
      ) | Out-Null
    }
  })
  $refreshItem = New-Object System.Windows.Forms.ToolStripMenuItem('Обновить')
  $refreshItem.Add_Click({
    $s = Get-WatchdogStatus
    $script:notify.Icon = Get-DotIcon $s.Level
    $script:notify.Text = $s.Tooltip
  })
  $exitItem = New-Object System.Windows.Forms.ToolStripMenuItem('Выход')
  $exitItem.Add_Click({
    $script:timer.Stop()
    $script:notify.Visible = $false
    $script:notify.Dispose()
    $script:context.ExitThread()
  })
  [void]$script:menu.Items.Add($statusItem)
  [void]$script:menu.Items.Add($logItem)
  [void]$script:menu.Items.Add($dshItem)
  [void]$script:menu.Items.Add($refreshItem)
  [void]$script:menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
  [void]$script:menu.Items.Add($exitItem)
  $script:notify.ContextMenuStrip = $script:menu
  $script:notify.Add_MouseDoubleClick({ Show-StatusBox })

  $script:context = New-Object System.Windows.Forms.ApplicationContext
  $script:timer = New-Object System.Windows.Forms.Timer
  $script:timer.Interval = 15000
  $script:timer.Add_Tick({
    try {
      $s = Get-WatchdogStatus
      $script:notify.Icon = Get-DotIcon $s.Level
      $script:notify.Text = $s.Tooltip
    } catch { }
  })
  $script:timer.Start()

  $initial = Get-WatchdogStatus
  $script:notify.Icon = Get-DotIcon $initial.Level
  $script:notify.Text = $initial.Tooltip

  [System.Windows.Forms.Application]::Run($script:context)
} finally {
  if ($script:timer) { $script:timer.Dispose() }
  if ($script:notify) { $script:notify.Dispose() }
  if ($script:menu) { $script:menu.Dispose() }
  foreach ($bmp in $script:iconBitmaps) { try { $bmp.Dispose() } catch { } }
  try { $script:mutex.ReleaseMutex() } catch { }
  if ($script:mutex) { $script:mutex.Dispose() }
}
