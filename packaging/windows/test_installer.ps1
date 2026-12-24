param(
    [Parameter(Mandatory=$true)] [string] $Downloads,
    [switch] $InstallOnHostedRunner
)
$ErrorActionPreference = 'Stop'
$folder = (Resolve-Path -LiteralPath $Downloads).Path
$root = (Get-Item -LiteralPath $PSScriptRoot).Parent.Parent.FullName
$pythonExe = (Get-Command 'python' -CommandType Application | Select-Object -First 1).Source
& $pythonExe -B -X utf8 (Join-Path $root 'scripts/verify_release.py') $folder
if ($LASTEXITCODE) { throw 'Invalid package' }
$zip = Get-ChildItem -LiteralPath $folder -File -Filter '*.zip'
$msi = Get-ChildItem -LiteralPath $folder -File -Filter '*.msi'
$base = Join-Path ([IO.Path]::GetTempPath()) ('Nexus '+[guid]::NewGuid().ToString('N'))
$project = Join-Path $base ([string][char]0xD55C + [char]0xAE00 + ' Windows')
$null = New-Item -ItemType Directory -Path $project
function Confirm-NexusWindow([string] $Program) {
    & $pythonExe -B -X utf8 (Join-Path $PSScriptRoot 'smoke.py') $Program
    if ($LASTEXITCODE) { throw 'Desktop failed the isolated startup test' }
}
function Invoke-NexusInstaller([string] $Action) {
    $log = Join-Path $base ('msi-' + $Action.Substring(1) + '.log')
    $process = Start-Process -FilePath "$env:WINDIR\System32\msiexec.exe" -WindowStyle Hidden -ArgumentList @($Action, ('"'+$msi.FullName+'"'), '/qn', '/norestart', 'MSIRESTARTMANAGERCONTROL=Disable', '/liwearmo', ('"'+$log+'"')) -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "Windows Installer $Action failed with code $($process.ExitCode)" }
}
function Confirm-NexusTree([string]$Folder) {
    $expected = Join-Path $project 'Nexus'
    $files = Get-ChildItem -LiteralPath $expected -Recurse -File
    if (@(Get-ChildItem -LiteralPath $Folder -Recurse -File).Count -ne $files.Count) {throw 'Unexpected file count'}
    foreach ($item in $files) {
        $other = Join-Path $Folder ($item.FullName.Substring($expected.Length+1))
        if ((Get-FileHash -LiteralPath $other).Hash -ne (Get-FileHash -LiteralPath $item.FullName).Hash) {throw 'Installed files differ from the ZIP'}
    }
}
try {
    Expand-Archive -LiteralPath $zip.FullName -DestinationPath $project
    Confirm-NexusWindow (Join-Path $project 'Nexus\Nexus.exe')
    Write-Output "PowerShell $($PSVersionTable.PSVersion.Major) portable passed"
    if ($InstallOnHostedRunner) {
        if ($env:GITHUB_ACTIONS -ne 'true' -or $env:NEXUS_RUNNER -ne 'github-hosted') {
            throw 'MSI lifecycle requires a fresh GitHub-hosted runner'
        }
        $install = Join-Path $env:LOCALAPPDATA 'Programs\Nexus Desktop'
        $links = @('DesktopDirectory','Programs') | ForEach-Object { Join-Path ([Environment]::GetFolderPath($_)) 'Nexus.lnk' }
        $profile = Join-Path $env:LOCALAPPDATA 'nexus-terminal'
        foreach ($path in @($install,$profile) + $links) {
            if (Test-Path -LiteralPath $path) {throw 'Refusing to test with an existing installation or profile'}
        }
        $null=New-Item -ItemType Directory -Path $profile
        $state=Join-Path $profile 'preserve.txt'
        [IO.File]::WriteAllText($state,'synthetic')
        Invoke-NexusInstaller '/i'
        try {
            Confirm-NexusTree $install
            $shell=New-Object -ComObject WScript.Shell
            foreach ($link in $links) {
                if (!(Test-Path -LiteralPath $link) -or $shell.CreateShortcut($link).TargetPath -ne (Join-Path $install 'Nexus.exe')) {
                    throw 'Bad shortcut'
                }
            }
            Confirm-NexusWindow (Join-Path $install 'Nexus.exe')
            Invoke-NexusInstaller '/fa'
            Confirm-NexusTree $install
        } finally {
            Invoke-NexusInstaller '/x'
        }
        foreach ($path in @((Join-Path $install 'Nexus.exe')) + $links) {
            if (Test-Path -LiteralPath $path) {throw 'Uninstall left application files'}
        }
        if ([IO.File]::ReadAllText($state) -ne 'synthetic') {throw 'User state missing'}
        Write-Output 'MSI install, hashes, shortcuts, startup, repair, removal and state preservation passed'
    }
} finally {
    $real = (Resolve-Path -LiteralPath $base).Path
    $parent = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
    if ($real -ne [IO.Path]::GetFullPath($base) -or (Split-Path -Parent $real) -ne $parent -or (Split-Path -Leaf $real) -notmatch '^Nexus [0-9a-f]{32}$' -or ((Get-Item -LiteralPath $real).Attributes -band [IO.FileAttributes]::ReparsePoint)) {throw 'Unexpected temporary path'}
    Remove-Item -LiteralPath $real -Force -Recurse
}
