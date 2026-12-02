# Builds "Perp Desk.exe" (the desktop window around the tracker) with the C# compiler that ships with Windows.
# The first time, it downloads Microsoft's WebView2 SDK from nuget.org and copies the three DLLs it needs into app\.
#   powershell -ExecutionPolicy Bypass -File build.ps1
# -Out puts the exe somewhere else (build-installer.ps1 uses it, so a running Perp Desk.exe doesn't block the build).
param([string]$Out = "")
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$app = Join-Path $here "app"
$version = "1.0.2903.40"
if (-not $Out) { $Out = Join-Path $here "Perp Desk.exe" }

$need = "Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll", "WebView2Loader.dll"
if (($need | Where-Object { -not (Test-Path (Join-Path $app $_)) }).Count) {
    Write-Host "Downloading Microsoft.Web.WebView2 $version from nuget.org..."
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ("webview2-" + [Guid]::NewGuid())
    New-Item -ItemType Directory $tmp | Out-Null
    $zip = Join-Path $tmp "webview2.zip"
    Invoke-WebRequest "https://www.nuget.org/api/v2/package/Microsoft.Web.WebView2/$version" -OutFile $zip -UseBasicParsing
    Expand-Archive $zip (Join-Path $tmp "pkg")
    New-Item -ItemType Directory -Force $app | Out-Null
    Copy-Item (Join-Path $tmp "pkg\lib\net462\Microsoft.Web.WebView2.Core.dll") $app
    Copy-Item (Join-Path $tmp "pkg\lib\net462\Microsoft.Web.WebView2.WinForms.dll") $app
    Copy-Item (Join-Path $tmp "pkg\runtimes\win-x64\native\WebView2Loader.dll") $app
    Remove-Item -Recurse -Force $tmp
}

$csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
& $csc /nologo /target:winexe /platform:x64 `
    /win32icon:"$here\assets\perp-desk.ico" `
    /r:"$app\Microsoft.Web.WebView2.Core.dll" /r:"$app\Microsoft.Web.WebView2.WinForms.dll" `
    /r:System.Windows.Forms.dll /r:System.Drawing.dll `
    /out:"$Out" "$here\assets\app.cs"
if ($LASTEXITCODE -ne 0) { throw "Build failed" }
Write-Host "Built: $Out"
