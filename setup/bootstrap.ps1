# Claude Buddy setup: Python environment, packages, GPU add-on, speech model, Claude Code check.
# Used by the Setup.exe installer and by Install.cmd. Safe to run again (it updates what's there).
param(
    [string]$AppDir = (Split-Path -Parent $PSScriptRoot),
    [switch]$Shortcuts,          # Install.cmd: make Start menu + desktop shortcuts (the installer makes its own)
    [switch]$Launch,             # start Claude Buddy at the end
    [switch]$Unattended          # don't wait for a key press at the end
)
$ErrorActionPreference = "Stop"
$Host.UI.RawUI.WindowTitle = "Claude Buddy - setup"
Set-Location -LiteralPath $AppDir
$venvPy = Join-Path $AppDir ".venv\Scripts\python.exe"
$venvPyw = Join-Path $AppDir ".venv\Scripts\pythonw.exe"

function Say($msg, $color = "Gray") { Write-Host "  $msg" -ForegroundColor $color }
function Finish($code) {
    if (-not $Unattended) {
        Write-Host ""
        if ($code -eq 0) { Say "You can close this window." } else { Say "Press any key to close." }
        [void]$Host.UI.RawUI.ReadKey("NoEcho,IncludeKeyDown")
    }
    exit $code
}
function Fail($msg) { Write-Host ""; Say $msg "Red"; Finish 1 }

Write-Host ""
Say "=== Claude Buddy setup ===" "DarkYellow"
Write-Host ""

# ---------------------------------------------------------------- Python 3.10 - 3.13
function Find-Python {
    foreach ($v in "3.12", "3.13", "3.11", "3.10") {
        try { $p = & py "-$v" -c "import sys; print(sys.executable)" 2>$null; if ($LASTEXITCODE -eq 0 -and $p) { return $p.Trim() } } catch {}
    }
    foreach ($c in @("python") + (Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python31[0-3]\python.exe" -ErrorAction SilentlyContinue | ForEach-Object FullName)) {
        try {
            $out = & $c -c "import sys; print(sys.version_info[1], sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) {
                $minor, $exe = $out.Trim() -split " ", 2
                if ([int]$minor -ge 10 -and [int]$minor -le 13 -and $exe -notmatch "WindowsApps") { return $exe }
            }
        } catch {}
    }
    return $null
}

if (-not (Test-Path $venvPy)) {
    $py = Find-Python
    if (-not $py) {
        Say "Python isn't installed. Installing Python 3.12 (one time, from Microsoft's winget)..." "Yellow"
        try {
            winget install -e --id Python.Python.3.12 --scope user --silent --accept-source-agreements --accept-package-agreements | Out-Host
        } catch { }
        $py = Find-Python
        if (-not $py) {
            Start-Process "https://www.python.org/downloads/release/python-3129/"
            Fail "Couldn't install Python automatically. Install Python 3.12 from the page that just opened (tick 'Add python.exe to PATH'), then run setup again."
        }
    }
    Say "Using Python: $py"
    Say "Creating Claude Buddy's private Python environment..."
    & $py -m venv (Join-Path $AppDir ".venv")
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $venvPy)) { Fail "Couldn't create the Python environment." }
}

# ---------------------------------------------------------------- packages
Say "Installing components (first time: a few minutes)..."
& $venvPy -m pip install --disable-pip-version-check -q --upgrade pip 2>$null | Out-Null
& $venvPy -m pip install --disable-pip-version-check -q -r (Join-Path $AppDir "requirements.txt")
if ($LASTEXITCODE -ne 0) { Fail "Installing components failed - check your internet connection and run setup again." }

$gpu = $null -ne (Get-Command nvidia-smi -ErrorAction SilentlyContinue)
if ($gpu) {
    Say "NVIDIA graphics card found - adding fast speech recognition (about 1 GB)..."
    & $venvPy -m pip install --disable-pip-version-check -q nvidia-cublas-cu12 "nvidia-cudnn-cu12>=9,<10"
    if ($LASTEXITCODE -ne 0) { Say "(GPU add-on failed - speech recognition will use the processor instead)" "Yellow" }
}

# ---------------------------------------------------------------- speech model
if ($env:BUDDY_SETUP_SKIP_MODEL -ne "1") {
    Say "Downloading the speech recognition model (about 1.6 GB, one time)..."
    & $venvPy -c "import sys; sys.path.insert(0, r'$AppDir'); from claudebuddy.stt import Transcriber; t=Transcriber('large-v3-turbo','auto'); t._load(); print('  speech model ready on', t.device)"
    if ($LASTEXITCODE -ne 0) { Say "(The model will download the first time you talk instead.)" "Yellow" }
}

# ---------------------------------------------------------------- Claude Code
$env:Path = "$env:USERPROFILE\.local\bin;$env:APPDATA\npm;$env:Path"
$claude = Get-Command claude -ErrorAction SilentlyContinue
if (-not $claude) {
    Write-Host ""
    Say "Claude Code isn't installed. It's what lets Claude Buddy use your Claude membership." "Yellow"
    Say "Installing it with Anthropic's official installer..."
    try { Invoke-RestMethod https://claude.ai/install.ps1 | Invoke-Expression } catch { Say "Claude Code install failed: $_" "Yellow" }
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
    $claude = Get-Command claude -ErrorAction SilentlyContinue
}
if ($claude) {
    Write-Host ""
    Say "Claude sign-in status:"
    try { & $claude.Source auth status --text 2>&1 | ForEach-Object { Say $_ } } catch {}
    Say "If you're not signed in, Claude Buddy shows a Sign in button. Choose your Claude account" "DarkYellow"
    Say "(Pro or Max membership) - NOT the API Console, which bills separately." "DarkYellow"
} else {
    Say "Claude Code still isn't found. See https://docs.claude.com/en/docs/claude-code/setup" "Yellow"
}

# ---------------------------------------------------------------- shortcuts (Install.cmd only)
if ($Shortcuts) {
    Say "Creating Start menu and desktop shortcuts..."
    $ws = New-Object -ComObject WScript.Shell
    foreach ($d in @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs"))) {
        $l = $ws.CreateShortcut((Join-Path $d "Claude Buddy.lnk"))
        $l.TargetPath = $venvPyw
        $l.Arguments = "`"$(Join-Path $AppDir 'run.pyw')`""
        $l.WorkingDirectory = $AppDir
        $l.IconLocation = (Join-Path $AppDir "buddy.ico") + ",0"
        $l.Description = "Claude Buddy - hold Ctrl+Win to talk"
        $l.Save()
    }
}

Write-Host ""
Say "Done! Hold Ctrl+Win, ask a question out loud, and let go." "Green"
if ($Launch) {
    Start-Process -FilePath $venvPyw -ArgumentList "`"$(Join-Path $AppDir 'run.pyw')`"" -WorkingDirectory $AppDir
    Say "Claude Buddy is starting - look for the orange icon in the tray (bottom-right)."
}
Finish 0
