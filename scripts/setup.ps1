[CmdletBinding()]
param(
    [switch]$Apply,
    [switch]$DryRun,
    [string]$SkillsRoot,
    [string]$LauncherDir,
    [string]$StateRoot,
    [string]$Python,
    [switch]$SkipInstall,
    [switch]$SkipReadmeSync,
    [switch]$InstallDevDeps,
    [switch]$RunChecks,
    [switch]$RequireProviders
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Continue"

$repoRoot = Split-Path -Parent $PSScriptRoot
$doApply = [bool]$Apply -and -not [bool]$DryRun
$modeLabel = if ($DryRun) { "dry-run" } elseif ($doApply) { "apply" } else { "plan" }

function Test-NexusPython310 {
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
        $global:LASTEXITCODE = 0
        if (@($PrefixArgs).Count -gt 0) {
            & $Exe @PrefixArgs -B -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 1>$null 2>$null
        } else {
            & $Exe -B -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 1>$null 2>$null
        }
        return ([int]$LASTEXITCODE -eq 0)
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
            if (Test-NexusPython310 -Exe $cand -PrefixArgs @()) {
                return @{ Exe = $cand; Prefix = @() }
            }
        }
    }

    foreach ($cmd in @(Get-Command python -All -ErrorAction SilentlyContinue)) {
        if ($cmd.CommandType -eq "Application" -and $cmd.Source) {
            if (Test-NexusPython310 -Exe $cmd.Source -PrefixArgs @()) {
                return @{ Exe = $cmd.Source; Prefix = @() }
            }
        }
    }

    foreach ($cmd in @(Get-Command py -All -ErrorAction SilentlyContinue)) {
        if ($cmd.CommandType -eq "Application" -and $cmd.Source) {
            if (Test-NexusPython310 -Exe $cmd.Source -PrefixArgs @("-3")) {
                return @{ Exe = $cmd.Source; Prefix = @("-3") }
            }
        }
    }

    return $null
}

function Invoke-PythonCapture {
    param(
        [hashtable]$PyInfo,
        [string[]]$Arguments
    )
    $allArgs = New-Object 'System.Collections.Generic.List[string]'
    foreach ($p in @($PyInfo.Prefix)) {
        if (-not [string]::IsNullOrWhiteSpace($p)) {
            $allArgs.Add($p)
        }
    }
    $allArgs.Add("-B")
    foreach ($a in @($Arguments)) {
        $allArgs.Add($a)
    }
    $prevUtf8 = $env:PYTHONUTF8
    $prevIo = $env:PYTHONIOENCODING
    try {
        $env:PYTHONUTF8 = "1"
        $env:PYTHONIOENCODING = "utf-8"
        $argArr = $allArgs.ToArray()
        $global:LASTEXITCODE = 0
        $lines = @(& $PyInfo.Exe @argArr)
        $code = [int]$LASTEXITCODE
        return @{ ExitCode = $code; Lines = $lines }
    } finally {
        if ($null -eq $prevUtf8) { Remove-Item Env:PYTHONUTF8 -ErrorAction SilentlyContinue } else { $env:PYTHONUTF8 = $prevUtf8 }
        if ($null -eq $prevIo) { Remove-Item Env:PYTHONIOENCODING -ErrorAction SilentlyContinue } else { $env:PYTHONIOENCODING = $prevIo }
    }
}

function Invoke-Python {
    param(
        [hashtable]$PyInfo,
        [string[]]$Arguments,
        [switch]$Quiet
    )
    $res = Invoke-PythonCapture -PyInfo $PyInfo -Arguments $Arguments
    if (-not $Quiet) {
        foreach ($line in @($res.Lines)) {
            Write-Host ([string]$line)
        }
    }
    return [int]$res.ExitCode
}

function Invoke-InstallerScript {
    param(
        [string]$ScriptPath,
        [hashtable]$Parameters
    )
    $global:LASTEXITCODE = 0
    $lines = @(& $ScriptPath @Parameters)
    $code = [int]$LASTEXITCODE
    $text = ($lines -join "`n").Trim()
    $parsed = $null
    if (-not [string]::IsNullOrWhiteSpace($text)) {
        try {
            $parsed = $text | ConvertFrom-Json
        } catch {
            $parsed = $null
        }
    }
    return @{ ExitCode = $code; Lines = $lines; Data = $parsed }
}

function Find-CliTool {
    param(
        [string]$Name,
        [string[]]$FallbackPaths
    )
    $onPath = Get-Command $Name -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -ne $onPath -and $onPath.Source) {
        return @{ Found = $true; OnPath = $true; Path = $onPath.Source }
    }
    foreach ($cand in @($FallbackPaths)) {
        if (-not [string]::IsNullOrWhiteSpace($cand) -and (Test-Path -LiteralPath $cand -PathType Leaf)) {
            return @{ Found = $true; OnPath = $false; Path = $cand }
        }
    }
    return @{ Found = $false; OnPath = $false; Path = $null }
}

Write-Host "[nexus-setup] mode=$modeLabel repo=$repoRoot"

# 1. Prerequisite checks (no network downloads, no provider logins, no global PATH edits)
$pyInfo = Resolve-NexusPython -Explicit $Python
if ($null -eq $pyInfo) {
    Write-Error "[MISSING] Python 3.10+ is required. Install Python 3.10+ or pass -Python <path> / set NEXUS_PYTHON."
    exit 1
}
$pyVerRes = Invoke-PythonCapture -PyInfo $pyInfo -Arguments @("-c", "import sys; print(sys.version.split()[0])")
$pyVer = if (@($pyVerRes.Lines).Count -gt 0) { ([string]$pyVerRes.Lines[0]).Trim() } else { "3.10+" }
Write-Host ("[OK] Python {0}: {1}" -f $pyVer, $pyInfo.Exe)

$gitCandidates = @()
if ($env:ProgramFiles) { $gitCandidates += (Join-Path $env:ProgramFiles "Git\cmd\git.exe") }
if (${env:ProgramFiles(x86)}) { $gitCandidates += (Join-Path ${env:ProgramFiles(x86)} "Git\cmd\git.exe") }
if ($env:LOCALAPPDATA) { $gitCandidates += (Join-Path $env:LOCALAPPDATA "Programs\Git\cmd\git.exe") }
$gitInfo = Find-CliTool -Name "git" -FallbackPaths $gitCandidates
if (-not $gitInfo.Found) {
    Write-Error "[MISSING] Git is required for Nexus worktrees. Install Git for Windows and ensure 'git' is on PATH."
    exit 1
}
Write-Host ("[OK] Git: {0}" -f $gitInfo.Path)

$claudeCandidates = @()
if ($env:USERPROFILE) { $claudeCandidates += (Join-Path $env:USERPROFILE ".local\bin\claude.exe") }
if ($env:LOCALAPPDATA) {
    $claudeCandidates += (Join-Path $env:LOCALAPPDATA "Programs\claude\claude.exe")
    $claudeCandidates += (Join-Path $env:LOCALAPPDATA "claude\claude.exe")
}
if ($env:APPDATA) { $claudeCandidates += (Join-Path $env:APPDATA "npm\claude.cmd") }
$claudeInfo = Find-CliTool -Name "claude" -FallbackPaths $claudeCandidates

$agyCandidates = @()
if ($env:LOCALAPPDATA) {
    $agyCandidates += (Join-Path $env:LOCALAPPDATA "agy\bin\agy.exe")
    $agyCandidates += (Join-Path $env:LOCALAPPDATA "Programs\agy\bin\agy.exe")
}
if ($env:USERPROFILE) { $agyCandidates += (Join-Path $env:USERPROFILE ".local\bin\agy.exe") }
if ($env:APPDATA) { $agyCandidates += (Join-Path $env:APPDATA "npm\agy.cmd") }
$agyInfo = Find-CliTool -Name "agy" -FallbackPaths $agyCandidates

$missingProviders = @()
$configOverrides = @{}

if ($claudeInfo.Found) {
    if ($claudeInfo.OnPath) {
        Write-Host ("[OK] claude (PATH): {0}" -f $claudeInfo.Path)
    } else {
        Write-Host ("[DETECTED_OFF_PATH] claude: {0}" -f $claudeInfo.Path)
        $configOverrides["claude"] = $claudeInfo.Path
    }
} else {
    Write-Warning "[MISSING] claude CLI not found on PATH or standard paths. Install Claude Code and log in with your subscription before running Nexus tasks."
    $missingProviders += "claude"
}

if ($agyInfo.Found) {
    if ($agyInfo.OnPath) {
        Write-Host ("[OK] agy (PATH): {0}" -f $agyInfo.Path)
    } else {
        Write-Host ("[DETECTED_OFF_PATH] agy: {0}" -f $agyInfo.Path)
        $configOverrides["agy"] = $agyInfo.Path
    }
} else {
    Write-Warning "[MISSING] agy CLI not found on PATH or %LOCALAPPDATA%\agy\bin\agy.exe. Install Antigravity CLI and authenticate before running Nexus tasks."
    $missingProviders += "agy"
}

if ($RequireProviders -and $missingProviders.Count -gt 0) {
    Write-Error ("Required provider CLIs missing: {0}" -f ($missingProviders -join ", "))
    exit 1
}

# 2. Validate destinations and resolve authoritative state_root BEFORE any config or README writes
$effectiveStateRoot = $null
$installPs1 = Join-Path $repoRoot "install.ps1"
$baseInstallParams = @{}
if (-not [string]::IsNullOrWhiteSpace($SkillsRoot)) { $baseInstallParams["SkillsRoot"] = $SkillsRoot }
if (-not [string]::IsNullOrWhiteSpace($LauncherDir)) { $baseInstallParams["LauncherDir"] = $LauncherDir }
if (-not [string]::IsNullOrWhiteSpace($StateRoot)) { $baseInstallParams["StateRoot"] = $StateRoot }
if (@($pyInfo.Prefix).Count -eq 0) {
    $baseInstallParams["Python"] = $pyInfo.Exe
} elseif (-not [string]::IsNullOrWhiteSpace($Python)) {
    $baseInstallParams["Python"] = $Python
}

if (-not $SkipInstall) {
    if (-not (Test-Path -LiteralPath $installPs1 -PathType Leaf)) {
        Write-Error "install.ps1 not found at $installPs1"
        exit 1
    }
    $planParams = $baseInstallParams.Clone()
    $planParams["DryRun"] = $true
    Write-Host "[nexus-setup] Requesting validated install plan from install.ps1 (-DryRun)..."
    $planRes = Invoke-InstallerScript -ScriptPath $installPs1 -Parameters $planParams
    $planOk = ($planRes.ExitCode -eq 0 -and $null -ne $planRes.Data -and $planRes.Data.PSObject.Properties["ok"] -and [bool]$planRes.Data.ok)
    $planState = if ($planOk -and $planRes.Data.PSObject.Properties["state_root"]) { [string]$planRes.Data.state_root } else { "" }

    if (-not $planOk -or [string]::IsNullOrWhiteSpace($planState)) {
        foreach ($line in @($planRes.Lines)) {
            Write-Host ([string]$line)
        }
        $failExit = if ($planRes.ExitCode -ne 0) { $planRes.ExitCode } else { 1 }
        Write-Error "install.ps1 plan/validation failed (exit $failExit); aborting before any config or file writes."
        exit $failExit
    }

    $effectiveStateRoot = $planState
    if (-not $doApply) {
        foreach ($line in @($planRes.Lines)) {
            Write-Host ([string]$line)
        }
    }
} else {
    $stateHelper = @'
import json, os, sys
from pathlib import Path

args_obj = json.loads(os.environ["NEXUS_SETUP_STATE_ARGS"])
repo_root = Path(args_obj["repo_root"])
skills_arg = args_obj.get("skills_root") or None
launcher_arg = args_obj.get("launcher_dir") or None
state_arg = args_obj.get("state_root") or None

sys.path.insert(0, str(repo_root))
from autodispatch.installer import _load_manifest, validate_destinations
from autodispatch.util import AutoDispatchError

try:
    dests = validate_destinations(skills_arg, launcher_arg, state_arg)
    state_explicit = state_arg is not None
    _, resolved_state = _load_manifest(
        dests["skill_dir"],
        dests["launcher_path"],
        dests["state_root"],
        state_explicit,
    )
    print(json.dumps({"ok": True, "state_root": str(resolved_state)}, ensure_ascii=True))
except AutoDispatchError as exc:
    print(json.dumps(exc.to_dict(), ensure_ascii=True))
    sys.exit(1)
'@
    $stateArgsJson = ([ordered]@{
        repo_root    = $repoRoot
        skills_root  = if ([string]::IsNullOrWhiteSpace($SkillsRoot)) { $null } else { $SkillsRoot }
        launcher_dir = if ([string]::IsNullOrWhiteSpace($LauncherDir)) { $null } else { $LauncherDir }
        state_root   = if ([string]::IsNullOrWhiteSpace($StateRoot)) { $null } else { $StateRoot }
    } | ConvertTo-Json -Compress)
    $prevStateCode = $env:NEXUS_SETUP_CODE
    $prevStateArgs = $env:NEXUS_SETUP_STATE_ARGS
    try {
        $env:NEXUS_SETUP_CODE = $stateHelper
        $env:NEXUS_SETUP_STATE_ARGS = $stateArgsJson
        $stateRes = Invoke-PythonCapture -PyInfo $pyInfo -Arguments @(
            "-c", "import os; exec(os.environ['NEXUS_SETUP_CODE'])"
        )
    } finally {
        if ($null -eq $prevStateCode) { Remove-Item Env:NEXUS_SETUP_CODE -ErrorAction SilentlyContinue } else { $env:NEXUS_SETUP_CODE = $prevStateCode }
        if ($null -eq $prevStateArgs) { Remove-Item Env:NEXUS_SETUP_STATE_ARGS -ErrorAction SilentlyContinue } else { $env:NEXUS_SETUP_STATE_ARGS = $prevStateArgs }
    }
    $stateJson = ($stateRes.Lines -join "`n").Trim()
    $stateObj = $null
    if (-not [string]::IsNullOrWhiteSpace($stateJson)) {
        try { $stateObj = $stateJson | ConvertFrom-Json } catch { $stateObj = $null }
    }
    $stateOk = ($stateRes.ExitCode -eq 0 -and $null -ne $stateObj -and $stateObj.PSObject.Properties["ok"] -and [bool]$stateObj.ok)
    if (-not $stateOk -or -not $stateObj.PSObject.Properties["state_root"] -or [string]::IsNullOrWhiteSpace([string]$stateObj.state_root)) {
        foreach ($line in @($stateRes.Lines)) {
            Write-Host ([string]$line)
        }
        $failExit = if ($stateRes.ExitCode -ne 0) { $stateRes.ExitCode } else { 1 }
        Write-Error "Failed to validate target state_root (exit $failExit); aborting before any config writes."
        exit $failExit
    }
    $effectiveStateRoot = [string]$stateObj.state_root
}

Write-Host ("[nexus-setup] Resolved state_root: {0}" -f $effectiveStateRoot)

# 3. Apply installation first (when -Apply and not -SkipInstall) before writing Nexus config.json
if ($doApply -and -not $SkipInstall) {
    $applyParams = $baseInstallParams.Clone()
    $applyParams["Apply"] = $true
    Write-Host "[nexus-setup] Delegating to install.ps1 (-Apply)..."
    $applyRes = Invoke-InstallerScript -ScriptPath $installPs1 -Parameters $applyParams
    foreach ($line in @($applyRes.Lines)) {
        Write-Host ([string]$line)
    }
    $applyOk = (
        $applyRes.ExitCode -eq 0 -and
        $null -ne $applyRes.Data -and
        $applyRes.Data.PSObject.Properties["ok"] -and [bool]$applyRes.Data.ok -and
        $applyRes.Data.PSObject.Properties["applied"] -and [bool]$applyRes.Data.applied
    )
    if (-not $applyOk) {
        $failExit = if ($applyRes.ExitCode -ne 0) { $applyRes.ExitCode } else { 1 }
        Write-Error "install.ps1 -Apply failed (exit $failExit); skipping config.json update."
        exit $failExit
    }
    if ($applyRes.Data.PSObject.Properties["state_root"] -and -not [string]::IsNullOrWhiteSpace([string]$applyRes.Data.state_root)) {
        $effectiveStateRoot = [string]$applyRes.Data.state_root
    }
}

# 4. Plan or apply Nexus config.json executable overrides for off-PATH detected providers
if ($configOverrides.Count -gt 0) {
    $cfgHelper = @'
import json, os, shutil, sys
from pathlib import Path

repo_root = Path(sys.argv[1])
state_root = Path(sys.argv[2])
apply_flag = sys.argv[3] == "1"
detected = json.loads(os.environ["NEXUS_SETUP_DETECTED_JSON"])

sys.path.insert(0, str(repo_root))
from autodispatch.config import CONFIG_FILE, write_user_config
from autodispatch.util import AutoDispatchError, read_json

cfg_path = state_root / CONFIG_FILE
try:
    current = read_json(cfg_path, default={}) or {}
    if not isinstance(current, dict):
        raise AutoDispatchError("INVALID_CONFIG", f"{cfg_path} must contain a JSON object")
    updates = {}
    planned = []

    for provider, path_str in sorted(detected.items()):
        existing_exe = (current.get(provider) or {}).get("exe")
        already_valid = False
        if isinstance(existing_exe, list) and existing_exe:
            first = str(existing_exe[0])
            if os.path.isabs(first) or os.sep in first:
                already_valid = os.path.exists(first)
            else:
                already_valid = shutil.which(first) is not None
        if already_valid:
            planned.append({"provider": provider, "action": "keep_existing", "exe": existing_exe})
        else:
            updates[provider] = {"exe": [path_str]}
            planned.append({"provider": provider, "action": "set_exe", "exe": [path_str]})

    if apply_flag and updates:
        state_root.mkdir(parents=True, exist_ok=True)
        write_user_config(state_root, updates)

    print(json.dumps({"ok": True, "config_path": str(cfg_path), "applied": bool(apply_flag and updates), "changes": planned}, ensure_ascii=True))
except (AutoDispatchError, ValueError, OSError) as exc:
    err_obj = exc.to_dict() if isinstance(exc, AutoDispatchError) else {"ok": False, "error": type(exc).__name__, "message": str(exc)}
    print(json.dumps(err_obj, ensure_ascii=True))
    sys.exit(1)
'@
    $detectedJson = $configOverrides | ConvertTo-Json -Compress
    $applyArg = if ($doApply) { "1" } else { "0" }
    $prevCode = $env:NEXUS_SETUP_CODE
    $prevDet = $env:NEXUS_SETUP_DETECTED_JSON
    try {
        $env:NEXUS_SETUP_CODE = $cfgHelper
        $env:NEXUS_SETUP_DETECTED_JSON = $detectedJson
        $cfgCode = Invoke-Python -PyInfo $pyInfo -Arguments @("-c", "import os; exec(os.environ['NEXUS_SETUP_CODE'])", $repoRoot, $effectiveStateRoot, $applyArg)
    } finally {
        if ($null -eq $prevCode) { Remove-Item Env:NEXUS_SETUP_CODE -ErrorAction SilentlyContinue } else { $env:NEXUS_SETUP_CODE = $prevCode }
        if ($null -eq $prevDet) { Remove-Item Env:NEXUS_SETUP_DETECTED_JSON -ErrorAction SilentlyContinue } else { $env:NEXUS_SETUP_DETECTED_JSON = $prevDet }
    }
    if ($cfgCode -ne 0) {
        # Windows PowerShell wraps Write-Error based on the full script path.
        # Keep the exit code intact even when stderr is redirected to a log.
        [Console]::Error.WriteLine("Failed to plan/update Nexus config.json executable paths (exit $cfgCode).")
        exit $cfgCode
    }
}

# 5. Managed README CLI command table sync/check
if (-not $SkipReadmeSync) {
    $syncScript = Join-Path $repoRoot "scripts\sync_readme.py"
    if ($doApply) {
        Write-Host "[nexus-setup] Syncing managed CLI command table in README.md..."
        $syncCode = Invoke-Python -PyInfo $pyInfo -Arguments @($syncScript)
        if ($syncCode -ne 0) {
            Write-Error "scripts/sync_readme.py failed (exit $syncCode)."
            exit $syncCode
        }
    } else {
        Write-Host "[nexus-setup] Checking managed CLI command table in README.md (dry-run)..."
        $syncCode = Invoke-Python -PyInfo $pyInfo -Arguments @($syncScript, "--check")
        if ($syncCode -ne 0) {
            Write-Warning "README.md managed block needs sync; re-run with -Apply or run 'python scripts/sync_readme.py'."
        }
    }
}

# 6. Optional explicit dev-only dependency installation (never automatic)
if ($InstallDevDeps) {
    $reqDev = Join-Path $repoRoot "requirements-dev.txt"
    if ($doApply) {
        Write-Host "[nexus-setup] Installing development-only test dependencies from requirements-dev.txt..."
        $pipCode = Invoke-Python -PyInfo $pyInfo -Arguments @("-m", "pip", "install", "-r", $reqDev)
        if ($pipCode -ne 0) {
            Write-Error "pip install -r requirements-dev.txt failed (exit $pipCode)."
            exit $pipCode
        }
    } else {
        Write-Host ("[PLAN] Would install dev dependencies: {0} -m pip install -r {1}" -f $pyInfo.Exe, $reqDev)
    }
}

# 7. Optional offline repository & test checks
if ($RunChecks) {
    Write-Host "[nexus-setup] Running offline checks..."
    $c1 = Invoke-Python -PyInfo $pyInfo -Arguments @("-m", "compileall", "-q", (Join-Path $repoRoot "autodispatch"), (Join-Path $repoRoot "scripts"), (Join-Path $repoRoot "tests"), (Join-Path $repoRoot "run.py"))
    if ($c1 -ne 0) { exit $c1 }

    $c2 = Invoke-Python -PyInfo $pyInfo -Arguments @((Join-Path $repoRoot "run.py"), "skill", "validate")
    if ($c2 -ne 0) { exit $c2 }

    $c3 = Invoke-Python -PyInfo $pyInfo -Arguments @((Join-Path $repoRoot "scripts\check_repository.py"))
    if ($c3 -ne 0) { exit $c3 }

    $hasPytest = Invoke-Python -PyInfo $pyInfo -Arguments @("-c", "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('pytest') else 1)") -Quiet
    if ($hasPytest -eq 0) {
        $c4 = Invoke-Python -PyInfo $pyInfo -Arguments @((Join-Path $repoRoot "scripts\run_tests.py"))
        if ($c4 -ne 0) { exit $c4 }
    } else {
        Write-Warning "pytest is not installed; skipping pytest run. Install dev dependencies explicitly with: python -m pip install -r requirements-dev.txt"
    }
}

if (-not $doApply) {
    Write-Host "[nexus-setup] Plan/dry-run complete. Re-run with -Apply to apply setup and installation."
} else {
    Write-Host "[nexus-setup] Setup applied. Next step (metadata-only, no model calls): nexus preflight --provider all"
}
exit 0
