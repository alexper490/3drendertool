<#
  sole2cad setup check (Windows). Run it any time:

    powershell -ExecutionPolicy Bypass -File .\doctor.ps1

  Prints one line per requirement: OK / MISSING / OPTIONAL, and the exact command that fixes
  anything missing. Changes nothing on its own. Exit code 0 = ready to run .\start.ps1.
  (AI assistants: see AGENTS.md for how to use this.)
#>
$ErrorActionPreference = "Continue"
Set-Location -Path $PSScriptRoot
$ready = $true

function Show([string]$state, [string]$what, [string]$fix = "") {
  $color = @{ "OK" = "Green"; "MISSING" = "Red"; "OPTIONAL" = "Yellow"; "INFO" = "Gray" }[$state]
  Write-Host ("[{0,-8}] {1}" -f $state, $what) -ForegroundColor $color
  if ($fix) { Write-Host "           fix: $fix" -ForegroundColor DarkGray }
}

function Find-Exe([string]$name, [string[]]$extra) {
  $c = Get-Command $name -ErrorAction SilentlyContinue
  if ($c) { return $c.Source }
  foreach ($p in $extra) { if ($p -and (Test-Path $p)) { return $p } }
  return $null
}

Write-Host "sole2cad doctor - $(Get-Date -Format 'yyyy-MM-dd HH:mm')" -ForegroundColor Cyan
Write-Host "folder: $PSScriptRoot"
Write-Host ""

# 1. OS
$os = [Environment]::OSVersion.Version
Show "INFO" "Windows $($os.Major).$($os.Minor) build $($os.Build), PowerShell $($PSVersionTable.PSVersion)"

# 2. uv (brings its own Python 3.12)
$uvExtra = @("$env:USERPROFILE\.local\bin\uv.exe", "$env:USERPROFILE\.cargo\bin\uv.exe")
$uvExtra += (Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Recurse -Filter uv.exe -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty FullName)
$uv = Find-Exe "uv" $uvExtra
if ($uv) { Show "OK" "uv: $(& $uv --version)" }
else { $ready = $false; Show "MISSING" "uv (Python package manager; installs Python 3.12 for you)" "winget install --id astral-sh.uv -e   (then open a NEW PowerShell window)" }

# 3. Python environment with sole2cad installed
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (Test-Path $py) {
  $check = & $py -c "import sole2cad, cadquery, cv2, fitz, fastapi; print('ok')" 2>$null
  if ($check -eq "ok") { Show "OK" "Python environment (.venv) with sole2cad, CadQuery, OpenCV, PyMuPDF, FastAPI" }
  else { $ready = $false; Show "MISSING" "Python environment exists but packages are incomplete" "uv sync" }
} else {
  $ready = $false
  Show "MISSING" "Python environment (.venv) not created yet" "uv sync   (first time takes a few minutes; or just run .\start.ps1)"
}

# 4. Web app (prebuilt in the shared zip; Node only needed to rebuild it)
if (Test-Path "web\dist\index.html") { Show "OK" "web app built (web\dist)" }
else {
  $npm = Find-Exe "npm" @("C:\Program Files\nodejs\npm.cmd")
  if ($npm) { Show "OPTIONAL" "web app not built yet; start.ps1 will build it with Node ($npm)" }
  else { $ready = $false; Show "MISSING" "web app not built and Node.js not found" "winget install --id OpenJS.NodeJS.LTS -e   (or use the shared zip, which includes web\dist)" }
}

# 5. Tesseract OCR (reads callout text; app still works without it)
$tess = Find-Exe "tesseract" @("C:\Program Files\Tesseract-OCR\tesseract.exe", "C:\Program Files (x86)\Tesseract-OCR\tesseract.exe")
if ($tess) { Show "OK" "Tesseract OCR: $((& $tess --version 2>&1 | Select-Object -First 1))" }
else { Show "OPTIONAL" "Tesseract OCR not found: callout text won't be read (use Estimate missing dimensions or type values)" "winget install --id UB-Mannheim.TesseractOCR -e" }

# 6. Rhino (only for Open in Rhino / Verify in Rhino)
$rh = $null
foreach ($v in "9", "8") { $p = "C:\Program Files\Rhino $v\System\Rhino.exe"; if (Test-Path $p) { $rh = $p; break } }
if ($rh) { Show "OK" "Rhino: $rh" }
else { Show "OPTIONAL" "Rhino 8/9 not found: 'Open in Rhino' is disabled; you can still download the files and open them in Rhino yourself" }

# 7. Port
$busy = Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue
if ($busy) { Show "INFO" "port 8765 is in use (sole2cad may already be running) - open http://127.0.0.1:8765 or use .\start.ps1 -Port 8766" }
else { Show "OK" "port 8765 is free" }

Write-Host ""
if ($ready) {
  Write-Host "READY. Start it with:  .\start.ps1" -ForegroundColor Green
  exit 0
} else {
  Write-Host "NOT READY YET. Run the 'fix' commands above (in order), then run this check again." -ForegroundColor Red
  exit 1
}
