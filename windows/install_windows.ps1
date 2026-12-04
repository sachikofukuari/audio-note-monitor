<#
.SYNOPSIS
    One-click Windows 10/11 Setup, Shortcut Installer & Optional Standalone EXE Builder
    for Audio Note Monitor V2.0 (Pastel Pink Liquid Glass Edition).
#>
param(
    [switch]$BuildExe,
    [switch]$NoLaunch,
    [switch]$SkipShortcuts
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = (Resolve-Path (Join-Path $ScriptDir "..")).Path
if (-not (Test-Path (Join-Path $RootDir "main.py"))) {
    $RootDir = $ScriptDir
}
Set-Location $RootDir

Write-Host "==========================================================" -ForegroundColor Magenta
Write-Host "  Audio Note Monitor V2.0 — Windows 10/11 Installer" -ForegroundColor Magenta
Write-Host "==========================================================" -ForegroundColor Magenta

function Refresh-SessionPath {
    $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $parts = @()
    if ($machinePath) { $parts += $machinePath }
    if ($userPath) { $parts += $userPath }
    if ($parts.Count -gt 0) {
        $env:PATH = ($parts -join ";")
    }
}

function Ensure-Command($Name, $WingetId) {
    Refresh-SessionPath
    if (Get-Command $Name -ErrorAction SilentlyContinue) {
        Write-Host "[OK] Found $Name" -ForegroundColor Green
        return
    }
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host "[..] Installing $Name via winget ($WingetId)..." -ForegroundColor Cyan
        winget install --id $WingetId -e --accept-package-agreements --accept-source-agreements
        Refresh-SessionPath
    } else {
        Write-Host "[!!] Optional tool '$Name' not found (install via 'winget install $WingetId')" -ForegroundColor Yellow
    }
}

# 1. Verify Python 3.11+
$PyCmd = $null
if (Get-Command py -ErrorAction SilentlyContinue) {
    $PyCmd = "py -3"
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $PyCmd = "python"
} else {
    Ensure-Command "python" "Python.Python.3.12"
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $PyCmd = "py -3"
    } elseif (Get-Command python -ErrorAction SilentlyContinue) {
        $PyCmd = "python"
    } else {
        throw "Python 3.11+ was not found on PATH. Install Python 3.12 from https://www.python.org/downloads/windows/ and re-run setup."
    }
}

# 2. Ensure FFmpeg & Deno JS runtime for yt-dlp clip cutting & YouTube challenges
Ensure-Command "ffmpeg" "Gyan.FFmpeg"
Ensure-Command "deno" "DenoLand.Deno"

# 3. Create isolated virtual environment (.venv)
$VenvDir = Join-Path $RootDir ".venv"
$VenvPy = Join-Path $VenvDir "Scripts\python.exe"
$VenvPyw = Join-Path $VenvDir "Scripts\pythonw.exe"

if (-not (Test-Path $VenvPy)) {
    Write-Host "[..] Creating virtual environment in $VenvDir ..." -ForegroundColor Cyan
    Invoke-Expression "$PyCmd -m venv `"$VenvDir`""
}

Write-Host "[..] Upgrading pip, wheel, and setuptools..." -ForegroundColor Cyan
& $VenvPy -m pip install --upgrade pip wheel setuptools

# 4. Auto-detect NVIDIA GPU for CUDA-accelerated CREPE pitch tracking
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    Write-Host "[GPU] NVIDIA GPU detected — installing CUDA-enabled PyTorch..." -ForegroundColor Green
    & $VenvPy -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu124
}

# 5. Install Windows requirements (including PyAudioWPatch WASAPI Loopback)
$ReqFile = Join-Path $RootDir "windows\requirements-windows.txt"
if (-not (Test-Path $ReqFile)) {
    $ReqFile = Join-Path $RootDir "requirements-windows.txt"
}
Write-Host "[..] Installing Audio Note Monitor V2 packages..." -ForegroundColor Cyan
& $VenvPy -m pip install -r $ReqFile

# 6. Ensure AppIcon.ico exists
$IconPath = Join-Path $RootDir "windows\AppIcon.ico"
$GenIco = Join-Path $RootDir "windows\generate_ico.py"
if ((-not (Test-Path $IconPath)) -and (Test-Path $GenIco)) {
    & $VenvPy $GenIco $IconPath
}

# 7. Optional Standalone PyInstaller .exe build
$WinLauncherExe = Join-Path $RootDir "Audio Note Monitor V2.exe"
if (Test-Path $WinLauncherExe) {
    $TargetExe = $WinLauncherExe
    $TargetArgs = ""
} else {
    $TargetExe = $VenvPyw
    $TargetArgs = "`"$(Join-Path $RootDir 'windows\AudioNoteMonitorV2.pyw')`""
}

if ($BuildExe) {
    Write-Host "[..] Building standalone Windows application (Audio Note Monitor V2.exe)..." -ForegroundColor Magenta
    $SpecPath = Join-Path $RootDir "windows\AudioNoteMonitorV2.spec"
    & $VenvPy -m PyInstaller --noconfirm --clean $SpecPath
    $BuiltExe = Join-Path $RootDir "dist\Audio Note Monitor V2\Audio Note Monitor V2.exe"
    if (Test-Path $BuiltExe) {
        Write-Host "[OK] Standalone EXE built: $BuiltExe" -ForegroundColor Green
        $TargetExe = $BuiltExe
        $TargetArgs = ""
    }
}

# 8. Create Desktop & Start Menu Shortcuts
if (-not $SkipShortcuts) {
    $WshShell = New-Object -ComObject WScript.Shell
    $ShortcutDirs = @(
        [Environment]::GetFolderPath("Desktop"),
        [Environment]::GetFolderPath("Programs")
    )
    foreach ($Dir in $ShortcutDirs) {
        if ($Dir -and (Test-Path $Dir)) {
            $LnkPath = Join-Path $Dir "Audio Note Monitor V2.lnk"
            $Shortcut = $WshShell.CreateShortcut($LnkPath)
            $Shortcut.TargetPath = $TargetExe
            if ($TargetArgs) {
                $Shortcut.Arguments = $TargetArgs
            }
            $Shortcut.WorkingDirectory = $RootDir
            if (Test-Path $IconPath) {
                $Shortcut.IconLocation = "$IconPath,0"
            }
            $Shortcut.Description = "Audio Note Monitor V2 — Vocal & Song Pitch Monitor"
            $Shortcut.Save()
            Write-Host "[OK] Created shortcut: $LnkPath" -ForegroundColor Green
        }
    }
}

Write-Host ""
Write-Host "Installation complete!" -ForegroundColor Green
if (-not $NoLaunch) {
    Write-Host "Launching Audio Note Monitor V2..." -ForegroundColor Magenta
    if ($TargetArgs) {
        Start-Process -FilePath $TargetExe -ArgumentList $TargetArgs -WorkingDirectory $RootDir
    } else {
        Start-Process -FilePath $TargetExe -WorkingDirectory $RootDir
    }
}
