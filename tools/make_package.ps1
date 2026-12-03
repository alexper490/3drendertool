<#
  Build the shareable zip (email it, or put it on a drive):

    powershell -ExecutionPolicy Bypass -File tools\make_package.ps1

  Contents = files tracked by git (so samples/, outputs/, .venv, node_modules and anything
  git-ignored can never get in) + the prebuilt web app (web\dist) so recipients don't need
  Node.js. Output: dist\sole2cad-<date>.zip
#>
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

# fresh frontend build (local mode: no VITE_API_BASE)
$npm = (Get-Command npm -ErrorAction SilentlyContinue).Source
if (-not $npm -and (Test-Path "C:\Program Files\nodejs\npm.cmd")) { $npm = "C:\Program Files\nodejs\npm.cmd" }
if (-not $npm) { throw "Node.js is needed to build web\dist before packaging" }
$env:Path = (Split-Path $npm) + ";" + $env:Path
Remove-Item Env:VITE_API_BASE -ErrorAction SilentlyContinue
Push-Location web
try {
  if (-not (Test-Path node_modules)) { & $npm ci }
  & $npm run build
  if ($LASTEXITCODE -ne 0) { throw "web build failed" }
} finally { Pop-Location }

$stamp = Get-Date -Format "yyyy-MM-dd"
$stage = Join-Path $env:TEMP "sole2cad_pkg_$([guid]::NewGuid().ToString('N').Substring(0,8))"
$dest = Join-Path $stage "sole2cad"
New-Item -ItemType Directory -Force $dest | Out-Null

$files = git ls-files
foreach ($f in $files) {
  if ($f -match '^(samples|outputs)/') { throw "refusing to package $f" }
  if (-not (Test-Path -LiteralPath $f)) { continue }  # deleted in working tree
  $target = Join-Path $dest $f
  New-Item -ItemType Directory -Force (Split-Path $target) | Out-Null
  Copy-Item -LiteralPath $f -Destination $target
}
Copy-Item -Recurse "web\dist" (Join-Path $dest "web\dist")

New-Item -ItemType Directory -Force "dist" | Out-Null
$zip = Join-Path $root "dist\sole2cad-$stamp.zip"
if (Test-Path $zip) { Remove-Item $zip }
# Python zipfile: forward-slash paths (Mac-friendly) and executable bit on the .sh scripts
$py = Join-Path $root ".venv\Scripts\python.exe"
$code = @"
import os, sys, zipfile
src, out = sys.argv[1], sys.argv[2]
base = os.path.dirname(src)
with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
    for d, _, fs in os.walk(src):
        for f in fs:
            full = os.path.join(d, f)
            arc = os.path.relpath(full, base).replace(os.sep, '/')
            zi = zipfile.ZipInfo.from_file(full, arc)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = (0o100755 if f.endswith('.sh') else 0o100644) << 16
            with open(full, 'rb') as fh:
                z.writestr(zi, fh.read())
"@
$zpy = Join-Path $stage "zipit.py"; [IO.File]::WriteAllText($zpy, $code); & $py $zpy $dest $zip
if ($LASTEXITCODE -ne 0) { throw "zip failed" }
Remove-Item -Recurse -Force $stage
$mb = [math]::Round((Get-Item $zip).Length / 1MB, 1)
Write-Host "wrote $zip ($mb MB, $($files.Count) tracked files + web\dist)"
