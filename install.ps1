# Vanilla first-time installer for Windows (PowerShell).
#
#   irm https://raw.githubusercontent.com/Cook1eMonster/vanilla/main/install.ps1 -OutFile install.ps1
#   powershell -ExecutionPolicy Bypass -File .\install.ps1
#
# (Run it from a file as shown, not piped into `iex`: the script ends with `exit`, which would
# close the window it was pasted into.)
#
# Checks what Vanilla needs, shows what is missing, and installs it only after you say yes.
# Every installer used below is the vendor's own, from the vendor's own address.
#
#   -Check        only report what is installed and what is missing; change nothing
#   -Yes          do not ask before installing
#   -Dir PATH     where to put Vanilla (default: your user folder\vanilla)

param(
    [switch]$Check,
    [switch]$Yes,
    [string]$Dir = $(if ($env:VANILLA_DIR) { $env:VANILLA_DIR } else { Join-Path $env:USERPROFILE 'vanilla' })
)

$RepoUrl = if ($env:VANILLA_REPO_URL) { $env:VANILLA_REPO_URL } else { 'https://github.com/Cook1eMonster/vanilla.git' }
$LocalBin = Join-Path $env:USERPROFILE '.local\bin'
if ($env:PATH -notlike "*$LocalBin*") { $env:PATH = "$LocalBin;$env:PATH" }

function Test-Tool([string]$Name) { [bool](Get-Command $Name -ErrorAction SilentlyContinue) }
function Test-Claude { (Test-Tool 'claude') -or (Test-Path (Join-Path $LocalBin 'claude.exe')) }

function Confirm-Step([string]$Question, [bool]$DefaultYes = $true) {
    if ($Yes) { return $true }
    $hint = if ($DefaultYes) { '[Y/n]' } else { '[y/N]' }
    $reply = Read-Host "$Question $hint"
    if ([string]::IsNullOrWhiteSpace($reply)) { return $DefaultYes }
    return $reply -match '^(y|yes)$'
}

function Update-SessionPath {
    # Tools installed a moment ago are on the saved PATH but not yet in this window.
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:PATH = "$LocalBin;$machine;$user"
}

# 1. What is here, what is missing
$missing = @()
function Show-Tool([string]$Name, [bool]$Present, [string]$Purpose, [string]$Kind) {
    if ($Present) {
        '  {0,-12} ready     {1}' -f $Name, $Purpose | Write-Host
    } else {
        '  {0,-12} MISSING   {1} ({2})' -f $Name, $Purpose, $Kind | Write-Host
        $script:missing += $Name
    }
}

$hasGit = Test-Tool 'git'
$hasUv = Test-Tool 'uv'
$hasClaude = Test-Claude
$hasGh = Test-Tool 'gh'
$hasWinget = Test-Tool 'winget'

Write-Host 'Vanilla needs:'
Show-Tool 'git' $hasGit 'saves and fetches your work' 'required'
Show-Tool 'uv' $hasUv 'installs and runs Vanilla' 'required'
Show-Tool 'claude' $hasClaude 'Claude Code, the AI assistant' 'required'
Show-Tool 'gh' $hasGh 'GitHub sign-in, needed for the GPU Librarian' 'optional'

if ($Check) {
    if (Test-Path (Join-Path $Dir '.git')) { "  Vanilla      ready     in $Dir" | Write-Host } else { "  Vanilla      MISSING   would go in $Dir" | Write-Host }
    if ($hasGit -and $hasUv -and $hasClaude) { exit 0 } else { exit 1 }
}

if ($missing.Count -gt 0) {
    Write-Host ''
    if (-not (Confirm-Step 'Install what is missing now?')) {
        Write-Host 'Nothing was installed.'
        exit 1
    }
}

# 2. Install what is missing
if (-not $hasGit) {
    if (-not $hasWinget) {
        Write-Host 'git is missing and winget is not available. Install Git for Windows from https://git-scm.com, then run this again.'
        exit 1
    }
    Write-Host ''
    Write-Host 'Installing git...'
    winget install --id Git.Git -e --accept-source-agreements --accept-package-agreements
    Update-SessionPath
    if (-not (Test-Tool 'git')) { Write-Host 'git was installed. Close this window, open a new one, and run this again.'; exit 3 }
}

if (-not $hasUv) {
    Write-Host ''
    Write-Host 'Installing uv (from astral.sh)...'
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    Update-SessionPath
    if (-not (Test-Tool 'uv')) { Write-Host 'uv could not be installed. See https://docs.astral.sh/uv/'; exit 1 }
}

if (-not $hasClaude) {
    Write-Host ''
    Write-Host 'Installing Claude Code (from claude.ai)...'
    powershell -ExecutionPolicy ByPass -c "irm https://claude.ai/install.ps1 | iex"
    Update-SessionPath
    if (-not (Test-Claude)) { Write-Host 'Claude Code could not be installed. You can do it later: https://code.claude.com/docs/en/setup' }
}

if (-not $hasGh) {
    Write-Host ''
    if ($hasWinget) {
        Write-Host "Installing GitHub's tool..."
        winget install --id GitHub.cli -e --accept-source-agreements --accept-package-agreements
        Update-SessionPath
    }
    if (-not (Test-Tool 'gh')) { Write-Host "GitHub's tool was not installed. Everything works without it except the GPU Librarian." }
}

# 3. Vanilla itself
Write-Host ''
if (Test-Path (Join-Path $Dir '.git')) {
    Write-Host "Vanilla is already in $Dir (run 'vanilla update' there to get the latest version)."
} else {
    Write-Host "Downloading Vanilla into $Dir..."
    git clone --quiet $RepoUrl $Dir
    if ($LASTEXITCODE -ne 0) { Write-Host 'Could not download Vanilla.'; exit 1 }
}

Set-Location $Dir
Write-Host "Installing Vanilla's own packages..."
uv sync
if ($LASTEXITCODE -ne 0) { Write-Host "Vanilla's packages could not be installed."; exit 1 }
uv run vanilla shortcut
if ($LASTEXITCODE -ne 0) { Write-Host "The Desktop shortcut could not be created. Run 'uv run vanilla shortcut' in $Dir later." }

Write-Host ''
Write-Host 'Done. Double-click Vanilla on your Desktop to start.'
if (Test-Tool 'gh') {
    gh auth status *> $null
    if ($LASTEXITCODE -ne 0) { Write-Host "One more step for the GPU Librarian: run 'gh auth login' once to sign in to GitHub." }
}
