[CmdletBinding()]
param(
    [string]$SkillsRoot,
    [string]$LauncherDir,
    [string]$StateRoot,
    [string]$Python,
    [switch]$DryRun,
    [switch]$Apply
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Continue"

function Test-NexusPython {
    param(
        [string]$Exe,
        [string[]]$PrefixArgs
    )
    if ([string]::IsNullOrWhiteSpace($Exe)) {
        return $false
    }
    if ($Exe -match '[\\/]WindowsApps[\\/]python(\d+)?\.exe$') {
        return $false
    }
    $prev = $ErrorActionPreference
    try {
        $ErrorActionPreference = "SilentlyContinue"
        if (@($PrefixArgs).Count -gt 0) {
            & $Exe @PrefixArgs -B -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" 1>$null 2>$null
        } else {
            & $Exe -B -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" 1>$null 2>$null
        }
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $prev
    }
}

function Resolve-NexusPython {
    param([string]$Explicit)

    $direct = @($Explicit, $env:NEXUS_INSTALL_PYTHON, $env:NEXUS_PYTHON)
    foreach ($cand in $direct) {
        if (-not [string]::IsNullOrWhiteSpace($cand)) {
            if (Test-NexusPython -Exe $cand -PrefixArgs @()) {
                return @{ Exe = $cand; Prefix = @() }
            }
        }
    }

    foreach ($cmd in @(Get-Command python -All -ErrorAction SilentlyContinue)) {
        if ($cmd.CommandType -eq "Application" -and $cmd.Source) {
            if (Test-NexusPython -Exe $cmd.Source -PrefixArgs @()) {
                return @{ Exe = $cmd.Source; Prefix = @() }
            }
        }
    }

    foreach ($cmd in @(Get-Command py -All -ErrorAction SilentlyContinue)) {
        if ($cmd.CommandType -eq "Application" -and $cmd.Source) {
            if (Test-NexusPython -Exe $cmd.Source -PrefixArgs @("-3")) {
                return @{ Exe = $cmd.Source; Prefix = @("-3") }
            }
        }
    }

    return $null
}

$installerPy = $null
$sourceRoot = $null
$srcCandidate = Join-Path $PSScriptRoot "autodispatch\installer.py"
$instCandidate = Join-Path $PSScriptRoot "runtime\autodispatch\installer.py"
if (Test-Path -LiteralPath $srcCandidate -PathType Leaf) {
    $installerPy = $srcCandidate
    $sourceRoot = $PSScriptRoot
} elseif (Test-Path -LiteralPath $instCandidate -PathType Leaf) {
    $installerPy = $instCandidate
    $sourceRoot = Split-Path -Parent $PSScriptRoot
} else {
    Write-Output '{"ok": false, "error": "INSTALLER_NOT_FOUND", "message": "autodispatch/installer.py not found relative to install.ps1"}'
    exit 1
}

$pyInfo = Resolve-NexusPython -Explicit $Python
if ($null -eq $pyInfo) {
    Write-Output '{"ok": false, "error": "PYTHON_NOT_FOUND", "message": "Python 3.10+ not found; pass -Python or set NEXUS_PYTHON"}'
    exit 1
}

$pyArgs = New-Object 'System.Collections.Generic.List[string]'
foreach ($p in @($pyInfo.Prefix)) {
    if (-not [string]::IsNullOrWhiteSpace($p)) {
        $pyArgs.Add($p)
    }
}
$pyArgs.Add("-B")
$pyArgs.Add($installerPy)
$pyArgs.Add("install")
$pyArgs.Add("--source-root")
$pyArgs.Add($sourceRoot)

if (-not [string]::IsNullOrWhiteSpace($SkillsRoot)) {
    $pyArgs.Add("--skills-root")
    $pyArgs.Add($SkillsRoot)
}
if (-not [string]::IsNullOrWhiteSpace($LauncherDir)) {
    $pyArgs.Add("--launcher-dir")
    $pyArgs.Add($LauncherDir)
}
if (-not [string]::IsNullOrWhiteSpace($StateRoot)) {
    $pyArgs.Add("--state-root")
    $pyArgs.Add($StateRoot)
}
if ($DryRun) {
    $pyArgs.Add("--dry-run")
}
if ($Apply) {
    $pyArgs.Add("--apply")
}

$prevUtf8 = $env:PYTHONUTF8
$prevIo = $env:PYTHONIOENCODING
$exitCode = 1
try {
    $env:PYTHONUTF8 = "1"
    $env:PYTHONIOENCODING = "utf-8"
    $argArray = $pyArgs.ToArray()
    & $pyInfo.Exe @argArray
    $exitCode = $LASTEXITCODE
} finally {
    if ($null -eq $prevUtf8) {
        Remove-Item Env:PYTHONUTF8 -ErrorAction SilentlyContinue
    } else {
        $env:PYTHONUTF8 = $prevUtf8
    }
    if ($null -eq $prevIo) {
        Remove-Item Env:PYTHONIOENCODING -ErrorAction SilentlyContinue
    } else {
        $env:PYTHONIOENCODING = $prevIo
    }
}

exit $exitCode
