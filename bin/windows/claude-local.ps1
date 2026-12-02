# Claude Code backed by a local Ollama model (Windows). Your normal `claude` setup is not changed.
#
#   claude-local                      # default model: gpt-oss-20b-code
#   claude-local -m gemma             # aliases: gpt-oss, laguna, gemma (or any `ollama list` name)
#   claude-local -p "/execute-plan"   # other arguments go straight to `claude`
#
# Env overrides: LOCAL_MODEL, LOCAL_SETTINGS (permission file), LOCAL_CTX, LOCAL_MAX_OUT, LOCAL_EFFORT,
# LOCAL_TOOLS, LOCAL_PROXY=0 (bypass ollama-tool-proxy), LOCAL_PROXY_PORT.
$ErrorActionPreference = 'Stop'

$model = if ($env:LOCAL_MODEL) { $env:LOCAL_MODEL } else { 'gpt-oss-20b-code' }
$rest  = @($args)
if ($rest.Count -ge 2 -and ($rest[0] -eq '-m' -or $rest[0] -eq '--local-model')) {
    $model = $rest[1]
    $rest  = if ($rest.Count -gt 2) { $rest[2..($rest.Count - 1)] } else { @() }
}
switch ($model) {
    'gpt-oss' { $model = 'gpt-oss-20b-code' }
    'laguna'  { $model = 'laguna-xs-2.1-code' }
    'gemma'   { $model = 'gemma4-12b-code' }
}

$ollamaUrl = 'http://localhost:11434'
$proxyPort = if ($env:LOCAL_PROXY_PORT) { $env:LOCAL_PROXY_PORT } else { '11435' }
$env:ANTHROPIC_AUTH_TOKEN = 'ollama'
$env:ANTHROPIC_API_KEY    = ''
$env:NO_PROXY = 'localhost,127.0.0.1' + $(if ($env:NO_PROXY) { ",$env:NO_PROXY" } else { '' })
$env:no_proxy = $env:NO_PROXY

curl.exe -sf -m 3 --noproxy '*' "$ollamaUrl/api/tags" | Out-Null
if ($LASTEXITCODE) { Write-Error "claude-local: Ollama is not reachable at $ollamaUrl (is the tray app running?)"; exit 1 }

# gpt-oss calls tools it was trained with (Search, Find, Open...) that Claude Code doesn't have.
# ollama-tool-proxy rewrites those calls into equivalent Bash commands. LOCAL_PROXY=0 talks to Ollama directly.
$proxyScript = Join-Path $PSScriptRoot 'ollama-tool-proxy.py'
if ($env:LOCAL_PROXY -ne '0' -and (Test-Path $proxyScript)) {
    curl.exe -sf -m 2 --noproxy '*' "http://127.0.0.1:$proxyPort/api/tags" | Out-Null
    if ($LASTEXITCODE) {
        $logDir = Join-Path $HOME '.cache'
        New-Item -ItemType Directory -Force $logDir | Out-Null
        Start-Process py -WindowStyle Hidden -RedirectStandardError (Join-Path $logDir 'ollama-tool-proxy.log') `
            -ArgumentList '-3', "`"$proxyScript`"", '--port', $proxyPort, '--upstream', $ollamaUrl
        foreach ($i in 1..10) {
            curl.exe -sf -m 1 --noproxy '*' "http://127.0.0.1:$proxyPort/api/tags" | Out-Null
            if (-not $LASTEXITCODE) { break }
            Start-Sleep -Milliseconds 300
        }
    }
    $env:ANTHROPIC_BASE_URL = "http://127.0.0.1:$proxyPort"
} else {
    $env:ANTHROPIC_BASE_URL = $ollamaUrl
}

# Claude Code doesn't know a local model's limits, so read them from the model's Modelfile.
# Without this it never compacts and Ollama silently drops the oldest context.
$params = ollama show $model --parameters 2>$null
if ($LASTEXITCODE) { Write-Error "claude-local: Ollama has no model named '$model' (see: ollama list)"; exit 1 }
$ctx = $null; $out = $null
foreach ($l in $params) {
    if ($l -match '^\s*num_ctx\s+(\d+)')     { $ctx = $Matches[1] }
    if ($l -match '^\s*num_predict\s+(\d+)') { $out = $Matches[1] }
}
if (-not $ctx -and -not $env:LOCAL_CTX) { Write-Warning "'$model' sets no num_ctx; assuming 65536. Use a *-code model." }
$env:CLAUDE_CODE_MAX_CONTEXT_TOKENS = if ($env:LOCAL_CTX) { $env:LOCAL_CTX } elseif ($ctx) { $ctx } else { '65536' }
$env:CLAUDE_CODE_MAX_OUTPUT_TOKENS  = if ($env:LOCAL_MAX_OUT) { $env:LOCAL_MAX_OUT } elseif ($out) { $out } else { '8192' }

# Point every internal model tier at the local model.
$env:ANTHROPIC_DEFAULT_OPUS_MODEL   = $model
$env:ANTHROPIC_DEFAULT_SONNET_MODEL = $model
$env:ANTHROPIC_DEFAULT_HAIKU_MODEL  = $model
$env:CLAUDE_CODE_SUBAGENT_MODEL     = $model
$env:CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC = '1'

$extra = @()
if (-not ($rest | Where-Object { "$_" -like '--effort*' })) {
    $extra += '--effort', $(if ($env:LOCAL_EFFORT) { $env:LOCAL_EFFORT } else { 'medium' })
}
if (-not ($rest | Where-Object { "$_" -like '--tools*' })) {
    $extra += '--tools', $(if ($env:LOCAL_TOOLS) { $env:LOCAL_TOOLS } else { 'Bash,Read,Edit,Write' })
}
$settings = if ($env:LOCAL_SETTINGS) { $env:LOCAL_SETTINGS } else { Join-Path $HOME '.claude\local-settings.json' }

& claude --model $model @extra --settings $settings @rest
exit $LASTEXITCODE
