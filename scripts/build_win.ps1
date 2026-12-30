<#
.SYNOPSIS
    Builds BloodGain for Windows x86-64 and installs it as a VST3 bundle.
.PARAMETER NoInstall
    Build the bundle under build\ only.
.PARAMETER VST3Dir
    Install into this folder instead of the standard VST3 locations.
#>
[CmdletBinding()]
param(
    [switch]$NoInstall,
    [string]$VST3Dir
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$name = 'BloodGain'
$build = Join-Path $root 'build'

# 1. MSVC environment (lld-link needs the CRT and Windows SDK library paths).
if (-not $env:VCToolsInstallDir) {
    $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    if (-not (Test-Path $vswhere)) { throw 'Visual Studio Build Tools (C++ workload) not found.' }
    $vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if (-not $vs) { throw 'No Visual Studio installation with the x64 C++ tools.' }
    $vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
    cmd /c "`"$vcvars`" >nul 2>nul && set" | ForEach-Object {
        if ($_ -match '^([^=]+)=(.*)$') { Set-Item "env:$($matches[1])" $matches[2] }
    }
}
if (-not $env:BLOOD_CC) {
    $clang = Join-Path $env:ProgramFiles 'LLVM\bin\clang.exe'
    if (Test-Path $clang) { $env:BLOOD_CC = $clang }
}

# 2. Compile the DLL.
New-Item -ItemType Directory -Force $build | Out-Null
$dll = Join-Path $build "$name.dll"
Push-Location $root
try {
    blood pkg fetch
    if ($LASTEXITCODE -ne 0) { throw "blood pkg fetch failed ($LASTEXITCODE)" }
    blood build blood_gain --emit cdylib --release -o $dll
    if ($LASTEXITCODE -ne 0) { throw "blood build failed ($LASTEXITCODE)" }
} finally {
    Pop-Location
}

# 3. Assemble the bundle: <name>.vst3\Contents\x86_64-win\<name>.vst3
function New-Bundle([string]$parent) {
    $bin = Join-Path $parent "$name.vst3\Contents\x86_64-win"
    New-Item -ItemType Directory -Force $bin | Out-Null
    $target = Join-Path $bin "$name.vst3"
    Copy-Item $dll $target -Force
    return $target
}

$staged = New-Bundle $build
Write-Host "Bundle: $staged"
if ($NoInstall) { return }

if ($VST3Dir) {
    Write-Host "Installed: $(New-Bundle $VST3Dir)"
    return
}

$system = Join-Path $env:CommonProgramFiles 'VST3'
$user = Join-Path $env:LOCALAPPDATA 'Programs\Common\VST3'
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
try {
    $installed = New-Bundle $(if ($admin) { $system } else { $user })
} catch [System.IO.IOException] {
    throw "Could not overwrite the installed plugin. Close any DAW that has $name loaded, then run again."
}
Write-Host "Installed: $installed"
if ($admin) {
    # Avoid two copies of the same plugin if an earlier non-admin run installed one.
    $stale = Join-Path $user "$name.vst3"
    if (Test-Path $stale) { Remove-Item $stale -Recurse -Force }
} else {
    Write-Warning "FL Studio does not scan $user by default. Run this script as Administrator to install into $system, or add that folder under Options > Manage plugins > Plugin search paths."
}
