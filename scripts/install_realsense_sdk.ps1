# -----------------------------------------------------------------------------
# Intel RealSense SDK installer (Windows).
#
# What it does:
#   1. Downloads the official Intel RealSense system installer (.exe)
#      from github.com/IntelRealSense/librealsense/releases - includes the
#      driver, viewer and dev libraries.
#   2. Installs pyrealsense2 via pip (wheel from PyPI).
#   3. Verifies that Python can see the SDK.
#
# License: Apache 2.0
#   https://github.com/IntelRealSense/librealsense/blob/master/LICENSE
#
# Requirements:
#   - Windows 10 build 17763+ or Windows 11.
#   - Python 3.10+ on PATH (or pass -Python <path>).
#   - Administrator rights for the .exe installer.
#
# Usage:
#   pwsh -File scripts\install_realsense_sdk.ps1
#   pwsh -File scripts\install_realsense_sdk.ps1 -SkipSystemInstall  # pip only
#
# ASCII-only on purpose: Windows PowerShell 5.1 reads .ps1 in ANSI/cp1251
# by default on RU Windows. Any Cyrillic / em-dash / "smart quotes" here
# would break the parser before the script even runs.
# -----------------------------------------------------------------------------
[CmdletBinding()]
param(
    [string]$Python = "python",
    [string]$PyRealsenseVersion = "2.58.1.10581",
    [string]$LibrealsenseVersion = "2.58.1",
    # Exact GitHub release asset name. Pinned in full because Intel's filename
    # embeds an unpredictable build number (e.g. 10581) and dropped the old
    # "Intel." prefix, so it cannot be derived from $LibrealsenseVersion alone.
    [string]$LibrealsenseInstaller = "RealSense.SDK-WIN10-2.58.1.10581.exe",
    [switch]$SkipSystemInstall,
    [switch]$Force
)

$ErrorActionPreference = "Stop"

function Write-Step($msg) {
    Write-Host "[install_realsense] $msg" -ForegroundColor Cyan
}
function Write-Err($msg) {
    Write-Host "[install_realsense][ERROR] $msg" -ForegroundColor Red
}
function Write-Warn2($msg) {
    # Was missing -> caused "term Write-Warn2 not recognized" when UAC declined.
    Write-Host "[install_realsense][WARN] $msg" -ForegroundColor Yellow
}
function Write-Skip($msg) {
    Write-Host "[install_realsense][skip] $msg" -ForegroundColor Green
}

# Switch EAP to Continue for the rest of the script. We launch python.exe,
# pip, native installers etc. which write to stderr (e.g. import traceback
# when pyrealsense2 is not yet installed). Under EAP=Stop every stderr line
# becomes a terminating NativeCommandError and the script dies before our
# manual $LASTEXITCODE check. We rely on explicit exit-code checks instead.
$ErrorActionPreference = "Continue"

# Resumable / retrying downloader for the ~200 MB SDK installer.
# Intel github releases drop the connection mid-stream more often than not;
# we retry up to 3 times and use BITS where available (it auto-resumes from
# the partial file).
function Invoke-RetryDownload($Url, $OutFile, $Attempts = 3) {
    for ($i = 1; $i -le $Attempts; $i++) {
        try {
            Write-Step ("Download attempt {0}/{1}: {2}" -f $i, $Attempts, $Url)
            # BITS is more robust for big files (resumable, retries on transient
            # connection drops). Fall back to Invoke-WebRequest if BITS is not
            # available (e.g. Windows Sandbox or some Server SKUs).
            if (Get-Command Start-BitsTransfer -ErrorAction SilentlyContinue) {
                Start-BitsTransfer -Source $Url -Destination $OutFile -ErrorAction Stop
            } else {
                Invoke-WebRequest -Uri $Url -OutFile $OutFile -UseBasicParsing -ErrorAction Stop
            }
            # Smoke: file exists and not zero size
            if ((Test-Path $OutFile) -and ((Get-Item $OutFile).Length -gt 1MB)) {
                Write-Step ("Downloaded {0} MB" -f [math]::Round((Get-Item $OutFile).Length / 1MB, 1))
                return $true
            }
            throw "downloaded file too small"
        } catch {
            Write-Err ("Attempt {0} failed: {1}" -f $i, $_.Exception.Message)
            if ($i -lt $Attempts) {
                $wait = 5 * $i
                Write-Step ("Retrying in {0} sec..." -f $wait)
                Start-Sleep -Seconds $wait
            }
        }
    }
    return $false
}

# --- Pre-check: is pyrealsense2 already installed at the right version? ---
$alreadyInstalled = $false
& $Python -c "import pyrealsense2 as rs; print(rs.__version__)" 2>$null | Out-Null
if ($LASTEXITCODE -eq 0 -and -not $Force) {
    $alreadyInstalled = $true
    $haveVer = & $Python -c "import pyrealsense2 as rs; print(rs.__version__)" 2>$null
    Write-Skip ("pyrealsense2 already importable (version {0}). Use -Force to reinstall." -f $haveVer.Trim())
    Write-Step "Will only verify camera visibility..."
    $SkipSystemInstall = $true
}

# --- Step 1: System SDK installer ---
if (-not $SkipSystemInstall) {
    $installerUrl = "https://github.com/IntelRealSense/librealsense/releases/download/v$LibrealsenseVersion/$LibrealsenseInstaller"
    $tempDir = Join-Path $env:TEMP "farmiq-realsense-installer"
    if (-not (Test-Path $tempDir)) { New-Item -ItemType Directory -Path $tempDir | Out-Null }
    $installerPath = Join-Path $tempDir $LibrealsenseInstaller

    # Cache check: if a previously-downloaded file exists and is at least 50 MB
    # (the real installer is ~200 MB; anything less is a truncated download).
    if ((Test-Path $installerPath) -and (-not $Force) -and ((Get-Item $installerPath).Length -gt 50MB)) {
        Write-Step "Installer cached: $installerPath  (pass -Force to re-download)."
    } else {
        if (Test-Path $installerPath) {
            Remove-Item $installerPath -Force
            Write-Step "Removed stale cached installer."
        }
        $ok = Invoke-RetryDownload -Url $installerUrl -OutFile $installerPath -Attempts 3
        if (-not $ok) {
            Write-Err "All 3 download attempts failed."
            Write-Err "Manual fallback:"
            Write-Err "  1) Open in browser: https://github.com/IntelRealSense/librealsense/releases"
            Write-Err "  2) Download $LibrealsenseInstaller"
            Write-Err "  3) Save to: $installerPath"
            Write-Err "  4) Re-run this script (it will detect the cached file and skip download)."
            exit 1
        }
    }

    Write-Step "Launching installer (Administrator rights required)."
    Write-Step ""
    Write-Step "    >>> ACTION REQUIRED <<<"
    Write-Step "    1. An Intel RealSense GUI installer will open in a new window."
    Write-Step "    2. Accept the license when prompted."
    Write-Step "    3. Pick: Developer Package + UVC Camera Driver (default is fine)."
    Write-Step "    4. Click 'Install' and wait for it to finish."
    Write-Step "    5. Close the installer. This script will resume automatically."
    Write-Step ""
    Write-Step "  File: $installerPath"
    # Request UAC elevation so the installer can write to Program Files and
    # register the UVC driver. Fall back to non-elevated run if UAC is denied.
    try {
        Start-Process -FilePath $installerPath -Verb RunAs -Wait
    } catch {
        Write-Warn2 "UAC declined or unavailable; trying without elevation..."
        Start-Process -FilePath $installerPath -Wait
    }
} else {
    Write-Step "Skipping system .exe installer (already installed or -SkipSystemInstall)."
}

# --- Step 2: pyrealsense2 wheel ---
if (-not $alreadyInstalled) {
    Write-Step "Installing pyrealsense2==$PyRealsenseVersion via pip..."
    & $Python -m pip install --upgrade "pyrealsense2==$PyRealsenseVersion"
    if ($LASTEXITCODE -ne 0) {
        Write-Err "pip install pyrealsense2 failed."
        exit 1
    }
} else {
    Write-Step "pyrealsense2 already installed - skipping pip step."
}

# --- Step 3: verify ---
Write-Step "Verifying pyrealsense2 import and camera visibility..."
$check = @"
import pyrealsense2 as rs
print(f"pyrealsense2 version: {rs.__version__}")
ctx = rs.context()
devs = ctx.query_devices()
print(f"Connected devices: {len(devs)}")
for d in devs:
    print(f"  - {d.get_info(rs.camera_info.name)} (S/N {d.get_info(rs.camera_info.serial_number)})")
"@
& $Python -c $check
if ($LASTEXITCODE -ne 0) {
    Write-Err "Python could not import pyrealsense2. Restart PowerShell and check PATH."
    exit 1
}

Write-Step "Done."
Write-Step "Next step: plug the D435/D435i/D455 camera into a USB 3.0 port."
Write-Step "Then start the backend: docker compose --profile camera-agent up -d camera-agent"
