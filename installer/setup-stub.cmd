@echo off
rem UniVDL self-extracting installer. The installer payload (zip) is appended after this script.
setlocal
title UniVDL Setup
set "SELF=%~f0"
set "OFFSET=0000000000"
set "TMPD=%TEMP%\UniVDL-setup-%RANDOM%%RANDOM%"
echo Extracting installer files, please wait...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; New-Item -ItemType Directory -Force $env:TMPD | Out-Null; $z = Join-Path $env:TMPD 'p.zip'; $i = [IO.File]::OpenRead($env:SELF); $null = $i.Seek([long]$env:OFFSET, 0); $o = [IO.File]::Create($z); $i.CopyTo($o); $o.Close(); $i.Close(); Add-Type -AssemblyName System.IO.Compression.FileSystem; [IO.Compression.ZipFile]::ExtractToDirectory($z, (Join-Path $env:TMPD 'p')); Remove-Item $z"
if errorlevel 1 goto fail
powershell -NoProfile -ExecutionPolicy Bypass -File "%TMPD%\p\install.ps1" -Source "%TMPD%\p" %*
set "RC=%ERRORLEVEL%"
rmdir /s /q "%TMPD%" 2>nul
exit /b %RC%
:fail
echo Extraction failed.
rmdir /s /q "%TMPD%" 2>nul
pause
exit /b 1
