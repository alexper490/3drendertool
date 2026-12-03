<#
  sole2cad: one-command start (Windows PowerShell).

    .\start.ps1               # set up if needed, build the web app if needed, serve, open browser
    .\start.ps1 -Port 9000
    .\start.ps1 -Rebuild      # force a fresh frontend build
    .\start.ps1 -NoBrowser

  The server binds to 127.0.0.1 only. Nothing is saved: uploads and results live in a temporary
  session folder that is deleted when the server stops (download your zip first).
  The optional AI callout reader stays off unless ANTHROPIC_API_KEY is set in this shell AND
  you switch it on per project and confirm per file; confidential files are never sent.
#>
param(
  [int]$Port = 8765,
  [switch]$Rebuild,
  [switch]$NoBrowser
)
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

function Find-Tool([string]$name, [string[]]$extra) {
  $cmd = Get-Command $name -ErrorAction SilentlyContinue
  if ($cmd) { return $cmd.Source }
  foreach ($p in $extra) { if (Test-Path $p) { return $p } }
  return $null
}

# 1. Python environment (uv installs its own Python 3.12)
$uv = Find-Tool "uv" @("$env:USERPROFILE\.local\bin\uv.exe", "$env:USERPROFILE\.cargo\bin\uv.exe", (Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Recurse -Filter uv.exe -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName))
if (-not (Test-Path ".venv\Scripts\sole2cad.exe")) {
  if (-not $uv) { throw "uv not found. Install it:  winget install --id astral-sh.uv -e   then open a NEW PowerShell window and run .\start.ps1 again (or run .\doctor.ps1 to check everything)." }
  Write-Host "Setting up the Python environment (first run, a few minutes)..."
  & $uv sync
  if ($LASTEXITCODE -ne 0) { throw "uv sync failed" }
}
if (-not (Find-Tool "tesseract" @("C:\Program Files\Tesseract-OCR\tesseract.exe"))) {
  Write-Warning "Tesseract OCR not found: callout text will not be read. Install: winget install --id UB-Mannheim.TesseractOCR -e"
}

# 2. Frontend build (only when missing or asked)
if ($Rebuild -or -not (Test-Path "web\dist\index.html")) {
  $npm = Find-Tool "npm" @("C:\Program Files\nodejs\npm.cmd")
  if (-not $npm) { throw "web\dist is missing and Node.js was not found. Install: winget install --id OpenJS.NodeJS.LTS -e" }
  $env:Path = (Split-Path $npm) + ";" + $env:Path
  Push-Location web
  try {
    if (-not (Test-Path "node_modules")) { & $npm ci; if ($LASTEXITCODE -ne 0) { & $npm install } }
    & $npm run build
    if ($LASTEXITCODE -ne 0) { throw "frontend build failed" }
  } finally { Pop-Location }
}

# 3. Serve
$url = "http://127.0.0.1:$Port/"
Write-Host ""
Write-Host "sole2cad is starting at $url  (Ctrl+C to stop)"
if (-not $NoBrowser) {
  Start-Job -ScriptBlock {
    param($u)
    for ($i = 0; $i -lt 60; $i++) {
      try { Invoke-WebRequest -UseBasicParsing "$($u)api/health" -TimeoutSec 1 | Out-Null; Start-Process $u; return } catch { Start-Sleep -Milliseconds 500 }
    }
  } -ArgumentList $url | Out-Null
}
& ".venv\Scripts\sole2cad.exe" serve --port $Port
