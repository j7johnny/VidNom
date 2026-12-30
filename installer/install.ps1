# 萬用影片下載器 安裝程式（由 UniVDL-Setup.cmd 解壓後呼叫）
# 只寫入目前使用者的資料夾與 HKCU，不需要系統管理員權限。
param([Parameter(Mandatory)][string]$Source, [switch]$Silent, [switch]$NoLaunch)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms

$AppName = '萬用影片下載器'
$Target  = Join-Path $env:LOCALAPPDATA 'Programs\UniVDL'
$Payload = Join-Path $Source 'UniVDL'
$Version = (Get-Content (Join-Path $Source 'VERSION') -Raw).Trim()
$UninstKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\UniVDL'

function Ask($msg) {
    if ($Silent) { return $true }
    [Windows.Forms.MessageBox]::Show($msg, "$AppName 安裝程式", 'YesNo', 'Question') -eq 'Yes'
}

try {
    $msg = "要安裝 $AppName $Version 嗎？`n`n安裝位置：$Target`n（僅限目前使用者，不需系統管理員權限）"
    if (-not (Ask $msg)) { exit 1 }

    # 關閉執行中的舊版
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($Target, 'OrdinalIgnoreCase') } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

    Write-Host "正在安裝到 $Target ..."
    foreach ($d in 'python', 'app', 'lib', 'bin') {
        $p = Join-Path $Target $d
        if (Test-Path $p) { Remove-Item $p -Recurse -Force }
    }
    New-Item -ItemType Directory -Force $Target | Out-Null
    Copy-Item (Join-Path $Payload '*') $Target -Recurse -Force
    Copy-Item (Join-Path $Source 'uninstall.ps1'), (Join-Path $Source 'uninstall.cmd') $Target -Force

    # 捷徑：直接啟動官方簽章的 pythonw.exe
    $pyw  = Join-Path $Target 'python\pythonw.exe'
    $lnkArgs = '"' + (Join-Path $Target 'app\run.py') + '"'
    $icon = Join-Path $Target 'app\assets\icon.ico'
    $sh = New-Object -ComObject WScript.Shell
    function New-Lnk($path) {
        $l = $sh.CreateShortcut($path)
        $l.TargetPath = $pyw; $l.Arguments = $lnkArgs; $l.WorkingDirectory = $Target
        $l.IconLocation = "$icon,0"; $l.Description = $AppName
        $l.Save()
    }
    $startMenu = Join-Path ([Environment]::GetFolderPath('Programs')) "$AppName.lnk"
    New-Lnk $startMenu
    if (Ask '要在桌面建立捷徑嗎？') {
        New-Lnk (Join-Path ([Environment]::GetFolderPath('Desktop')) "$AppName.lnk")
    }

    # 「設定 → 應用程式」中的解除安裝項目
    $sizeKB = [int]((Get-ChildItem $Target -Recurse -File | Measure-Object Length -Sum).Sum / 1KB)
    New-Item $UninstKey -Force | Out-Null
    $props = @{
        DisplayName = $AppName; DisplayVersion = $Version; Publisher = '我覺得很簡單系列'
        DisplayIcon = $icon; InstallLocation = $Target
        UninstallString = '"' + (Join-Path $Target 'uninstall.cmd') + '"'
        NoModify = 1; NoRepair = 1; EstimatedSize = $sizeKB
    }
    foreach ($k in $props.Keys) {
        $type = if ($props[$k] -is [int]) { 'DWord' } else { 'String' }
        New-ItemProperty $UninstKey -Name $k -Value $props[$k] -PropertyType $type -Force | Out-Null
    }

    if (-not $NoLaunch -and (Ask "安裝完成！`n`n要立即啟動 $AppName 嗎？")) {
        Start-Process $pyw -ArgumentList $lnkArgs -WorkingDirectory $Target
    }
    exit 0
} catch {
    if (-not $Silent) { [Windows.Forms.MessageBox]::Show("安裝失敗：`n$($_.Exception.Message)", "$AppName 安裝程式", 'OK', 'Error') | Out-Null }; Write-Error $_
    exit 2
}
