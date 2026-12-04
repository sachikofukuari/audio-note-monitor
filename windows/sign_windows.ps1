<#
.SYNOPSIS
    Authenticode code-signing helper for Audio Note Monitor V2 Windows binaries.
    Supports:
      1) Microsoft Trusted Signing (Azure Artifact Signing) via SignTool.exe + Azure.CodeSigning.Dlib.dll
      2) Standard .pfx / .p12 code-signing certificate via SignTool.exe
.EXAMPLE
    .\windows\sign_windows.ps1 -MetadataJson .\trusted_signing.json
.EXAMPLE
    .\windows\sign_windows.ps1 -PfxPath C:\certs\codesign.pfx -PfxPassword $env:ANM2_PFX_PASS
#>
param(
    [string]$MetadataJson = $env:ANM2_TRUSTED_SIGNING_JSON,
    [string]$DlibPath = $env:ANM2_TRUSTED_SIGNING_DLIB,
    [string]$PfxPath = $env:ANM2_CODESIGN_PFX,
    [string]$PfxPassword = $env:ANM2_CODESIGN_PASS,
    [string]$TimestampUrl = "http://timestamp.acs.microsoft.com",
    [string]$PfxTimestampUrl = "http://timestamp.digicert.com"
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = (Resolve-Path (Join-Path $ScriptDir "..")).Path

$Targets = @(
    (Join-Path $RootDir "windows\Audio Note Monitor.exe"),
    (Join-Path $RootDir "dist\Audio-Note-Monitor-Windows\Audio Note Monitor.exe"),
    (Join-Path $RootDir "dist\Audio-Note-Monitor-Windows-Setup.exe")
) | Where-Object { Test-Path $_ }

if ($Targets.Count -eq 0) {
    throw "No target .exe files found to sign under windows\ or dist\."
}

$SignTool = $null
$Cmd = Get-Command signtool.exe -ErrorAction SilentlyContinue
if ($Cmd) {
    $SignTool = $Cmd.Source
} else {
    $Kits = Get-ChildItem "C:\Program Files (x86)\Windows Kits\10\bin\*\x64\signtool.exe" -ErrorAction SilentlyContinue |
            Sort-Object FullName -Descending | Select-Object -First 1
    if ($Kits) { $SignTool = $Kits.FullName }
}
if (-not $SignTool) {
    throw "signtool.exe not found. Install the Windows 10/11 SDK Signing Tools."
}

if ($MetadataJson -and (Test-Path $MetadataJson)) {
    if (-not $DlibPath) {
        $FoundDlib = Get-ChildItem "$env:USERPROFILE\.nuget\packages\microsoft.trusted.signing.client\*\bin\x64\Azure.CodeSigning.Dlib.dll" -ErrorAction SilentlyContinue |
                     Sort-Object FullName -Descending | Select-Object -First 1
        if ($FoundDlib) { $DlibPath = $FoundDlib.FullName }
    }
    if (-not ($DlibPath -and (Test-Path $DlibPath))) {
        throw "Azure.CodeSigning.Dlib.dll not found. Install Microsoft.Trusted.Signing.Client NuGet package or pass -DlibPath."
    }
    Write-Host "Signing $($Targets.Count) executable(s) with Microsoft Trusted Signing..." -ForegroundColor Cyan
    foreach ($Exe in $Targets) {
        & $SignTool sign /v /fd SHA256 /tr $TimestampUrl /td SHA256 /dlib $DlibPath /dmdf $MetadataJson $Exe
        if ($LASTEXITCODE -ne 0) { throw "signtool failed for $Exe" }
        & $SignTool verify /pa /v $Exe | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "signtool verify failed for $Exe" }
        Write-Host "[SIGNED] $Exe" -ForegroundColor Green
    }
    exit 0
}

if ($PfxPath -and (Test-Path $PfxPath)) {
    Write-Host "Signing $($Targets.Count) executable(s) with PFX certificate..." -ForegroundColor Cyan
    foreach ($Exe in $Targets) {
        $Args = @("sign", "/v", "/fd", "SHA256", "/tr", $PfxTimestampUrl, "/td", "SHA256", "/f", $PfxPath)
        if ($PfxPassword) {
            $Args += @("/p", $PfxPassword)
        }
        $Args += $Exe
        & $SignTool @Args
        if ($LASTEXITCODE -ne 0) { throw "signtool failed for $Exe" }
        & $SignTool verify /pa /v $Exe | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "signtool verify failed for $Exe" }
        Write-Host "[SIGNED] $Exe" -ForegroundColor Green
    }
    exit 0
}

throw "Provide -MetadataJson (Microsoft Trusted Signing) or -PfxPath (.pfx code-signing certificate)."
