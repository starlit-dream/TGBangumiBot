param(
  [string]$BotToken = "",
  [string]$RadioChannel = "",
  [string]$FileChannel = "",
  [string]$AdminId = "",
  [string]$BgmAccessToken = "",
  [int]$CheckIntervalSeconds = 600,
  [string]$QbtHost = "http://localhost:8080",
  [string]$QbtUsername = "admin",
  [string]$QbtPassword = "adminadmin",
  [switch]$SkipDocker,
  [switch]$NoInstall,
  [switch]$OnlyConfig
)

$ErrorActionPreference = "Stop"

function Write-Info([string]$Message) { Write-Host "[setup] $Message" }

$script:ScriptBoundParams = $PSBoundParameters

function Get-RepoRoot {
  return (Resolve-Path (Join-Path $PSScriptRoot ".")).Path
}

function Ensure-Venv([string]$Root) {
  $venvPy = Join-Path $Root ".venv\Scripts\python.exe"
  if (-not (Test-Path $venvPy)) {
    Write-Info "Creating venv (.venv)..."
    python -m venv (Join-Path $Root ".venv")
  }
  Write-Info "Installing Python dependencies..."
  & $venvPy -m pip install -r (Join-Path $Root "requirements.txt")
}

function Load-Json([string]$Path) {
  if (-not (Test-Path $Path)) { return $null }
  $raw = Get-Content -Path $Path -Raw -Encoding UTF8
  if (-not $raw.Trim()) { return $null }
  return $raw | ConvertFrom-Json
}

function Save-Json([string]$Path, $Obj) {
  $json = $Obj | ConvertTo-Json -Depth 20
  # PowerShell 5.1's -Encoding UTF8 writes BOM; write UTF-8 without BOM for Python's json loader.
  [System.IO.File]::WriteAllText($Path, $json, (New-Object System.Text.UTF8Encoding($false)))
}

function Set-JsonProp($Obj, [string]$Name, $Value) {
  $p = $Obj.PSObject.Properties[$Name]
  if ($null -ne $p) {
    $Obj.$Name = $Value
  } else {
    $Obj | Add-Member -NotePropertyName $Name -NotePropertyValue $Value -Force
  }
}

function Is-MissingValue($Value, [string[]]$Placeholders) {
  if ($null -eq $Value) { return $true }
  $s = "$Value".Trim()
  if (-not $s) { return $true }
  foreach ($ph in $Placeholders) {
    if ($s -eq $ph) { return $true }
  }
  return $false
}

function Prompt-IfMissing([string]$Label, [string]$CurrentValue, [string[]]$Placeholders, [switch]$Optional, [string]$Pattern = "") {
  if (-not (Is-MissingValue $CurrentValue $Placeholders)) { return $CurrentValue }

  while ($true) {
    if ($Optional) {
      $v = Read-Host -Prompt "$Label (optional, press Enter to skip)"
      if (-not $v) { return $v }
      if ($Pattern -and -not ($v -match $Pattern)) {
        Write-Host "Invalid format, please try again."
        continue
      }
      return $v
    }
    $v = Read-Host -Prompt $Label
    if (Is-MissingValue $v $Placeholders) { continue }
    if ($Pattern -and -not ($v -match $Pattern)) {
      Write-Host "Invalid format, please try again."
      continue
    }
    return $v
  }
}

function Ensure-ConfigLocal([string]$Root) {
  $tmpl = Join-Path $Root "config.json"
  $local = Join-Path $Root "config.local.json"

  if (-not (Test-Path $local)) {
    Write-Info "Creating config.local.json from config.json template..."
    Copy-Item -Path $tmpl -Destination $local
  }

  $cfg = Load-Json $local
  if ($null -eq $cfg) { throw "Failed to load $local" }

  if ($BotToken) { Set-JsonProp $cfg "bot_token" $BotToken }
  if ($RadioChannel) { Set-JsonProp $cfg "radio_channel" $RadioChannel }
  if ($FileChannel) { Set-JsonProp $cfg "file_channel" $FileChannel }
  if ($AdminId) { Set-JsonProp $cfg "admin_id" ([long]$AdminId) }
  if ($BgmAccessToken) { Set-JsonProp $cfg "bgm_access_token" $BgmAccessToken }

  if (
    $script:ScriptBoundParams.ContainsKey("CheckIntervalSeconds") -or
    ($null -eq $cfg.PSObject.Properties["check_interval_seconds"]) -or
    (Is-MissingValue $cfg.check_interval_seconds @(""))
  ) {
    Set-JsonProp $cfg "check_interval_seconds" $CheckIntervalSeconds
  }
  if (
    $script:ScriptBoundParams.ContainsKey("QbtHost") -or
    ($null -eq $cfg.PSObject.Properties["qbt_host"]) -or
    (Is-MissingValue $cfg.qbt_host @(""))
  ) {
    Set-JsonProp $cfg "qbt_host" $QbtHost
  }
  if (
    $script:ScriptBoundParams.ContainsKey("QbtUsername") -or
    ($null -eq $cfg.PSObject.Properties["qbt_username"]) -or
    (Is-MissingValue $cfg.qbt_username @(""))
  ) {
    Set-JsonProp $cfg "qbt_username" $QbtUsername
  }
  if (
    $script:ScriptBoundParams.ContainsKey("QbtPassword") -or
    ($null -eq $cfg.PSObject.Properties["qbt_password"]) -or
    (Is-MissingValue $cfg.qbt_password @(""))
  ) {
    Set-JsonProp $cfg "qbt_password" $QbtPassword
  }

  # Interactive prompts for missing required values.
  $cfg.bot_token = Prompt-IfMissing "Enter Telegram bot_token" $cfg.bot_token @("YOUR_TELEGRAM_BOT_TOKEN") -Optional:$false -Pattern '^\d+:[A-Za-z0-9_-]+$'
  $cfg.radio_channel = Prompt-IfMissing "Enter radio_channel (e.g. -100123... or @channelusername)" $cfg.radio_channel @("YOUR_RADIO_CHANNEL_ID") -Optional:$false
  $cfg.file_channel = Prompt-IfMissing "Enter file_channel (e.g. -100123... or @channelusername)" $cfg.file_channel @("YOUR_FILE_CHANNEL_ID") -Optional:$false

  # admin_id prompt (optional)
  $adminProp = $cfg.PSObject.Properties['admin_id']
  $currentAdminId = if ($null -ne $adminProp) { "$($adminProp.Value)" } else { "" }
  if (Is-MissingValue $currentAdminId @("0", "")) {
    $maybeAdmin = Prompt-IfMissing "Enter admin Telegram user ID (numeric, e.g. 123456789)" "" @("") -Optional -Pattern '^\d+$'
    if ($maybeAdmin) { Set-JsonProp $cfg "admin_id" ([long]$maybeAdmin) }
  }

  if (-not $OnlyConfig) {
    if (Is-MissingValue $cfg.bgm_access_token @("")) {
      $maybe = Prompt-IfMissing "Enter Bangumi API access token" $cfg.bgm_access_token @("") -Optional
      if ($maybe) { $cfg.bgm_access_token = $maybe }
    }
  }

  Save-Json $local $cfg
  return $local
}

function Find-DockerCompose {
  $docker = Get-Command docker -ErrorAction SilentlyContinue
  if ($null -eq $docker) { return $null }

  try {
    & docker compose version | Out-Null
    return @("docker", "compose")
  } catch {
    $dc = Get-Command docker-compose -ErrorAction SilentlyContinue
    if ($null -ne $dc) { return @("docker-compose") }
  }
  return $null
}

function Invoke-Compose([string[]]$ComposeCmd, [string[]]$Args) {
  if ($ComposeCmd.Length -eq 2) {
    & $ComposeCmd[0] $ComposeCmd[1] @Args
  } else {
    & $ComposeCmd[0] @Args
  }
}

function Try-QbtLogin([string]$Host, [string]$User, [string]$Pass) {
  try {
    $uri = ($Host.TrimEnd("/") + "/api/v2/auth/login")
    $resp = Invoke-WebRequest -Method Post -Uri $uri -Body @{ username = $User; password = $Pass } -TimeoutSec 5
    return ($resp.Content.Trim() -eq "Ok.")
  } catch {
    return $false
  }
}

function Get-QbtPasswordFromLogs([string[]]$ComposeCmd) {
  try {
    $logs = Invoke-Compose $ComposeCmd @("logs", "qbittorrent", "--no-color", "--tail", "400") | Out-String
  } catch {
    return ""
  }

  # linuxserver/qbittorrent prints a one-time password on first start.
  $patterns = @(
    "(?im)webui\\s+password\\s+is\\s*[:]?\\s*(\\S+)",
    "(?im)the\\s+webui\\s+password\\s+is\\s*[:]?\\s*(\\S+)",
    "(?im)temporary\\s+password\\s*[:]?\\s*(\\S+)"
  )
  foreach ($pat in $patterns) {
    $m = [regex]::Matches($logs, $pat)
    if ($m.Count -gt 0) {
      return $m[$m.Count - 1].Groups[1].Value
    }
  }
  return ""
}

$root = Get-RepoRoot
Push-Location $root
try {
  if (-not $NoInstall) {
    Ensure-Venv $root
  }
  $configPath = Ensure-ConfigLocal $root
  if ($OnlyConfig) {
    Write-Info "Config check complete."
    return
  }

  if (-not $SkipDocker) {
    New-Item -ItemType Directory -Force -Path (Join-Path $root "downloads") | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $root ".docker\\qbittorrent\\config") | Out-Null

    $compose = Find-DockerCompose
    if ($null -eq $compose) {
      Write-Info "Docker not found. Skipping qBittorrent bootstrap. Install Docker Desktop, then rerun setup.ps1."
    } else {
      Write-Info "Starting qBittorrent via docker compose..."
      Invoke-Compose $compose @("up", "-d", "qbittorrent") | Out-Null

      Write-Info "Waiting for qBittorrent WebUI..."
      $ok = $false
      for ($i = 0; $i -lt 30; $i++) {
        if (Try-QbtLogin $QbtHost $QbtUsername $QbtPassword) { $ok = $true; break }
        Start-Sleep -Seconds 1
      }

      if (-not $ok) {
        $pw = Get-QbtPasswordFromLogs $compose
        if ($pw) {
          Write-Info "Detected initial qBittorrent WebUI password from logs; writing to config.local.json..."
          $cfg = Load-Json $configPath
          $cfg.qbt_password = $pw
          Save-Json $configPath $cfg

          $ok2 = $false
          for ($i = 0; $i -lt 10; $i++) {
            if (Try-QbtLogin $QbtHost $QbtUsername $pw) { $ok2 = $true; break }
            Start-Sleep -Seconds 1
          }
          if (-not $ok2) {
            Write-Info "qBittorrent is up but login still failed. Check docker logs and WebUI settings."
          } else {
            Write-Info "qBittorrent login verified."
          }
        } else {
          Write-Info "Could not extract initial qBittorrent password from logs. Run: docker compose logs qbittorrent"
        }
      } else {
        Write-Info "qBittorrent login verified."
      }
    }
  }

  Write-Info "Setup complete."
  Write-Info "Next: edit config.local.json with your Telegram bot token and channel IDs, then run start.bat (or .venv\\Scripts\\python main.py)."
} finally {
  Pop-Location
}
