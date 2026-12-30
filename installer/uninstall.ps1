# 萬用影片下載器 解除安裝
param([switch]$Silent)
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Windows.Forms
$AppName = '萬用影片下載器'
$Target  = $PSScriptRoot

if (-not $Silent -and [Windows.Forms.MessageBox]::Show("確定要移除 $AppName 嗎？`n（會一併刪除已更新的工具與設定，下載的影片不受影響）",
        "$AppName 解除安裝", 'YesNo', 'Question') -ne 'Yes') { exit 1 }

Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($Target, 'OrdinalIgnoreCase') } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }

Remove-Item (Join-Path ([Environment]::GetFolderPath('Programs')) "$AppName.lnk") -Force
Remove-Item (Join-Path ([Environment]::GetFolderPath('Desktop')) "$AppName.lnk") -Force
Remove-Item 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\UniVDL' -Recurse -Force
Remove-Item (Join-Path $env:LOCALAPPDATA 'UniVDL') -Recurse -Force

# 安裝目錄本身在本腳本結束後才刪除
Start-Process cmd.exe -WindowStyle Hidden -ArgumentList '/c', "timeout /t 2 /nobreak >nul & rmdir /s /q `"$Target`""
if (-not $Silent) { [Windows.Forms.MessageBox]::Show("$AppName 已移除。", "$AppName 解除安裝", 'OK', 'Information') | Out-Null }
