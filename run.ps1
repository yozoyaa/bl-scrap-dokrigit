<#
.SYNOPSIS
    One-command launcher for Student Document Downloader.
.EXAMPLE
    .\run.ps1 -DryRun
    .\run.ps1 -BaseUrl "https://budiluhur-python-uas.xyz/dokrigit" -MaxReg 100 -CheckOnly
    .\run.ps1 -BaseUrl "https://budiluhur-python-uas.xyz/dokrigit" -MaxReg 2000 -Clean
#>
[CmdletBinding()]
param(
    [string]$BaseUrl,
    [int]$MaxReg,
    [int]$RegStart,
    [string]$Years,
    [string]$Faculties,
    [string]$Programs,
    [string]$Degrees,
    [string]$Extensions,
    [string]$UrlTemplate,
    [ValidateSet("auto", "manifest", "extension_fallback")]
    [string]$Mode,
    [ValidateSet("allowlist", "range")]
    [string]$ScanMode,
    [ValidateSet("async", "sync")]
    [string]$Engine,
    [int]$Workers,
    [string]$OutputDir,
    [int]$StopAfterEmpty,
    [switch]$DryRun,
    [switch]$CheckOnly,
    [switch]$FastHead,
    [switch]$Overwrite,
    [switch]$NoVerifySsl,
    [switch]$Clean
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonExe = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$MainPy = Join-Path $ProjectRoot "main.py"

if (-not (Test-Path $PythonExe)) {
    Write-Error "Virtual environment python not found at '$PythonExe'. Create .venv and run pip install -r requirements.txt first."
    exit 1
}

if ($Clean) {
    $TargetDir = if ($OutputDir) { $OutputDir } else { Join-Path $ProjectRoot "downloads" }
    if (Test-Path $TargetDir) {
        Write-Host "Cleaning previous output directory: $TargetDir" -ForegroundColor Yellow
        Remove-Item -Recurse -Force $TargetDir
    }
}

$ArgsList = @($MainPy)

if ($BaseUrl) {
    if ($BaseUrl -notmatch "^https?://") {
        Write-Error "BaseUrl must include http:// or https:// (for example: https://budiluhur-python-uas.xyz/dokrigit)"
        exit 1
    }
    $Uri = [System.Uri]$BaseUrl
    $ArgsList += @("--base-url", $BaseUrl, "--allowed-hosts", $Uri.Host)
    if (-not $Mode -and $Uri.Host -notin @("127.0.0.1", "localhost")) {
        $ArgsList += @("--mode", "extension_fallback")
    }
}

if ($Mode) { $ArgsList += @("--mode", $Mode) }

if ($PSBoundParameters.ContainsKey("MaxReg")) {
    if (-not $ScanMode) {
        $ArgsList += @("--scan-mode", "range")
    }
    $ArgsList += @("--max-reg", "$MaxReg")
}
if ($ScanMode) { $ArgsList += @("--scan-mode", $ScanMode) }
if ($Engine) { $ArgsList += @("--engine", $Engine) }
if ($PSBoundParameters.ContainsKey("RegStart")) { $ArgsList += @("--reg-start", "$RegStart") }
if ($Years) { $ArgsList += @("--years", $Years) }
if ($Faculties) { $ArgsList += @("--faculties", $Faculties) }
if ($Programs) { $ArgsList += @("--programs", $Programs) }
if ($Degrees) { $ArgsList += @("--degrees", $Degrees) }
if ($Extensions) { $ArgsList += @("--extensions", $Extensions) }
if ($UrlTemplate) { $ArgsList += @("--url-template", $UrlTemplate) }
if ($PSBoundParameters.ContainsKey("Workers")) { $ArgsList += @("--workers", "$Workers") }
if ($OutputDir) { $ArgsList += @("--output-dir", $OutputDir) }
if ($PSBoundParameters.ContainsKey("StopAfterEmpty")) { $ArgsList += @("--stop-after-empty", "$StopAfterEmpty") }
if ($DryRun) { $ArgsList += "--dry-run" }
if ($CheckOnly) { $ArgsList += "--check-only" }
if ($FastHead) { $ArgsList += "--fast-head" }
if ($Overwrite) { $ArgsList += "--overwrite" }
if ($NoVerifySsl) { $ArgsList += "--no-verify-ssl" }

& $PythonExe @ArgsList
exit $LASTEXITCODE
