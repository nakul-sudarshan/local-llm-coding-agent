# Install the local LLM coding setup for the current user (Windows).
#
#   powershell -ExecutionPolicy Bypass -File .\install.ps1            # scripts, commands, agents, providers.json, settings
#   powershell -ExecutionPolicy Bypass -File .\install.ps1 -Models    # also build the *-code Ollama models
#   ... -Force                                                         # overwrite files that exist and differ
#
# Needs: Git for Windows (Git Bash), Python 3 from python.org (py launcher), Ollama, Claude Code.
param([switch]$Models, [switch]$Force)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$bin = Join-Path $HOME '.local\bin'

function Put($src, $dst) {
    New-Item -ItemType Directory -Force (Split-Path $dst) | Out-Null
    if ((Test-Path $dst) -and -not $Force -and
        (Get-FileHash $src).Hash -ne (Get-FileHash $dst).Hash) {
        Write-Host "skip   $dst (exists and differs; use -Force to overwrite)"
        return
    }
    Copy-Item $src $dst -Force
    Write-Host "ok     $dst"
}

Put 'bin\ollama-tool-proxy.py'         "$bin\ollama-tool-proxy.py"
Put 'bin\plan-step.py'                 "$bin\plan-step.py"
Put 'bin\plan-step-stop-hook.py'       "$bin\plan-step-stop-hook.py"
Put 'bin\windows\claude-local.ps1'     "$bin\claude-local.ps1"
Put 'bin\windows\claude-local.cmd'     "$bin\claude-local.cmd"
Put 'bin\windows\plan-step.cmd'        "$bin\plan-step.cmd"
Put 'bin\windows\plan-step'            "$bin\plan-step"          # Git Bash shim (LF line endings)

Get-ChildItem 'claude\commands\*.md' | ForEach-Object { Put $_.FullName "$HOME\.claude\commands\$($_.Name)" }
Get-ChildItem 'copilot\agents\*.md'  | ForEach-Object { Put $_.FullName "$HOME\.copilot\agents\$($_.Name)" }
Put 'claude\local-settings.windows.json' "$HOME\.claude\local-settings.json"
Put 'copilot\providers.json'             "$HOME\.copilot\providers.json"   # Copilot CLI: Ollama models (section 6.2)

if ($Models) {
    Get-ChildItem 'modelfiles' -Directory | ForEach-Object {
        $mf   = Join-Path $_.FullName 'Modelfile'
        $base = (Select-String -Path $mf -Pattern '^FROM\s+(\S+)' | Select-Object -First 1).Matches[0].Groups[1].Value
        ollama show $base *> $null
        if ($LASTEXITCODE -eq 0) {
            ollama create $_.Name -f $mf | Out-Null
            Write-Host "model  $($_.Name) (from $base)"
        } else {
            Write-Host "skip   model $($_.Name): base '$base' not pulled (ollama pull $base)"
        }
    }
}

$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if (($userPath -split ';') -notcontains $bin) {
    [Environment]::SetEnvironmentVariable('Path', "$userPath;$bin", 'User')
    Write-Host "`nAdded $bin to your user PATH. Open a new terminal."
}
foreach ($cmd in 'py', 'claude', 'ollama', 'git', 'copilot') {
    if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) { Write-Host "NOTE: '$cmd' not found on PATH." }
}
