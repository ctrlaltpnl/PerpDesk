# Builds the Windows setup program: dist\PerpDesk-Setup-<version>.exe
#   powershell -ExecutionPolicy Bypass -File build-installer.ps1 -Version 1.0.0
# Needs Inno Setup (free, https://jrsoftware.org/isdl.php). The first run downloads the portable ("embeddable")
# Python from python.org that the setup program ships, so the people you share it with don't need Python.
param([string]$Version = "1.0.0", [string]$PythonVersion = "3.13.17")
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$build = Join-Path $here "build"
New-Item -ItemType Directory -Force $build | Out-Null

# 1. the desktop app (built into build\, so a running Perp Desk.exe doesn't get in the way)
& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $here "build.ps1") -Out (Join-Path $build "Perp Desk.exe")
if ($LASTEXITCODE -ne 0) { throw "build.ps1 failed" }

# 2. portable Python (Perp Desk only uses Python's standard library, so nothing else is installed)
$zip = Join-Path $build "python-$PythonVersion-embed-amd64.zip"
if (-not (Test-Path $zip)) {
    Write-Host "Downloading Python $PythonVersion (embeddable) from python.org..."
    $ProgressPreference = "SilentlyContinue"
    Invoke-WebRequest "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip" -OutFile $zip -UseBasicParsing
}
$py = Join-Path $build "python"
if (Test-Path $py) { Remove-Item -Recurse -Force $py }
Expand-Archive $zip $py

# 3. the marker that tells server.py to keep data in %LOCALAPPDATA%\PerpDesk
Set-Content (Join-Path $build "installed.txt") "Installed by the Perp Desk setup program. Wallets, settings and data are in %LOCALAPPDATA%\PerpDesk." -Encoding ascii

# 3b. which commit this setup program is built from (the Update button compares against GitHub's main branch)
$sha = (git -C $here rev-parse HEAD 2>$null); $date = (git -C $here log -1 --format=%cI 2>$null); $msg = (git -C $here log -1 --format=%s 2>$null)
if ($sha) { @{ sha = "$sha".Trim(); date = "$date".Trim(); message = "$msg".Trim() } | ConvertTo-Json | Set-Content (Join-Path $build "version.json") -Encoding utf8 }
else { Set-Content (Join-Path $build "version.json") "null" -Encoding ascii }

# 4. the setup program
$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 7\ISCC.exe", "$env:ProgramFiles\Inno Setup 7\ISCC.exe",
          "${env:ProgramFiles(x86)}\Inno Setup 7\ISCC.exe", "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
          "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup isn't installed. Get it free from https://jrsoftware.org/isdl.php, then run this again." }
& $iscc /Q "/DAppVer=$Version" (Join-Path $here "installer\PerpDesk.iss")
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
$out = Join-Path $here "dist\PerpDesk-Setup-$Version.exe"
Write-Host ("Built: {0} ({1:N1} MB)" -f $out, ((Get-Item $out).Length / 1MB))
