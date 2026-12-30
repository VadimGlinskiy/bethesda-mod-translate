<#
Safe atomic bundle upgrade and EXE-only rollback for bethesda-translate (CORE-07 / A07.12).
Never modifies user --work project directories.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$InstallDir,
    [string]$CandidateDir = "",
    [switch]$Rollback
)

$ErrorActionPreference = "Stop"
$expectedGame = "bethesda"
$exeName = "bethesda-translate.exe"
$installPath = [System.IO.Path]::GetFullPath($InstallDir)
$prevPath = "$installPath.prev"

function Get-Sha256Hex([string]$Path) {
    # Use .NET SHA256 directly so verification never breaks if Microsoft.PowerShell.Utility is absent.
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $fs = [System.IO.File]::OpenRead($Path)
    try {
        $bytes = $sha.ComputeHash($fs)
        return ([System.BitConverter]::ToString($bytes) -replace "-", "").ToLowerInvariant()
    } finally {
        $fs.Dispose()
        $sha.Dispose()
    }
}

function Test-BundleValid([string]$Dir) {
    if (-not (Test-Path -LiteralPath $Dir -PathType Container)) { return "Missing directory: $Dir" }
    $exe = Join-Path $Dir $exeName
    $manifest = Join-Path $Dir "version.json"
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { return "Missing $exeName in $Dir" }
    if (-not (Test-Path -LiteralPath $manifest -PathType Leaf)) { return "Missing version.json in $Dir" }
    try {
        $meta = Get-Content -Raw -Encoding UTF8 -LiteralPath $manifest | ConvertFrom-Json
    } catch {
        return "Invalid version.json in ${Dir}: $_"
    }
    if ([string]$meta.game -ne $expectedGame) {
        return "Game mismatch in ${Dir}: expected '$expectedGame', got '$($meta.game)'"
    }
    if ($meta.files) {
        foreach ($prop in $meta.files.PSObject.Properties) {
            $rel = $prop.Name
            $want = ([string]$prop.Value).ToLowerInvariant()
            $full = Join-Path $Dir ($rel -replace "/", "\")
            if (-not (Test-Path -LiteralPath $full -PathType Leaf)) {
                return "Missing bundle file '$rel' in $Dir"
            }
            $got = Get-Sha256Hex $full
            if ($got -ne $want) {
                return "SHA-256 mismatch for '$rel' in $Dir (expected=$want got=$got)"
            }
        }
    }
    return $null
}

$lockFile = Join-Path $installPath ".active_operation"
if (Test-Path -LiteralPath $lockFile) {
    throw "Active operation detected ($lockFile). Deferring bundle update."
}

if ($Rollback) {
    $err = Test-BundleValid $prevPath
    if ($err) { throw "Cannot rollback: $err" }
    $tmpOld = "$installPath.broken"
    if (Test-Path -LiteralPath $tmpOld) { Remove-Item -LiteralPath $tmpOld -Recurse -Force }
    if (Test-Path -LiteralPath $installPath) { Rename-Item -LiteralPath $installPath -NewName (Split-Path -Leaf $tmpOld) }
    Rename-Item -LiteralPath $prevPath -NewName (Split-Path -Leaf $installPath)
    if (Test-Path -LiteralPath $tmpOld) { Remove-Item -LiteralPath $tmpOld -Recurse -Force }
    Write-Output "Rolled back bundle to previous version at $installPath"
    exit 0
}

if (-not $CandidateDir) {
    throw "Pass -CandidateDir or -Rollback."
}
$candPath = [System.IO.Path]::GetFullPath($CandidateDir)
$candErr = Test-BundleValid $candPath
if ($candErr) {
    throw "Candidate verification failed (live version left untouched): $candErr"
}

if (Test-Path -LiteralPath $prevPath) {
    Remove-Item -LiteralPath $prevPath -Recurse -Force
}
if (Test-Path -LiteralPath $installPath) {
    Rename-Item -LiteralPath $installPath -NewName (Split-Path -Leaf $prevPath)
}

try {
    Copy-Item -LiteralPath $candPath -Destination $installPath -Recurse -Force
    $postErr = Test-BundleValid $installPath
    if ($postErr) { throw "Post-switch check failed: $postErr" }
} catch {
    if (Test-Path -LiteralPath $installPath) { Remove-Item -LiteralPath $installPath -Recurse -Force }
    if (Test-Path -LiteralPath $prevPath) { Rename-Item -LiteralPath $prevPath -NewName (Split-Path -Leaf $installPath) }
    throw
}

Write-Output "Upgraded bundle at $installPath"
