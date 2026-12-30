# Build script for UniVDL.
#
# The app runs on the official, PSF-signed python.org embeddable runtime
# (plus tkinter taken from python.org's own tcltk.msi). No self-built exe is
# shipped, so Windows Smart App Control does not block the app itself.
#
# Outputs (in .\dist):
#   UniVDL-Setup-<ver>.cmd  single-file self-extracting installer
#                              (works with Smart App Control on, no signing needed
#                               as long as the file has no "downloaded from internet" mark)
#   UniVDL-Setup-<ver>.exe  Inno Setup installer (needs code signing for SAC PCs)
#
# All build tooling lives in %USERPROFILE%\.univdl-build (nothing is installed globally).
#
#   powershell -ExecutionPolicy Bypass -File build.ps1
#   powershell -ExecutionPolicy Bypass -File build.ps1 -Refresh      # re-download bundled tools
#   powershell -ExecutionPolicy Bypass -File build.ps1 -SignCmd 'C:\path\signtool.exe sign /a /fd sha256 /tr http://timestamp.digicert.com /td sha256'
param([switch]$Refresh, [switch]$NoExe, [string]$SignCmd = '', [string]$PyVer = '')

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Root   = $PSScriptRoot
$Dev    = Join-Path $env:USERPROFILE '.univdl-build'
$Vendor = Join-Path $Dev 'vendor\bin'
$Cache  = Join-Path $Dev 'cache'
$Stage  = Join-Path $Dev 'stage\UniVDL'
$Out    = Join-Path $Root 'dist'
New-Item -ItemType Directory -Force $Dev, $Vendor, $Cache, $Out | Out-Null
$env:UV_CACHE_DIR          = "$Dev\uv-cache"
$env:UV_PYTHON_INSTALL_DIR = "$Dev\python"
$env:UV_PYTHON_PREFERENCE  = 'only-managed'
$env:UV_NO_MODIFY_PATH     = '1'

$Version = ([regex]'APP_VERSION = "([^"]+)"').Match((Get-Content "$Root\ytbatch\core.py" -Raw)).Groups[1].Value
Write-Host "== UniVDL $Version =="

function Get-File($url, $out) {
    Write-Host "  download $url"
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $out
}
function Expand-One($zip, $names, $dest) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $z = [IO.Compression.ZipFile]::OpenRead($zip)
    try {
        foreach ($e in $z.Entries) {
            if ($names -contains $e.Name) {
                [IO.Compression.ZipFileExtensions]::ExtractToFile($e, (Join-Path $dest $e.Name), $true)
            }
        }
    } finally { $z.Dispose() }
}

# 1. uv (portable)
$uv = Join-Path $Dev 'uv\uv.exe'
if (-not (Test-Path $uv)) {
    Write-Host '[1] uv'
    $tmp = Join-Path $Dev 'uv.zip'
    Get-File 'https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip' $tmp
    Expand-Archive $tmp (Join-Path $Dev 'uv') -Force
    Remove-Item $tmp
}

# 2. Bundled tools (seed copies shipped inside the installer)
Write-Host '[2] vendor tools'
$gh = 'https://github.com'
if ($Refresh -or -not (Test-Path "$Vendor\yt-dlp.exe")) {
    Get-File "$gh/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe" "$Vendor\yt-dlp.exe" }
if ($Refresh -or -not (Test-Path "$Vendor\youtube-dl")) {
    Get-File "$gh/ytdl-org/ytdl-nightly/releases/latest/download/youtube-dl" "$Vendor\youtube-dl" }
if ($Refresh -or -not (Test-Path "$Vendor\ffmpeg.exe")) {
    $z = Join-Path $Dev 'ffmpeg.zip'
    Get-File "$gh/yt-dlp/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip" $z
    Expand-One $z @('ffmpeg.exe', 'ffprobe.exe') $Vendor
    Remove-Item $z
}
if ($Refresh -or -not (Test-Path "$Vendor\deno.exe")) {
    $z = Join-Path $Dev 'deno.zip'
    Get-File "$gh/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip" $z
    Expand-One $z @('deno.exe') $Vendor
    Remove-Item $z
}

# 3. Icon (only if missing; uses a uv-managed build-only Python + Pillow)
if (-not (Test-Path "$Root\assets\icon.ico")) {
    Write-Host '[3] icon'
    & $uv python install 3.13
    $bpy = (& $uv python find 3.13).Trim()
    & $uv pip install --python $bpy --target "$Dev\buildsite" pillow
    $env:PYTHONPATH = "$Dev\buildsite"; & $bpy "$Root\assets\make_icon.py"; $env:PYTHONPATH = ''
}

# 4. Official python.org embeddable runtime + tkinter
if (-not $PyVer) {
    $vers = (Invoke-WebRequest -UseBasicParsing https://www.python.org/ftp/python/).Links.href |
        Where-Object { $_ -match '^3\.14\.\d+/$' } | ForEach-Object { [version]$_.TrimEnd('/') } | Sort-Object -Descending
    foreach ($v in $vers) {   # newest 3.14.x that still has Windows binaries
        try { Invoke-WebRequest -UseBasicParsing -Method Head "https://www.python.org/ftp/python/$v/amd64/tcltk.msi" | Out-Null; $PyVer = "$v"; break } catch {}
    }
}
Write-Host "[4] Python $PyVer (python.org, signed)"
$embZip = Join-Path $Cache "python-$PyVer-embed-amd64.zip"
if (-not (Test-Path $embZip)) { Get-File "https://www.python.org/ftp/python/$PyVer/python-$PyVer-embed-amd64.zip" $embZip }
$tkDir = Join-Path $Cache "tcltk-$PyVer"
if (-not (Test-Path "$tkDir\DLLs\_tkinter.pyd")) {
    $msi = Join-Path $Cache "tcltk-$PyVer.msi"
    Get-File "https://www.python.org/ftp/python/$PyVer/amd64/tcltk.msi" $msi
    $p = Start-Process msiexec -Wait -PassThru -ArgumentList '/a', "`"$msi`"", '/qn', "TARGETDIR=`"$tkDir`""
    if ($p.ExitCode) { throw "msiexec /a failed ($($p.ExitCode))" }
}

if (Test-Path $Stage) { Remove-Item $Stage -Recurse -Force }
$py = Join-Path $Stage 'python'
New-Item -ItemType Directory -Force $py, "$py\Lib", "$Stage\lib", "$Stage\app", "$Stage\bin" | Out-Null
Expand-Archive $embZip $py -Force
Copy-Item "$tkDir\DLLs\*" $py -Force
Copy-Item "$tkDir\Lib\tkinter" "$py\Lib\" -Recurse -Force
Copy-Item "$tkDir\tcl" "$py\tcl" -Recurse -Force
Get-ChildItem "$py\tcl" | Where-Object { $_.Name -match '^(nmake|dde|registry)' -or $_.Extension -in '.lib', '.sh' } |
    Remove-Item -Recurse -Force
$pth = Get-ChildItem $py -Filter 'python3*._pth' | Select-Object -First 1
$zipName = (Get-ChildItem $py -Filter 'python3*.zip' | Select-Object -First 1).Name
Set-Content $pth.FullName "$zipName`r`n.`r`nLib`r`n..\lib`r`n..\app" -Encoding ascii

# 5. Pure-Python packages
Write-Host '[5] packages'
& $uv pip install --target "$Stage\lib" --python-version ($PyVer -replace '^(\d+\.\d+).*', '$1') `
    --python-platform x86_64-pc-windows-msvc -r "$Root\pyproject.toml"
if ($LASTEXITCODE) { throw 'uv pip install failed' }
& $uv pip install --target "$Stage\lib" --python-version ($PyVer -replace '^(\d+\.\d+).*', '$1') `
    --python-platform x86_64-pc-windows-msvc --no-deps pytubefix
if ($LASTEXITCODE) { throw 'uv pip install pytubefix failed' }
Remove-Item "$Stage\lib\bin" -Recurse -Force -ErrorAction SilentlyContinue
Get-ChildItem "$Stage\lib" -Recurse -Include *.pyd, *.dll, *.exe | Remove-Item -Force   # optional speedups only

# WebView2Loader.dll (Microsoft-signed, from the official Microsoft.Web.WebView2 NuGet package).
# The WebView2 *runtime* itself ships with Windows 11 / Edge and is updated by Windows.
Remove-Item "$Vendor\msedgedriver.exe" -ErrorAction SilentlyContinue   # no longer used (v2.3)
if ($Refresh -or -not (Test-Path "$Vendor\WebView2Loader.dll")) {
    $idx = Invoke-RestMethod 'https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/index.json'
    $wv = ($idx.versions | Where-Object { $_ -notmatch '-' } | Select-Object -Last 1)
    $z = Join-Path $Dev 'webview2.zip'
    Get-File "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$wv/microsoft.web.webview2.$wv.nupkg" $z
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $za = [IO.Compression.ZipFile]::OpenRead($z)
    try {
        $ent = $za.Entries | Where-Object { $_.FullName -match 'win-x64/native/WebView2Loader\.dll$' } | Select-Object -First 1
        [IO.Compression.ZipFileExtensions]::ExtractToFile($ent, "$Vendor\WebView2Loader.dll", $true)
    } finally { $za.Dispose() }
    Remove-Item $z
    Set-Content "$Vendor\WebView2Loader.version" $wv -Encoding ascii
    if ((Get-AuthenticodeSignature "$Vendor\WebView2Loader.dll").Status -ne 'Valid') { throw 'WebView2Loader.dll signature invalid' }
}
# 6. App source + tools
Write-Host '[6] app'
Copy-Item "$Root\run.py" "$Stage\app\"
New-Item -ItemType Directory -Force "$Stage\app\ytbatch", "$Stage\app\assets" | Out-Null
Copy-Item "$Root\ytbatch\*.py" "$Stage\app\ytbatch\"
New-Item -ItemType Directory -Force "$Stage\app\ytbatch\sites" | Out-Null
Copy-Item "$Root\ytbatch\sites\*.py", "$Root\ytbatch\sites\*.json" "$Stage\app\ytbatch\sites\"
Copy-Item "$Root\assets\icon.ico" "$Stage\app\assets\"
Copy-Item "$Vendor\*" "$Stage\bin\"
& "$py\python.exe" -m compileall -q -j 0 "$Stage\lib" "$Stage\app" | Out-Null

# 7. Smoke test with the staged runtime
Write-Host '[7] smoke test'
$v = & "$py\python.exe" "$Stage\app\run.py" --engine yt-dlp --version
if ($LASTEXITCODE) { throw 'yt-dlp module engine failed' }
& "$py\python.exe" -c "import tkinter, ssl, sqlite3, mutagen, certifi, yt_dlp_ejs, aiohttp, websocket, sv_ttk; r = tkinter.Tk(); sv_ttk.set_theme('dark'); r.destroy()"
if ($LASTEXITCODE) { throw 'runtime import test failed' }
$pv = & "$py\python.exe" "$Stage\app\run.py" --engine pytubefix --version
if ($LASTEXITCODE) { throw 'pytubefix engine failed' }
Write-Host "  pytubefix $pv"
$sv = & "$py\python.exe" "$Stage\app\run.py" --engine site --version
if ($LASTEXITCODE) { throw 'site engine failed' }
Write-Host "  site engine: $sv"
Write-Host "  ok (yt-dlp module $v)"
$unsigned = Get-ChildItem $Stage -Recurse -Include *.exe, *.dll, *.pyd |
    Where-Object { (Get-AuthenticodeSignature $_.FullName).Status -ne 'Valid' } | ForEach-Object { $_.Name }
Write-Host "  unsigned binaries (expected: python.org Tcl/Tk DLLs + downloaded tools): $($unsigned -join ', ')"

# 8. Single-file self-extracting .cmd installer
Write-Host '[8] .cmd installer'
$payDir = Join-Path $Dev 'payload'
if (Test-Path $payDir) { Remove-Item $payDir -Recurse -Force }
New-Item -ItemType Directory -Force $payDir | Out-Null
Copy-Item "$Root\installer\install.ps1", "$Root\installer\uninstall.ps1", "$Root\installer\uninstall.cmd" $payDir
Set-Content "$payDir\VERSION" $Version -Encoding ascii
$payZip = Join-Path $Dev 'payload.zip'
if (Test-Path $payZip) { Remove-Item $payZip }
Add-Type -AssemblyName System.IO.Compression.FileSystem
[IO.Compression.ZipFile]::CreateFromDirectory($payDir, $payZip, 'Optimal', $false)
$za = [IO.Compression.ZipFile]::Open($payZip, 'Update')
try {
    Get-ChildItem $Stage -Recurse -File | ForEach-Object {
        $rel = 'UniVDL/' + $_.FullName.Substring($Stage.Length + 1).Replace('\', '/')
        [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($za, $_.FullName, $rel, 'Optimal') | Out-Null
    }
} finally { $za.Dispose() }

$stub = (Get-Content "$Root\installer\setup-stub.cmd" -Raw) -replace "`r?`n", "`r`n"
$len  = [Text.Encoding]::ASCII.GetByteCount($stub)        # offset field has fixed width
$stub = $stub.Replace('OFFSET=0000000000', ('OFFSET={0:D10}' -f $len))
$cmdOut = Join-Path $Out "UniVDL-Setup-$Version.cmd"
$fs = [IO.File]::Create($cmdOut)
try {
    $b = [Text.Encoding]::ASCII.GetBytes($stub); $fs.Write($b, 0, $b.Length)
    $pz = [IO.File]::OpenRead($payZip); $pz.CopyTo($fs); $pz.Close()
} finally { $fs.Close() }
Write-Host "  -> $cmdOut"

if ($NoExe) { exit 0 }

# 9. Inno Setup .exe installer (portable Inno Setup inside $Dev)
$iscc = Join-Path $Dev 'innosetup\ISCC.exe'
if (-not (Test-Path $iscc)) {
    Write-Host '[9] Inno Setup'
    $is = Join-Path $Dev 'innosetup-setup.exe'
    Get-File 'https://github.com/jrsoftware/issrc/releases/download/is-7_1_1/innosetup-7.1.1-x64.exe' $is
    Start-Process $is -Wait -ArgumentList '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/CURRENTUSER',
        '/PORTABLE=1', "/DIR=`"$Dev\innosetup`""
    Remove-Item $is
}
Write-Host '[9] .exe installer'
$isArgs = @("/DStageDir=$Stage", "/DAppVer=$Version", "/O$Out", '/Q')
if ($SignCmd) { $isArgs += @("/Smysign=$SignCmd `$f", '/DSign=1') }   # signs Setup.exe + uninstaller
& $iscc @isArgs "$Root\installer.iss"
if ($LASTEXITCODE) { throw 'ISCC failed' }
Write-Host "  -> $Out\UniVDL-Setup-$Version.exe"
