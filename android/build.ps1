# 建置 VidNom。Android 工具不支援中文路徑，因此先鏡射到純英文路徑再編譯。
# 用法：.\build.ps1 [gradle 工作…]，預設 :core:testDebugUnitTest :app:assembleRelease
param([Parameter(ValueFromRemainingArguments)][string[]]$Tasks = @(':core:testDebugUnitTest', ':app:assembleRelease'))
$ErrorActionPreference = 'Stop'
$tools = "$env:USERPROFILE\.univdl-build\android-tools"
$mirror = "$env:USERPROFILE\.univdl-build\vidnom-src"
$env:JAVA_HOME = (Get-ChildItem $tools -Directory -Filter 'jdk-21*' | Select-Object -First 1).FullName
$env:ANDROID_HOME = "$tools\sdk"
$gradle = (Get-ChildItem $tools -Directory -Filter 'gradle-*' | Select-Object -First 1).FullName + '\bin\gradle.bat'
robocopy $PSScriptRoot "$mirror\android" /MIR /XD build .gradle .kotlin art /XF *.apk /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "鏡射失敗（robocopy $LASTEXITCODE）" }
robocopy "$PSScriptRoot\..\ytbatch\sites" "$mirror\ytbatch\sites" rules.json /NFL /NDL /NJH /NJS /NP | Out-Null
Push-Location "$mirror\android"
try { & $gradle --console=plain @Tasks; $code = $LASTEXITCODE } finally { Pop-Location }
exit $code
