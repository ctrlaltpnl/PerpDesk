# Makes big copies and ASCII versions of the original Perp Desk pixel logo, without changing a pixel.
# Reads assets\perp-desk-icon-preview.png (a 32x32 grid drawn at 16x) and writes into promo\.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$here = $PSScriptRoot
$src = [System.Drawing.Bitmap]::FromFile((Join-Path $here '..\assets\perp-desk-icon-preview.png'))
$N = 32; $cell = $src.Width / $N

# 1. read the grid back exactly (centre of each cell)
$grid = New-Object System.Drawing.Bitmap $N, $N
for ($y = 0; $y -lt $N; $y++) { for ($x = 0; $x -lt $N; $x++) {
  $grid.SetPixel($x, $y, $src.GetPixel([int]($x * $cell + $cell / 2), [int]($y * $cell + $cell / 2))) } }
$src.Dispose()

function Save-Scaled([int]$size, [string]$name) {
  $big = New-Object System.Drawing.Bitmap $size, $size
  $g = [System.Drawing.Graphics]::FromImage($big)
  $g.InterpolationMode = 'NearestNeighbor'; $g.PixelOffsetMode = 'Half'
  $g.DrawImage($grid, 0, 0, $size, $size); $g.Dispose()
  $big.Save((Join-Path $here $name), [System.Drawing.Imaging.ImageFormat]::Png); $big.Dispose()
  "wrote $name"
}
$grid.Save((Join-Path $here 'src\pixel-logo-32.png'), [System.Drawing.Imaging.ImageFormat]::Png)
Save-Scaled 1024 'pixel-logo-1024.png'
Save-Scaled 2048 'pixel-logo-2048.png'

# 2. ASCII: the logo uses 8 shades, so each shade gets one character. Two characters per pixel keeps it square.
$colors = @{}
for ($y = 0; $y -lt $N; $y++) { for ($x = 0; $x -lt $N; $x++) { $c = $grid.GetPixel($x, $y); $colors[$c.ToArgb()] = $c } }
$shades = @($colors.Values | Sort-Object { 0.299 * $_.R + 0.587 * $_.G + 0.114 * $_.B })
$rank = @{}; for ($i = 0; $i -lt $shades.Count; $i++) { $rank[$shades[$i].ToArgb()] = $i }
$top = $shades.Count - 1
$rampDark = ' .:-=+*#%@'     # for dark backgrounds: bright pixels get dense characters
function Pick([string]$ramp, [int]$i) { $ramp[[int][Math]::Round($i / [double]$top * ($ramp.Length - 1))] }

$forDark = New-Object System.Text.StringBuilder; $forLight = New-Object System.Text.StringBuilder
$html = New-Object System.Text.StringBuilder
for ($y = 0; $y -lt $N; $y++) {
  for ($x = 0; $x -lt $N; $x++) {
    $c = $grid.GetPixel($x, $y); $i = $rank[$c.ToArgb()]
    $d = Pick $rampDark $i; $l = Pick $rampDark ($top - $i)
    [void]$forDark.Append("$d$d"); [void]$forLight.Append("$l$l")
    # colour by shade from dim teal to foam, so every character shows on the dark background
    $t = $i / [double]$top; $hex = '#{0:x2}{1:x2}{2:x2}' -f [int](47 + (232 - 47) * $t), [int](109 + (251 - 109) * $t), [int](99 + (245 - 99) * $t)
    $ch = [System.Net.WebUtility]::HtmlEncode("$d$d")
    [void]$html.Append("<span style=""color:$hex"">$ch</span>")
  }
  [void]$forDark.AppendLine(); [void]$forLight.AppendLine(); [void]$html.Append("`n")
}
$utf8 = New-Object System.Text.UTF8Encoding $false
[IO.File]::WriteAllText((Join-Path $here 'pixel-logo-ascii-dark-bg.txt'), $forDark.ToString(), $utf8)
[IO.File]::WriteAllText((Join-Path $here 'pixel-logo-ascii-light-bg.txt'), $forLight.ToString(), $utf8)
$page = @"
<!doctype html>
<html><head><meta charset="utf-8"><style>
  html, body { margin: 0; width: 1000px; height: 1000px; background: #04201c; display: grid; place-items: center; }
  pre { margin: 0; font: 700 22px/1.2 Consolas, monospace; letter-spacing: 0; }
</style></head><body><pre>$($html.ToString())</pre></body></html>
"@
[IO.File]::WriteAllText((Join-Path $here 'src\ascii.html'), $page, $utf8)
# the same coloured art as a script, for pages that place it themselves (the wallpaper)
$js = 'window.ASCII_ART = ' + (ConvertTo-Json $html.ToString() -Compress) + ';'
# plus the real pixel colours and each pixel's character, so a page can draw coloured cells (easier to read big)
$cells = New-Object System.Collections.ArrayList
for ($y = 0; $y -lt $N; $y++) { $row = @(); for ($x = 0; $x -lt $N; $x++) {
  $c = $grid.GetPixel($x, $y); $row += ,@(('#{0:x2}{1:x2}{2:x2}' -f $c.R, $c.G, $c.B), [string](Pick $rampDark $rank[$c.ToArgb()]), $rank[$c.ToArgb()]) }
  [void]$cells.Add($row) }
$js += "`nwindow.PIXEL_CELLS = " + (ConvertTo-Json -InputObject $cells -Compress -Depth 5) + ';'
[IO.File]::WriteAllText((Join-Path $here 'src\ascii-art.js'), $js, $utf8)
"wrote pixel-logo-ascii-dark-bg.txt, pixel-logo-ascii-light-bg.txt ($($shades.Count) shades)"
$grid.Dispose()
