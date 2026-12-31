param(
    [switch]$Uninstall
)

$ErrorActionPreference = 'Stop'
$runValueName = 'FalconBroomLocalFolderHelper'
$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$installDirectory = Join-Path $env:LOCALAPPDATA 'Programs\FalconBroom Local Folder Helper'
$installedExecutable = Join-Path $installDirectory 'falconbroom-local-helper.exe'
$sourceExecutable = Join-Path $PSScriptRoot 'falconbroom-local-helper.exe'

if ($Uninstall) {
    Remove-ItemProperty -Path $runKey -Name $runValueName -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $installedExecutable -PathType Leaf) {
        Remove-Item -LiteralPath $installedExecutable
    }
    Write-Output 'FalconBroom local helper will no longer start at sign-in.'
    Write-Output "Before uninstalling, revoke the helper in FalconBroom’s local-folder settings."
    return
}

if (-not (Test-Path -LiteralPath $sourceExecutable -PathType Leaf)) {
    throw "Helper executable not found: $sourceExecutable. Download the Windows helper release first."
}

New-Item -ItemType Directory -Path $installDirectory -Force | Out-Null
Copy-Item -LiteralPath $sourceExecutable -Destination $installedExecutable -Force
$quotedExecutable = '"' + $installedExecutable + '"'
New-ItemProperty -Path $runKey -Name $runValueName -Value $quotedExecutable -PropertyType String -Force | Out-Null
Start-Process -FilePath $installedExecutable
Write-Output 'FalconBroom local helper is installed and will start at Windows sign-in.'
Write-Output 'Return to FalconBroom in Chrome to pair it and choose monitored folders.'
