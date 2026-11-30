# Turns a picture into a 16-bit-style pixel-art Windows icon (.ico) plus a preview PNG.
# Usage: powershell -NoProfile -File make-icon.ps1 -Source <image> -OutDir <folder>
param([Parameter(Mandatory)] [string]$Source, [Parameter(Mandatory)] [string]$OutDir)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationCore, System.Drawing
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

# 1. Decode (WIC handles WebP/PNG/JPG) and re-save as PNG so System.Drawing can read it
$fs = [IO.File]::OpenRead($Source)
$dec = [System.Windows.Media.Imaging.BitmapDecoder]::Create($fs, 'None', 'OnLoad')
$enc = New-Object System.Windows.Media.Imaging.PngBitmapEncoder
$enc.Frames.Add($dec.Frames[0]); $tmp = Join-Path $OutDir 'source.png'
$out = [IO.File]::Create($tmp); $enc.Save($out); $out.Close(); $fs.Close()
$src = [System.Drawing.Bitmap]::FromFile($tmp)

# 2. Crop to the face (square), centred a little high
$side = [int]($src.Width * 0.80); $cx = [int]($src.Width * 0.50); $cy = [int]($src.Height * 0.42)
$crop = New-Object System.Drawing.Rectangle ([Math]::Max(0, $cx - $side / 2)), ([Math]::Max(0, $cy - $side / 2)), $side, $side

# 16-bit console-style palette: night navy -> teal -> paper white (matches Perp Desk)
$palette = @('#070a12', '#132033', '#1e3a4f', '#2b5e6b', '#3f8a8a', '#6fb8a8', '#b4dcc8', '#eef6ea') |
  ForEach-Object { [System.Drawing.ColorTranslator]::FromHtml($_) }
$bayer = @(0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5)

function New-PixelArt([int]$grid) {
  $small = New-Object System.Drawing.Bitmap $grid, $grid
  $g = [System.Drawing.Graphics]::FromImage($small)
  $g.InterpolationMode = 'HighQualityBicubic'; $g.PixelOffsetMode = 'HighQuality'
  $g.DrawImage($src, (New-Object System.Drawing.Rectangle 0, 0, $grid, $grid), $crop, 'Pixel'); $g.Dispose()
  # grayscale, stretch contrast, ordered-dither into the 8-colour palette
  $lum = New-Object 'double[,]' $grid, $grid; $min = 1.0; $max = 0.0
  for ($y = 0; $y -lt $grid; $y++) { for ($x = 0; $x -lt $grid; $x++) {
    $c = $small.GetPixel($x, $y); $l = (0.299 * $c.R + 0.587 * $c.G + 0.114 * $c.B) / 255
    $lum[$x, $y] = $l; if ($l -lt $min) { $min = $l }; if ($l -gt $max) { $max = $l } } }
  $n = $palette.Count - 1
  for ($y = 0; $y -lt $grid; $y++) { for ($x = 0; $x -lt $grid; $x++) {
    $l = ($lum[$x, $y] - $min) / [Math]::Max(0.001, $max - $min)
    $l = [Math]::Pow($l, 1.15)                              # keep the ink dark
    $d = ($bayer[($y % 4) * 4 + ($x % 4)] / 16.0 - 0.5) / $n # dither
    # (use 0.0/1.0: with plain 0/1 PowerShell picks the integer Min/Max and truncates)
    $i = [int][Math]::Round(([Math]::Min([double]1.0, [Math]::Max([double]0.0, [double]($l + $d)))) * $n)
    $small.SetPixel($x, $y, $palette[$i]) } }
  return $small
}

function Scale-Up($bmp, [int]$size) {
  $big = New-Object System.Drawing.Bitmap $size, $size
  $g = [System.Drawing.Graphics]::FromImage($big)
  $g.InterpolationMode = 'NearestNeighbor'; $g.PixelOffsetMode = 'Half'
  $g.DrawImage($bmp, 0, 0, $size, $size); $g.Dispose(); return $big
}

function To-Png($bmp) { $ms = New-Object IO.MemoryStream; $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png); ,$ms.ToArray() }

$g32 = New-PixelArt 32; $g24 = New-PixelArt 24; $g16 = New-PixelArt 16
$frames = [ordered]@{ 16 = (Scale-Up $g16 16); 24 = (Scale-Up $g24 24); 32 = (Scale-Up $g32 32); 48 = (Scale-Up $g24 48)
  64 = (Scale-Up $g32 64); 128 = (Scale-Up $g32 128); 256 = (Scale-Up $g32 256) }
(Scale-Up $g32 512).Save((Join-Path $OutDir 'perp-desk-icon-preview.png'), [System.Drawing.Imaging.ImageFormat]::Png)

# 3. Write the .ico (PNG-compressed entries, supported by Windows Vista and later)
$entries = @($frames.GetEnumerator())   # (ordered dict + int keys would index by position)
$pngs = @(); foreach ($e in $entries) { $pngs += ,(To-Png $e.Value) }
$ico = New-Object IO.MemoryStream; $w = New-Object IO.BinaryWriter $ico
$w.Write([uint16]0); $w.Write([uint16]1); $w.Write([uint16]$entries.Count)
$offset = 6 + 16 * $entries.Count; $i = 0
foreach ($e in $entries) {
  $sz = [int]$e.Key; $b = if ($sz -ge 256) { 0 } else { $sz }
  $w.Write([byte]$b); $w.Write([byte]$b); $w.Write([byte]0); $w.Write([byte]0)
  $w.Write([uint16]1); $w.Write([uint16]32); $w.Write([uint32]$pngs[$i].Length); $w.Write([uint32]$offset)
  $offset += $pngs[$i].Length; $i++ }
foreach ($p in $pngs) { $w.Write($p) }
[IO.File]::WriteAllBytes((Join-Path $OutDir 'perp-desk.ico'), $ico.ToArray())
$src.Dispose(); Remove-Item $tmp
"icon written: $(Join-Path $OutDir 'perp-desk.ico')"
