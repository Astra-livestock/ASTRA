# -----------------------------------------------------------------------------
# Stereolabs ZED SDK installer (Windows).
#
# IMPORTANT:
#   - ZED SDK is proprietary software by Stereolabs. License:
#     https://www.stereolabs.com/developers/license
#   - Requires NVIDIA GPU and CUDA Toolkit (12 or 13).
#   - pyzed.sl is NOT on PyPI - it is installed by get_python_api.py
#     from the SDK install directory after the SDK is installed.
#
# What the script does:
#   1. Checks that nvidia-smi is on PATH.
#   2. Downloads the ZED SDK .exe installer from the Stereolabs server.
#   3. Runs the .exe (Administrator rights required, interactive).
#   4. Runs get_python_api.py from %ProgramFiles%\Stereolabs\ZED SDK\.
#   5. Verifies that pyzed.sl can be imported.
#
# Usage:
#   pwsh -File scripts\install_zed_sdk.ps1
#   pwsh -File scripts\install_zed_sdk.ps1 -ZedVersion 5.3.0 -CudaVersion 12
#
# ASCII-only on purpose: Windows PowerShell 5.1 reads .ps1 in ANSI/cp1251
# by default on RU Windows. Any Cyrillic / em-dash / "smart quotes" here
# would break the parser before the script runs.
# -----------------------------------------------------------------------------
[CmdletBinding()]
param(
    [string]$ZedVersion = "5.3.0",
    [string]$CudaVersion = "12",
    [string]$Python = "python",
    [string]$DownloadDir = "$env:TEMP\farmiq-zed",
    [switch]$SkipDownload,
    [switch]$NoGpuOk,
    [switch]$Force
)

$ErrorActionPreference = "Stop"

function Write-Step($msg) {
    Write-Host "[install_zed] $msg" -ForegroundColor Cyan
}
function Write-Err($msg) {
    Write-Host "[install_zed][ERROR] $msg" -ForegroundColor Red
}
function Write-Warn2($msg) {
    # Was missing -> caused "term Write-Warn2 not recognized" when UAC declined.
    Write-Host "[install_zed][WARN] $msg" -ForegroundColor Yellow
}
function Write-Skip($msg) {
    Write-Host "[install_zed][skip] $msg" -ForegroundColor Green
}

# Same rationale as in install_realsense_sdk.ps1: native exes write to stderr,
# under EAP=Stop that becomes a fatal NativeCommandError. We check $LASTEXITCODE
# manually after each native call instead.
$ErrorActionPreference = "Continue"

# Resumable / retrying downloader (~200 MB SDK installer + can be flaky).
function Invoke-RetryDownload($Url, $OutFile, $Attempts = 3) {
    for ($i = 1; $i -le $Attempts; $i++) {
        try {
            Write-Step ("Download attempt {0}/{1}: {2}" -f $i, $Attempts, $Url)
            if (Get-Command Start-BitsTransfer -ErrorAction SilentlyContinue) {
                Start-BitsTransfer -Source $Url -Destination $OutFile -ErrorAction Stop
            } else {
                Invoke-WebRequest -Uri $Url -OutFile $OutFile -UseBasicParsing -ErrorAction Stop
            }
            if ((Test-Path $OutFile) -and ((Get-Item $OutFile).Length -gt 10MB)) {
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

# Find ZED SDK install dir on disk (any version under Stereolabs).
# Returns the path to the SDK root (containing get_python_api.py) or $null.
function Find-ZedSdkRoot {
    $bases = @(
        (Join-Path $env:ProgramFiles "Stereolabs"),
        (Join-Path ${env:ProgramFiles(x86)} "Stereolabs")
    ) | Where-Object { $_ } | Sort-Object -Unique
    foreach ($base in $bases) {
        if (-not (Test-Path $base)) { continue }
        # ZED SDK installs as <base>\ZED SDK\, <base>\ZED SDK 5\, <base>\ZED SDK 5.3\, etc.
        $candidates = Get-ChildItem -Path $base -Directory -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -like 'ZED SDK*' } |
            Sort-Object Name -Descending
        foreach ($c in $candidates) {
            $py = Join-Path $c.FullName "get_python_api.py"
            if (Test-Path $py) { return $c.FullName }
        }
    }
    return $null
}

# --- Pre-check 1: is pyzed.sl already installed and working? ---
& $Python -c "import pyzed.sl as sl; print(sl.Camera.get_sdk_version())" 2>$null | Out-Null
if ($LASTEXITCODE -eq 0 -and -not $Force) {
    $haveVer = & $Python -c "import pyzed.sl as sl; print(sl.Camera.get_sdk_version())" 2>$null
    Write-Skip ("pyzed.sl already importable (ZED SDK {0}). Use -Force to reinstall." -f $haveVer.Trim())
    Write-Step "Skipping system installer + get_python_api. Will only verify."
    $check = @"
import pyzed.sl as sl
print('ZED SDK Python OK.')
print(f'SDK version: {sl.Camera.get_sdk_version()}')
devs = sl.Camera.get_device_list()
print(f'Connected devices: {len(devs)}')
for d in devs:
    print(f'  - SN {d.serial_number} model {d.camera_model}')
"@
    & $Python -c $check
    exit $LASTEXITCODE
}

# --- Pre-check 2: SDK installed system-wide but pyzed not in Python? ---
$existingSdk = Find-ZedSdkRoot
if ($existingSdk -and -not $Force) {
    Write-Skip ("ZED SDK is already installed at: {0}" -f $existingSdk)
    Write-Step "Will only install the pyzed Python wrapper from there..."
    $tool = Join-Path $existingSdk "get_python_api.py"
    & $Python $tool
    $pyRc = $LASTEXITCODE
    if ($pyRc -ne 0) {
        Write-Err "get_python_api.py exited with code $pyRc."
        Write-Err "Manual: cd `"$existingSdk`"  ;  python get_python_api.py"
        exit $pyRc
    }
    # Verify
    & $Python -c "import pyzed.sl as sl; print('pyzed.sl OK, SDK', sl.Camera.get_sdk_version())"
    exit $LASTEXITCODE
}

# --- Step 1: check NVIDIA driver ---
$nvidiaSmi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if (-not $nvidiaSmi) {
    Write-Err "nvidia-smi not found. ZED SDK requires an NVIDIA GPU + driver."
    Write-Err "Install the driver: https://www.nvidia.com/Download/index.aspx"
    if (-not $NoGpuOk) {
        throw "Aborting: no GPU/driver. Re-run with -NoGpuOk to skip this check."
    }
}
Write-Step "GPU OK."

# --- Step 2: download installer ---
if (-not (Test-Path $DownloadDir)) {
    New-Item -ItemType Directory -Path $DownloadDir | Out-Null
}
$installerName = "ZED_SDK_Windows_cuda${CudaVersion}_v${ZedVersion}.exe"
$installerPath = Join-Path $DownloadDir $installerName

if ((Test-Path $installerPath) -and (-not $Force) -and ((Get-Item $installerPath).Length -gt 50MB)) {
    Write-Step "Installer cached: $installerPath  (pass -Force to re-download)."
} elseif ($SkipDownload) {
    Write-Step "SkipDownload=true -> expecting a pre-downloaded file at $installerPath"
    if (-not (Test-Path $installerPath)) {
        throw "Not found: $installerPath. Download manually: https://www.stereolabs.com/developers/release/"
    }
} else {
    if (Test-Path $installerPath) {
        Remove-Item $installerPath -Force
        Write-Step "Removed stale cached installer (too small)."
    }
    $major = $ZedVersion.Substring(0, $ZedVersion.LastIndexOf('.'))
    $url = "https://download.stereolabs.com/zedsdk/$major/cu$CudaVersion/win"
    Write-Step "Downloading ZED SDK $ZedVersion (CUDA $CudaVersion)..."
    $ok = Invoke-RetryDownload -Url $url -OutFile $installerPath -Attempts 3
    if (-not $ok) {
        Write-Err "All 3 download attempts failed."
        Write-Err "Manual fallback:"
        Write-Err "  1) Open in browser: https://www.stereolabs.com/developers/release/"
        Write-Err "  2) Download ZED SDK $ZedVersion for Windows CUDA $CudaVersion"
        Write-Err "  3) Save to: $installerPath"
        Write-Err "  4) Re-run with -SkipDownload (script will use the cached file)."
        exit 1
    }
}

# --- Step 3: run installer ---
Write-Step "Launching installer (Administrator rights + interactive EULA required)."
Write-Step ""
Write-Step "    >>> ACTION REQUIRED <<<"
Write-Step "    1. A Stereolabs GUI installer will open in a new window."
Write-Step "    2. Accept the EULA when prompted."
Write-Step "    3. Pick 'Developer Package' (default is fine)."
Write-Step "    4. Click 'Install' and wait for it to finish."
Write-Step "    5. Close the installer. This script will resume automatically."
Write-Step ""

# Start-Process -Verb RunAs requests UAC elevation if the current shell is not
# already admin. Without elevation the ZED installer can run but writes only
# to user-local paths -- get_python_api.py ends up somewhere we don't search.
try {
    Start-Process -FilePath $installerPath -Verb RunAs -Wait
} catch {
    # If user declined UAC, fall back to non-elevated run (silent fail if SDK
    # cannot write to Program Files).
    Write-Warn2 "UAC declined or unavailable; trying without elevation..."
    Start-Process -FilePath $installerPath -Wait
}

# --- Step 4: pyzed via get_python_api.py ---
# Use the same robust finder as the pre-check. Looks in any
# %ProgramFiles%\Stereolabs\ZED SDK*\ subfolder (any version).
$sdkRoot = Find-ZedSdkRoot
$tool = if ($sdkRoot) { Join-Path $sdkRoot "get_python_api.py" } else { $null }
if (-not $tool -or -not (Test-Path $tool)) {
    Write-Err ""
    Write-Err "get_python_api.py not found after installer finished."
    Write-Err "This usually means one of:"
    Write-Err "  (a) You closed the installer without completing it (EULA declined)."
    Write-Err "  (b) SDK installed to a non-standard path (custom Install Location)."
    Write-Err "  (c) UAC denied -- installer wrote to a user-local location."
    Write-Err ""
    Write-Err "Manual fix:"
    Write-Err "  1. Open the ZED SDK install dir (default %ProgramFiles%\Stereolabs\ZED SDK\)."
    Write-Err "  2. Find get_python_api.py in that folder."
    Write-Err "  3. Run:  cd <that path>  ;  python get_python_api.py"
    Write-Err ""
    throw "Install aborted."
}
Write-Step "Found SDK at: $sdkRoot"
Write-Step "Running $tool ..."
& $Python $tool
if ($LASTEXITCODE -ne 0) {
    Write-Err "get_python_api.py exited with an error."
    throw "pyzed install failed."
}

# --- Step 5: verify ---
Write-Step "Verifying..."
$check = @"
import pyzed.sl as sl
print('ZED SDK Python OK.')
print(f'SDK version: {sl.Camera.get_sdk_version()}')
devs = sl.Camera.get_device_list()
print(f'Connected devices: {len(devs)}')
for d in devs:
    print(f'  - SN {d.serial_number} model {d.camera_model}')
"@
& $Python -c $check
if ($LASTEXITCODE -ne 0) {
    Write-Err "pyzed.sl import failed. Restart PowerShell and try again."
    throw "Verification failed."
}

Write-Step "Done."
Write-Step "Next step: start camera-agent with USB access to the camera."
