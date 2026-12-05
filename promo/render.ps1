# Renders the promo pages in src\ to PNGs in this folder with Microsoft Edge (headless).
#   powershell -ExecutionPolicy Bypass -File render.ps1            # everything
#   powershell -ExecutionPolicy Bypass -File render.ps1 logo       # names containing "logo"
param([string]$Only = "")
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
$profile = Join-Path ([IO.Path]::GetTempPath()) "perpdesk-promo-edge"
New-Item -ItemType Directory -Force $profile | Out-Null
$src = (Join-Path $here "src").Replace("\", "/")

# out file, page (with query), width, height, transparent?
$jobs = @(
    @("logo-dark.png",        "logo.html",            1600, 600, $false),
    @("logo-light.png",       "logo.html?bg=light",   1600, 600, $false),
    @("logo-transparent.png", "logo.html?bg=none",    1600, 600, $true),
    @("pixel-logo-ascii.png", "ascii.html",          1000, 1000, $false),
    @("wallpaper-4k.png",     "wallpaper.html",       3840, 2160, $false),
    @("promo-1-hero.png",     "promo-hero.html",      1600, 900, $false),
    @("promo-2-features.png", "promo-features.html",  1600, 900, $false),
    @("promo-3-how-to.png",   "promo-howto.html",     1600, 900, $false),
    @("promo-4-matrix.png",   "promo-matrix.html",    1600, 900, $false),
    @("promo-5-order-flow.png","promo-flow.html",     1600, 900, $false)
)
foreach ($j in $jobs) {
    if ($Only -and $j[0] -notlike "*$Only*") { continue }
    if (-not (Test-Path (Join-Path $here ("src\" + $j[1].Split("?")[0])))) { continue }
    $out = Join-Path $here $j[0]
    $a = @("--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
              "--user-data-dir=$profile", "--virtual-time-budget=6000", "--window-size=$($j[2]),$($j[3])",
              "--screenshot=$out")
    if ($j[4]) { $a += "--default-background-color=00000000" }
    $a += "file:///$src/$($j[1])"
    $p = Start-Process $edge -ArgumentList $a -Wait -PassThru -WindowStyle Hidden -RedirectStandardError (Join-Path $profile "err.txt")
    Start-Sleep -Milliseconds 300
    if (Test-Path $out) { Write-Host ("rendered {0} ({1:N0} KB)" -f $j[0], ((Get-Item $out).Length / 1KB)) } else { Write-Host "FAILED $($j[0])" }
}
