[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')]
    [string]$Repository,

    [string]$Branch = "main",
    [string]$RequiredCheck = "check",
    [switch]$Apply,
    [switch]$DryRun,
    [switch]$RequireBranchProtection
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$doApply = [bool]$Apply -and -not [bool]$DryRun

$repoPayload = [ordered]@{
    default_branch         = $Branch
    allow_squash_merge     = $true
    allow_merge_commit     = $false
    allow_rebase_merge     = $false
    delete_branch_on_merge = $true
    allow_auto_merge       = $false
}

$protectionPayload = [ordered]@{
    required_status_checks = [ordered]@{
        strict   = $true
        contexts = @($RequiredCheck)
    }
    enforce_admins                = $true
    required_pull_request_reviews = [ordered]@{
        required_approving_review_count = 0
    }
    restrictions = $null
}

function Get-ObjProp {
    param(
        [object]$Obj,
        [string]$Name
    )
    if ($null -eq $Obj) {
        return $null
    }
    if ($Obj -is [System.Collections.IDictionary]) {
        if ($Obj.Contains($Name)) {
            return $Obj[$Name]
        }
        return $null
    }
    $prop = $Obj.PSObject.Properties[$Name]
    if ($null -ne $prop) {
        return $prop.Value
    }
    return $null
}

function Test-RepositorySettings {
    param(
        [object]$RepoData,
        [string]$ExpectedBranch,
        [bool]$InitialPrivate
    )
    if ($null -eq $RepoData) {
        return @{ Verified = $false; Settings = $null }
    }
    $privRaw = Get-ObjProp -Obj $RepoData -Name "private"
    $defaultBranchRaw = Get-ObjProp -Obj $RepoData -Name "default_branch"
    $squashRaw = Get-ObjProp -Obj $RepoData -Name "allow_squash_merge"
    $mergeCommitRaw = Get-ObjProp -Obj $RepoData -Name "allow_merge_commit"
    $rebaseRaw = Get-ObjProp -Obj $RepoData -Name "allow_rebase_merge"
    $deleteBranchRaw = Get-ObjProp -Obj $RepoData -Name "delete_branch_on_merge"
    $autoMergeRaw = Get-ObjProp -Obj $RepoData -Name "allow_auto_merge"

    if ($null -eq $privRaw -or $null -eq $defaultBranchRaw -or $null -eq $squashRaw -or
        $null -eq $mergeCommitRaw -or $null -eq $rebaseRaw -or $null -eq $deleteBranchRaw -or
        $null -eq $autoMergeRaw) {
        return @{ Verified = $false; Settings = $null }
    }

    $priv = [bool]$privRaw
    $settings = [ordered]@{
        private                = $priv
        visibility_unchanged   = ($priv -eq $InitialPrivate)
        default_branch         = [string]$defaultBranchRaw
        allow_squash_merge     = [bool]$squashRaw
        allow_merge_commit     = [bool]$mergeCommitRaw
        allow_rebase_merge     = [bool]$rebaseRaw
        delete_branch_on_merge = [bool]$deleteBranchRaw
        allow_auto_merge       = [bool]$autoMergeRaw
    }
    $verified = (
        $settings.default_branch -eq $ExpectedBranch -and
        $settings.allow_squash_merge -eq $true -and
        $settings.allow_merge_commit -eq $false -and
        $settings.allow_rebase_merge -eq $false -and
        $settings.delete_branch_on_merge -eq $true -and
        $settings.allow_auto_merge -eq $false -and
        $settings.visibility_unchanged -eq $true
    )
    return @{ Verified = $verified; Settings = $settings }
}

function Resolve-BranchProtectionOutcome {
    param(
        [hashtable]$ProtPut,
        [hashtable]$ProtGet,
        [string]$Branch,
        [string]$RequiredCheck,
        [bool]$InitialPrivate,
        [bool]$RequireBranchProtection
    )
    $knownPlanPattern = 'Upgrade to GitHub Pro or make this repository public to enable this feature'

    if ($ProtPut.Ok) {
        if ($null -eq $ProtGet -or -not $ProtGet.Ok -or $null -eq $ProtGet.Data) {
            return @{
                ExitCode = 1
                Report   = [ordered]@{
                    applied        = $true
                    verified       = $false
                    status         = "READBACK_FAILED"
                    branch         = $Branch
                    http_status    = if ($null -ne $ProtGet) { $ProtGet.StatusCode } else { $null }
                    github_message = if ($null -ne $ProtGet -and -not [string]::IsNullOrWhiteSpace([string]$ProtGet.Message)) { [string]$ProtGet.Message } else { "Failed to read back branch protection settings after PUT." }
                }
            }
        }

        $data = $ProtGet.Data
        $rsc = Get-ObjProp -Obj $data -Name "required_status_checks"
        $enf = Get-ObjProp -Obj $data -Name "enforce_admins"
        $rev = Get-ObjProp -Obj $data -Name "required_pull_request_reviews"

        $strictRaw = Get-ObjProp -Obj $rsc -Name "strict"
        $strictVal = if ($null -ne $strictRaw) { [bool]$strictRaw } else { $null }

        $contexts = @()
        $contextsRaw = Get-ObjProp -Obj $rsc -Name "contexts"
        if ($null -ne $contextsRaw) {
            foreach ($ctx in @($contextsRaw)) {
                if (-not [string]::IsNullOrWhiteSpace([string]$ctx)) {
                    $contexts += [string]$ctx
                }
            }
        }
        $checkContexts = @()
        $checksRaw = Get-ObjProp -Obj $rsc -Name "checks"
        if ($null -ne $checksRaw) {
            foreach ($chk in @($checksRaw)) {
                $ctxName = Get-ObjProp -Obj $chk -Name "context"
                if (-not [string]::IsNullOrWhiteSpace([string]$ctxName)) {
                    $checkContexts += [string]$ctxName
                }
            }
        }
        $effectiveContexts = if ($contexts.Count -gt 0) { $contexts } else { $checkContexts }
        $hasRequiredContext = ($contexts -contains $RequiredCheck) -or ($checkContexts -contains $RequiredCheck)

        $enfRaw = Get-ObjProp -Obj $enf -Name "enabled"
        $enforceAdminsVal = if ($null -ne $enfRaw) { [bool]$enfRaw } else { $null }

        $approvalsRaw = Get-ObjProp -Obj $rev -Name "required_approving_review_count"
        $approvalsVal = if ($null -ne $approvalsRaw) { [int]$approvalsRaw } else { $null }

        $verified = (
            $strictVal -eq $true -and
            $hasRequiredContext -and
            $enforceAdminsVal -eq $true -and
            $null -ne $approvalsVal -and
            $approvalsVal -eq 0
        )

        return @{
            ExitCode = if ($verified) { 0 } else { 1 }
            Report   = [ordered]@{
                applied                         = $true
                verified                        = $verified
                status                          = if ($verified) { "ENABLED" } else { "VERIFICATION_MISMATCH" }
                branch                          = $Branch
                strict                          = $strictVal
                contexts                        = $effectiveContexts
                enforce_admins                  = $enforceAdminsVal
                required_approving_review_count = $approvalsVal
            }
        }
    }

    if ($ProtPut.StatusCode -eq 403) {
        $msgStr = [string]$ProtPut.Message
        if ($InitialPrivate -and ($msgStr -match $knownPlanPattern)) {
            return @{
                ExitCode = if ($RequireBranchProtection) { 1 } else { 0 }
                Report   = [ordered]@{
                    applied              = $false
                    verified             = $false
                    status               = "UNAVAILABLE_ON_CURRENT_PLAN"
                    branch               = $Branch
                    http_status          = 403
                    github_message       = $msgStr
                    visibility_unchanged = $true
                    ci_and_pr_status     = "GitHub Actions CI ('check') and the PR workflow still run normally."
                    next_steps           = @(
                        "Keep the repository private and manually verify the 'check' workflow succeeds on every PR before Squash and merge.",
                        "If your GitHub plan or repository visibility changes later, re-run this script with -Apply to enable server-side branch protection."
                    )
                }
            }
        }
        return @{
            ExitCode = 1
            Report   = [ordered]@{
                applied              = $false
                verified             = $false
                status               = "FORBIDDEN"
                branch               = $Branch
                http_status          = 403
                github_message       = $msgStr
                visibility_unchanged = $true
                note                 = "HTTP 403 did not match the known private-repository plan restriction; verify token scopes and repository admin permissions."
            }
        }
    }

    return @{
        ExitCode = 1
        Report   = [ordered]@{
            applied        = $false
            verified       = $false
            status         = "FAILED"
            branch         = $Branch
            http_status    = $ProtPut.StatusCode
            github_message = [string]$ProtPut.Message
        }
    }
}

function Resolve-FinalConfigureOutcome {
    param(
        [bool]$RepoVerified,
        [hashtable]$ProtectionOutcome
    )
    $protExit = if ($null -ne $ProtectionOutcome) { [int]$ProtectionOutcome.ExitCode } else { 1 }
    $ok = ($RepoVerified -and ($protExit -eq 0))
    return @{ Ok = $ok; ExitCode = if ($ok) { 0 } else { 1 } }
}

if (-not $doApply) {
    $plan = [ordered]@{
        ok                        = $true
        mode                      = if ($DryRun) { "dry-run" } else { "plan" }
        applied                   = $false
        repository                = $Repository
        creates_repository        = $false
        changes_visibility        = $false
        planned_repository_patch  = $repoPayload
        planned_branch_protection = [ordered]@{
            branch  = $Branch
            payload = $protectionPayload
        }
        note                      = "Re-run with -Apply to configure an existing repository using existing gh or Git Credential Manager auth. Private repositories on Free plans may return HTTP 403 for branch protection; visibility is never changed."
    }
    $plan | ConvertTo-Json -Depth 8
    exit 0
}

function Get-GitHubTokenInMemory {
    $ghCmd = Get-Command gh -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -ne $ghCmd) {
        try {
            $tok = (& $ghCmd.Source auth token 2>$null | Out-String).Trim()
            if (-not [string]::IsNullOrWhiteSpace($tok)) {
                return @{ Token = $tok; Source = "gh" }
            }
        } catch {
            # Fall through to Git Credential Manager
        }
    }

    $gitCmd = Get-Command git -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -ne $gitCmd) {
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $gitCmd.Source
        $psi.Arguments = "credential fill"
        $psi.UseShellExecute = $false
        $psi.RedirectStandardInput = $true
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.CreateNoWindow = $true
        $proc = [System.Diagnostics.Process]::Start($psi)
        try {
            $proc.StandardInput.Write("protocol=https`nhost=github.com`n`n")
            $proc.StandardInput.Close()
            $stdout = $proc.StandardOutput.ReadToEnd()
            $proc.WaitForExit(15000) | Out-Null
            if ($proc.ExitCode -eq 0) {
                foreach ($line in ($stdout -split "`r?`n")) {
                    if ($line.StartsWith("password=")) {
                        $pw = $line.Substring(9).Trim()
                        if (-not [string]::IsNullOrWhiteSpace($pw)) {
                            return @{ Token = $pw; Source = "git-credential-manager" }
                        }
                    }
                }
            }
        } finally {
            $proc.Dispose()
        }
    }
    return $null
}

function Invoke-GitHubApi {
    param(
        [string]$Method,
        [string]$Path,
        [hashtable]$Headers,
        [object]$Body = $null
    )
    $uri = "https://api.github.com$Path"
    $params = @{
        Method      = $Method
        Uri         = $uri
        Headers     = $Headers
        ErrorAction = "Stop"
    }
    if ($null -ne $Body) {
        $params["ContentType"] = "application/json; charset=utf-8"
        $params["Body"] = ($Body | ConvertTo-Json -Depth 8)
    }
    try {
        $resp = Invoke-RestMethod @params
        return @{ Ok = $true; StatusCode = 200; Data = $resp; Message = $null }
    } catch {
        $statusCode = $null
        $msg = $_.Exception.Message
        $errResp = $null
        if ($_.Exception.PSObject.Properties["Response"] -and $null -ne $_.Exception.Response) {
            $errResp = $_.Exception.Response
            try { $statusCode = [int]$errResp.StatusCode } catch {}
        }
        $rawBody = $null
        if ($_.ErrorDetails -and $_.ErrorDetails.Message) {
            $rawBody = $_.ErrorDetails.Message
        } elseif ($null -ne $errResp) {
            try {
                $stream = $errResp.GetResponseStream()
                if ($null -ne $stream) {
                    $reader = New-Object System.IO.StreamReader($stream)
                    $rawBody = $reader.ReadToEnd()
                    $reader.Close()
                }
            } catch {}
        }
        if ($rawBody) {
            try {
                $parsed = $rawBody | ConvertFrom-Json
                if ($parsed.PSObject.Properties["message"] -and $parsed.message) {
                    $msg = [string]$parsed.message
                }
            } catch {
                $msg = $rawBody
            }
        }
        return @{ Ok = $false; StatusCode = $statusCode; Data = $null; Message = $msg }
    }
}

$auth = Get-GitHubTokenInMemory
if ($null -eq $auth) {
    $errObj = [ordered]@{
        ok      = $false
        error   = "AUTH_UNAVAILABLE"
        message = "No GitHub credentials found via 'gh auth token' or Git Credential Manager. Authenticate first; no token was stored or echoed."
    }
    $errObj | ConvertTo-Json -Depth 4
    exit 1
}

$token = $auth.Token
$authSource = $auth.Source
$headers = @{
    Authorization          = "Bearer $token"
    Accept                 = "application/vnd.github+json"
    "X-GitHub-Api-Version" = "2022-11-28"
    "User-Agent"           = "nexus-configure-github"
}

try {
    # 1. Verify repository already exists (never create or alter visibility)
    $getRepo = Invoke-GitHubApi -Method "GET" -Path "/repos/$Repository" -Headers $headers
    if (-not $getRepo.Ok) {
        $out = [ordered]@{
            ok          = $false
            error       = "REPOSITORY_UNAVAILABLE"
            http_status = $getRepo.StatusCode
            message     = $getRepo.Message
            note        = "This script never creates repositories implicitly."
        }
        $out | ConvertTo-Json -Depth 6
        exit 1
    }
    $initialPrivate = [bool](Get-ObjProp -Obj $getRepo.Data -Name "private")

    # 2. Apply idempotent repository merge settings
    $patchRepo = Invoke-GitHubApi -Method "PATCH" -Path "/repos/$Repository" -Headers $headers -Body $repoPayload
    if (-not $patchRepo.Ok) {
        $out = [ordered]@{
            ok          = $false
            error       = "REPO_PATCH_FAILED"
            http_status = $patchRepo.StatusCode
            message     = $patchRepo.Message
        }
        $out | ConvertTo-Json -Depth 6
        exit 1
    }

    # 3. Read back and verify repository settings
    $verifyRepo = Invoke-GitHubApi -Method "GET" -Path "/repos/$Repository" -Headers $headers
    if (-not $verifyRepo.Ok) {
        $out = [ordered]@{
            ok          = $false
            error       = "REPO_READBACK_FAILED"
            http_status = $verifyRepo.StatusCode
            message     = $verifyRepo.Message
        }
        $out | ConvertTo-Json -Depth 6
        exit 1
    }
    $repoCheck = Test-RepositorySettings -RepoData $verifyRepo.Data -ExpectedBranch $Branch -InitialPrivate $initialPrivate

    # 4. Attempt branch protection and validate read-back or classify known HTTP 403 plan limit
    $protPut = Invoke-GitHubApi -Method "PUT" -Path "/repos/$Repository/branches/$Branch/protection" -Headers $headers -Body $protectionPayload
    $protGet = $null
    if ($protPut.Ok) {
        $protGet = Invoke-GitHubApi -Method "GET" -Path "/repos/$Repository/branches/$Branch/protection" -Headers $headers
    }
    $protOutcome = Resolve-BranchProtectionOutcome `
        -ProtPut $protPut `
        -ProtGet $protGet `
        -Branch $Branch `
        -RequiredCheck $RequiredCheck `
        -InitialPrivate $initialPrivate `
        -RequireBranchProtection ([bool]$RequireBranchProtection)

    $final = Resolve-FinalConfigureOutcome -RepoVerified ([bool]$repoCheck.Verified) -ProtectionOutcome $protOutcome

    $result = [ordered]@{
        ok                  = [bool]$final.Ok
        mode                = "apply"
        repository          = $Repository
        auth_source         = $authSource
        repository_verified = [bool]$repoCheck.Verified
        repository_settings = $repoCheck.Settings
        branch_protection   = $protOutcome.Report
    }
    $result | ConvertTo-Json -Depth 8
    exit ([int]$final.ExitCode)
} finally {
    $token = $null
    $headers = $null
}
