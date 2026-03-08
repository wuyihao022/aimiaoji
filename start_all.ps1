param(
  [string]$Config = ".\config.json",
  [switch]$UseLogger
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $projectRoot

function Resolve-JavaHome {
  if ($env:JAVA_HOME -and (Test-Path (Join-Path $env:JAVA_HOME "bin\javaw.exe"))) {
    return $env:JAVA_HOME
  }

  $javawCmd = Get-Command javaw.exe -ErrorAction SilentlyContinue
  if ($javawCmd) {
    return Split-Path (Split-Path $javawCmd.Source -Parent) -Parent
  }

  $adoptiumDir = "C:\Program Files\Eclipse Adoptium"
  if (Test-Path $adoptiumDir) {
    $candidates = Get-ChildItem $adoptiumDir -Directory -ErrorAction SilentlyContinue |
      Where-Object { $_.Name -like "jre-*" } |
      Sort-Object Name -Descending
    if ($candidates) {
      return $candidates[0].FullName
    }
  }

  return $null
}

$loggerBat = Join-Path $projectRoot "tools\LiveCaptionsLogger\LiveCaptionsLogger-shadow-1.1.1\bin\LiveCaptionsLogger.bat"

if ($UseLogger) {
  if (-not (Test-Path $loggerBat)) {
    Write-Host "[WARN] LiveCaptionsLogger not found at: $loggerBat"
  } else {
    $javaHome = Resolve-JavaHome
    if (-not $javaHome) {
      Write-Host "[WARN] Java runtime not found. Install Temurin JRE 11+ first."
    } else {
      $env:JAVA_HOME = $javaHome
      Write-Host "[INFO] JAVA_HOME=$javaHome"
      Write-Host "[INFO] Starting LiveCaptionsLogger..."
      Start-Process -FilePath $loggerBat -WorkingDirectory (Split-Path $loggerBat -Parent) -WindowStyle Minimized | Out-Null
      Start-Sleep -Seconds 2
    }
  }
}

Write-Host "[INFO] Starting notes pipeline..."
python -u .\live_captions_notes.py --config $Config
