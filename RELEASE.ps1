#Requires -Version 5.1
<#
.SYNOPSIS
Test Orionis Installer, push the release, publish to PyPI and clean generated files.
.DESCRIPTION
Read the version from pyproject.toml through uv. Run from the script directory,
require the master branch and origin remote, and stop on the first failed command.
After publication, clean the local virtual environment, build outputs and
test caches. Preserve the distribution if the upload fails. On Windows,
send generated artifacts to the Recycle Bin.
.PARAMETER CleanupOnly
Retry local cleanup without testing, building, pushing, tagging or publishing.
#>

[CmdletBinding()]
param([switch]$CleanupOnly)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Invoke-ReleaseCommand {
    <#
    .SYNOPSIS
    Run a native command and stop the release on a nonzero exit code.
    .PARAMETER Executable
    Absolute path to the native executable.
    .PARAMETER Arguments
    Separate command arguments, without shell interpolation.
    .OUTPUTS
    System.String. Forward standard output from the command.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Executable,
        [Parameter(Mandatory = $true)][string[]]$Arguments
    )

    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$(Split-Path -Leaf $Executable) failed with exit code $LASTEXITCODE. Release stopped."
    }
}

function Remove-ProjectArtifact {
    <#
    .SYNOPSIS
    Remove one generated project artifact without following filesystem redirects.
    .PARAMETER ProjectRoot
    Absolute repository root containing the release script.
    .PARAMETER ArtifactPath
    Absolute generated file or directory below the repository root.
    .PARAMETER Retries
    Remaining attempts after a transient Windows file lock.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$ProjectRoot,
        [Parameter(Mandatory = $true)][string]$ArtifactPath,
        [ValidateRange(0, 2)][int]$Retries = 2
    )

    $rootPrefix = $ProjectRoot.TrimEnd('\', '/') + [IO.Path]::DirectorySeparatorChar
    $ArtifactPath = [IO.Path]::GetFullPath($ArtifactPath)
    if (-not $ArtifactPath.StartsWith($rootPrefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Cleanup resolved outside the project root.'
    }
    if (-not (Test-Path -LiteralPath $ArtifactPath)) { return }

    $artifact = Get-Item -LiteralPath $ArtifactPath -Force
    $cursor = $artifact
    while ($null -ne $cursor) {
        if ($cursor.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Cleanup refuses a redirected path: $ArtifactPath"
        }
        if ($cursor.FullName.TrimEnd('\', '/') -ieq $ProjectRoot.TrimEnd('\', '/')) { break }
        $cursor = Get-Item -LiteralPath (Split-Path -Parent $cursor.FullName) -Force
    }
    # An ignored directory can still contain files added with git add -f.
    $relative = $ArtifactPath.Substring($rootPrefix.Length).Replace('\', '/')
    $protectedFiles = @(Invoke-ReleaseCommand $Git @(
        '-C', $ProjectRoot, '--literal-pathspecs', 'ls-files',
        '--cached', '--others', '--exclude-standard', '--', $relative
    ))
    if ($protectedFiles.Count -gt 0) {
        throw "Cleanup refuses tracked or non-ignored files in $relative."
    }
    if ($relative -eq '.venv') {
        $config = Join-Path $ArtifactPath 'pyvenv.cfg'
        if (-not $artifact.PSIsContainer -or -not (Test-Path -LiteralPath $config -PathType Leaf) -or
            ((Get-Item -LiteralPath $config -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Cleanup refuses .venv without a regular pyvenv.cfg file.'
        }
    }

    if ($artifact.PSIsContainer) {
        # The smoke tests create many thousands of files. Stream their metadata
        # without following pytest links or materializing a PowerShell object per file.
        $directories = New-Object 'System.Collections.Generic.Stack[System.IO.DirectoryInfo]'
        $directories.Push($artifact)
        while ($directories.Count -gt 0) {
            $directory = $directories.Pop()
            foreach ($entry in $directory.EnumerateFileSystemInfos()) {
                if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                    if ($entry -is [IO.DirectoryInfo]) {
                        [IO.Directory]::Delete($entry.FullName)
                    } else {
                        [IO.File]::Delete($entry.FullName)
                    }
                } elseif ($entry -is [IO.DirectoryInfo]) {
                    $directories.Push($entry)
                }
            }
        }
    }
    if ([Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT) {
        Add-Type -AssemblyName Microsoft.VisualBasic
        $ui = [Microsoft.VisualBasic.FileIO.UIOption]::OnlyErrorDialogs
        $recycle = [Microsoft.VisualBasic.FileIO.RecycleOption]::SendToRecycleBin
        $cancel = [Microsoft.VisualBasic.FileIO.UICancelOption]::ThrowException
        try {
            if ($artifact.PSIsContainer) {
                [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($ArtifactPath, $ui, $recycle, $cancel)
            } else {
                [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($ArtifactPath, $ui, $recycle, $cancel)
            }
        } catch [UnauthorizedAccessException], [IO.IOException] {
            if (-not (Test-Path -LiteralPath $ArtifactPath)) { return }
            if ($Retries -eq 0) { throw "Could not recycle $relative. $($_.Exception.Message)" }
            # Recheck the path and Git index before each retry.
            Start-Sleep -Milliseconds 500
            Remove-ProjectArtifact $ProjectRoot $ArtifactPath -Retries ($Retries - 1)
            return
        }
    } else {
        Remove-Item -LiteralPath $ArtifactPath -Recurse -Force
    }
    if (Test-Path -LiteralPath $ArtifactPath) { throw "Cleanup could not remove $relative." }
}

function Remove-BuildArtifacts {
    <#
    .SYNOPSIS
    Remove build outputs and optionally all generated project caches.
    .PARAMETER ProjectRoot
    Absolute repository root containing the release script.
    .PARAMETER IncludeCaches
    Also remove test, lint, typing, coverage and bytecode artifacts and the root virtual environment.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$ProjectRoot,
        [switch]$IncludeCaches
    )

    $paths = @('build', 'dist', 'orionis_installer.egg-info', 'src/orionis_installer.egg-info')
    if ($IncludeCaches) {
        $paths += @('.pytest_cache', '.mypy_cache', '.ruff_cache', 'htmlcov', 'coverage.xml', '.coverage')
    }
    foreach ($relativePath in $paths) {
        Remove-ProjectArtifact $ProjectRoot (Join-Path $ProjectRoot $relativePath)
    }
    if (-not $IncludeCaches) { return }

    $directories = New-Object 'System.Collections.Generic.Stack[string]'
    $directories.Push($ProjectRoot)
    while ($directories.Count -gt 0) {
        $directory = $directories.Pop()
        foreach ($entry in Get-ChildItem -LiteralPath $directory -Force) {
            if ($entry.PSIsContainer) {
                if ($entry.Name -in @('.venv', '.git', '.vscode')) { continue }
                if ($entry.Name -in @('__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache')) {
                    Remove-ProjectArtifact $ProjectRoot $entry.FullName
                } elseif (-not ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                    $directories.Push($entry.FullName)
                }
            } elseif (
                $entry.Extension -in @('.pyc', '.pyo') -or
                ($directory -eq $ProjectRoot -and $entry.Name -like '.coverage.*')
            ) {
                Remove-ProjectArtifact $ProjectRoot $entry.FullName
            }
        }
    }
    # Leave the environment available until all other release work has finished.
    Remove-ProjectArtifact $ProjectRoot (Join-Path $ProjectRoot '.venv')
}

$ProjectRoot = [IO.Path]::GetFullPath($PSScriptRoot)
$Uv = (Get-Command uv -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$Git = (Get-Command git -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source

Push-Location -LiteralPath $ProjectRoot
try {
    # -----------------------------
    # Validate release prerequisites
    # -----------------------------
    $repositoryRoot = (Invoke-ReleaseCommand $Git @('rev-parse', '--show-toplevel')).Trim()
    if ([IO.Path]::GetFullPath($repositoryRoot) -ine $ProjectRoot) {
        throw 'The script directory must be the Git repository root.'
    }
    $branch = (Invoke-ReleaseCommand $Git @('branch', '--show-current')).Trim()
    if ($branch -ne 'master') { throw 'Switch to the master branch before releasing.' }
    $remotes = @(Invoke-ReleaseCommand $Git @('remote'))
    if ($remotes -notcontains 'origin') { throw 'Configure the origin remote before releasing.' }

    $metadataJson = Invoke-ReleaseCommand $Uv @('version', '--project', $ProjectRoot, '--output-format', 'json')
    $metadata = ($metadataJson -join "`n") | ConvertFrom-Json
    if ($metadata.package_name -ne 'orionis-installer') {
        throw 'The manifest must describe the orionis-installer distribution.'
    }
    if ($CleanupOnly) {
        Remove-BuildArtifacts $ProjectRoot -IncludeCaches
        Write-Host 'Local release cleanup completed.'
        return
    }
    $Version = [string]$metadata.version
    $versionMatch = [regex]::Match($Version, '^(?:[0-9]+!)?(?<Major>[0-9]+)(?:\.|$)')
    if (-not $versionMatch.Success) { throw 'Cannot determine the package major version.' }
    $Major = [int]$versionMatch.Groups['Major'].Value
    $Tag = "v$Version"

    if ($Major -ge 1) {
        Invoke-ReleaseCommand $Git @('check-ref-format', "refs/tags/$Tag")
        $localTags = @(Invoke-ReleaseCommand $Git @('tag', '--list', $Tag))
        $remoteTags = @(Invoke-ReleaseCommand $Git @('ls-remote', '--tags', '--refs', 'origin', "refs/tags/$Tag"))
        if ($localTags.Count -gt 0 -or $remoteTags.Count -gt 0) {
            throw "Tag $Tag already exists. Update the package version before releasing."
        }
    }

    # -----------------------------
    # Sync and validate the release
    # -----------------------------
    Write-Host 'Syncing...'
    Invoke-ReleaseCommand $Uv @('sync', '--locked', '--python', '3.14', '--project', $ProjectRoot)

    $runtimeVersion = (Invoke-ReleaseCommand $Uv @('run', '--no-sync', '--project', $ProjectRoot, 'python', '-c', 'import orionis_installer; print(orionis_installer.__version__)')).Trim()
    if ($runtimeVersion -ne $Version) {
        throw 'Update project.version and orionis_installer.__version__ together before releasing.'
    }

    Write-Host 'Checking lint and types...'
    Invoke-ReleaseCommand $Uv @('run', '--no-sync', '--project', $ProjectRoot, 'ruff', 'check', '.')
    Invoke-ReleaseCommand $Uv @('run', '--no-sync', '--project', $ProjectRoot, 'mypy')

    $TestRoot = Join-Path $ProjectRoot ('.pytest_cache/release-' + [guid]::NewGuid().ToString('N'))
    $previousSmoke = [Environment]::GetEnvironmentVariable('ORIONIS_REAL_SMOKE', 'Process')
    $previousAudit = [Environment]::GetEnvironmentVariable('ORIONIS_SKELETON_AUDIT', 'Process')
    try {
        New-Item -ItemType Directory -Path $TestRoot -Force | Out-Null
        $skeletonCatalogJson = Invoke-ReleaseCommand $Uv @(
            'run', '--no-sync', '--project', $ProjectRoot, 'python', '-c',
            'import json; from orionis_installer import models; catalog = getattr(models, ''SKELETONS'', {k.value: v for k, v in models.STACKS.items()}); print(json.dumps([dict(stack=key, repository=source.repository, branch=source.branch) for key, source in catalog.items()]))'
        )
        $skeletonCatalog = ($skeletonCatalogJson -join "`n") | ConvertFrom-Json
        foreach ($source in $skeletonCatalog) {
            Invoke-ReleaseCommand $Git @(
                'clone', '--depth', '1', '--single-branch', '--branch', $source.branch,
                '--no-recurse-submodules', $source.repository,
                (Join-Path $TestRoot $source.stack)
            )
        }
        $env:ORIONIS_REAL_SMOKE = '1'
        $env:ORIONIS_SKELETON_AUDIT = $TestRoot
        Write-Host 'Running all tests, including real installations...'
        Invoke-ReleaseCommand $Uv @(
            'run', '--no-sync', '--project', $ProjectRoot, 'pytest',
            '--basetemp', (Join-Path $TestRoot 'pytest')
        )
    } finally {
        if ($null -eq $previousSmoke) {
            Remove-Item Env:ORIONIS_REAL_SMOKE -ErrorAction SilentlyContinue
        } else {
            $env:ORIONIS_REAL_SMOKE = $previousSmoke
        }
        if ($null -eq $previousAudit) {
            Remove-Item Env:ORIONIS_SKELETON_AUDIT -ErrorAction SilentlyContinue
        } else {
            $env:ORIONIS_SKELETON_AUDIT = $previousAudit
        }
    }

    # -----------------------------
    # Build the tested distribution
    # -----------------------------
    Write-Host 'Cleaning old builds...'
    Remove-BuildArtifacts $ProjectRoot
    Write-Host 'Building...'
    $DistPath = Join-Path $ProjectRoot 'dist'
    Invoke-ReleaseCommand $Uv @('build', '--no-sources', '--out-dir', $DistPath, $ProjectRoot)

    # -----------------------------
    # Git workflow
    # -----------------------------
    Write-Host 'Staging release changes...'
    Invoke-ReleaseCommand $Git @('add', '-A')

    $stagedChanges = @(Invoke-ReleaseCommand $Git @('diff', '--cached', '--name-only'))
    if ($stagedChanges.Count -gt 0) {
        Write-Host "Committing release $Version..."
        Invoke-ReleaseCommand $Git @('commit', '-m', "chore(release): $Version")
    } else {
        Write-Host 'No staged changes; skipping release commit.'
    }

    Write-Host 'Pushing master...'
    Invoke-ReleaseCommand $Git @('push', 'origin', 'master')

    # -----------------------------
    # Tag releases with major >= 1
    # -----------------------------
    if ($Major -ge 1) {
        Write-Host "Creating tag $Tag..."
        Invoke-ReleaseCommand $Git @('tag', $Tag)
        Invoke-ReleaseCommand $Git @('push', 'origin', $Tag)
    } else {
        Write-Host 'Major version is below 1; no tag created.'
    }

    # -----------------------------
    # Publish after Git upload succeeds
    # -----------------------------
    Write-Host 'Publishing to PyPI...'
    Invoke-ReleaseCommand $Uv @('publish', '--publish-url', 'https://upload.pypi.org/legacy/', '--check-url', 'https://pypi.org/simple/', (Join-Path $DistPath '*.whl'), (Join-Path $DistPath '*.tar.gz'))

    # -----------------------------
    # Final cleanup
    # -----------------------------
    Write-Host 'Cleaning build artifacts, caches and the local virtual environment...'
    try {
        Remove-BuildArtifacts $ProjectRoot -IncludeCaches
    } catch {
        throw "Release $Version was published. Local cleanup failed. Resolve the issue and run .\RELEASE.ps1 -CleanupOnly. $($_.Exception.Message)"
    }
    Write-Host "Release $Version completed successfully!"
} finally {
    Pop-Location
}
