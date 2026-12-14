# Local LLM Coding Guide: Ollama → Claude Code / Copilot → Planner–Implementer–Reviewer

A general guide to:

1. running coding models locally with **Ollama**,
2. tuning them with **Modelfiles**,
3. using them as the backend for **Claude Code** (`claude-local`), **VS Code Copilot** and the
   **Copilot CLI** (`copilot` in the terminal), and
4. splitting work so a **cloud model plans and reviews** while a **local model writes the code**.

Each section that depends on the operating system has an **🐧 Ubuntu** part and a **🪟 Windows** part.
Everything else applies to both.

**Note**: Windows scripts have not been verified or tested. Report any errors to the repository owner or feel free to contribute fixes.



## Repository contents

```
README.md                         this guide
install.sh / install.ps1          installers for Ubuntu / Windows (user-level, no admin rights)
bin/
  claude-local                    Ubuntu wrapper: Claude Code against Ollama (section 5)
  ollama-tool-proxy.py            repairs tool calls the model invented (section 5.5)
  plan-step.py                    step-by-step plan runner and checker (section 7.3)
  plan-step-stop-hook.py          Claude Code Stop hook (section 7.5)
  windows/
    claude-local.ps1, .cmd        Windows wrapper + cmd shim
    plan-step, plan-step.cmd      Git Bash shim + cmd/PowerShell shim
modelfiles/<name>/Modelfile       the *-code models (section 4.3)
claude/commands/*.md              Claude Code slash commands: plan-for-local, execute-plan, review-local
claude/local-settings*.json       permissions + Stop hook for claude-local (Ubuntu / Windows)
copilot/agents/*.agent.md         Copilot agents (VS Code and CLI): Local Planner / Implementer / Reviewer
copilot/providers.json            Copilot CLI: registers the Ollama *-code models (section 6.2)
```

## Quick install

Do sections 3 (Ollama) and 5.1 (Claude Code) first, and pull the base models
(`ollama pull gpt-oss:20b`, `ollama pull gemma4:12b`). Then:

| 🐧 Ubuntu | 🪟 Windows (PowerShell) |
|---|---|
| `./install.sh --models` | `powershell -ExecutionPolicy Bypass -File .\install.ps1 -Models` |

The installers copy everything into `~/.local/bin`, `~/.claude` and `~/.copilot`
(`%USERPROFILE%\...` on Windows), build the `*-code` models for every base model that's already
pulled, and add `~/.local/bin` to `PATH` on Windows (on Ubuntu they print the line to add).
**Existing files that differ are skipped**; use `FORCE=1 ./install.sh` / `-Force` to overwrite them.

Test: `claude-local -p "say hi"`. For the Copilot CLI, finish section 6.2, then test with
`copilot --model ollama/gpt-oss-20b-code:latest -p "say hi"`.

---

## 1. The big picture

```mermaid
flowchart LR
    subgraph Cloud["Cloud model (costs credits)"]
        P["Planner<br/>/plan-for-local<br/>Local Planner agent"]
        R["Reviewer<br/>/review-local<br/>Local Reviewer agent"]
    end
    subgraph Disk["Project folder"]
        PLAN["PLAN.md"]
        T["Locked tests"]
        S[".plan/ state"]
        CODE["Source code"]
    end
    subgraph Local["Local machine (free)"]
        I["Implementer<br/>claude-local /execute-plan<br/>Local Implementer agent"]
        PS["plan-step CLI"]
        O["Ollama<br/>local coding model"]
    end
    P -- writes --> PLAN
    P -- writes + locks --> T
    I -- "next / verify / block" --> PS
    PS -- reads/ticks --> PLAN
    PS -- runs --> T
    PS -- hashes --> S
    I -- edits --> CODE
    I <-- inference --> O
    R -- reads --> PLAN
    R -- reads --> CODE
    R -- "appends fix steps" --> PLAN
```

**The idea:** a strong cloud model makes the decisions (design, interfaces, tests), and a small
local model does the many, cheap edit–test turns. The steps are checked by commands, not by the
model's own judgment, so a weak model can't claim it finished when it didn't.

### Components at a glance

| Component | What it is | Needed for |
|---|---|---|
| Ollama | Local model server (also speaks the Anthropic Messages API) | Everything |
| `*-code` models | Base model + Modelfile with a fixed context size | Agent use |
| `claude-local` | Wrapper that runs Claude Code against Ollama | Claude Code route |
| `ollama-tool-proxy` | Small HTTP proxy that repairs tool calls the model invented | gpt-oss models |
| `plan-step` | CLI that gives the implementer one step at a time and runs the checks | Planner/Implementer/Reviewer |
| `plan-step-stop-hook` | Claude Code Stop hook that stops the model ending a turn partway through a plan | Claude Code route |
| Slash commands / custom agents | The three role prompts | Planner/Implementer/Reviewer |
| `providers.json` | Tells the Copilot CLI which Ollama models exist and how big their context is | Copilot CLI route |

`ollama-tool-proxy`, `plan-step` and `plan-step-stop-hook` are small Python scripts in `bin/` that
use only the standard library (Python 3.8+), so the same files run on Ubuntu and Windows.

---

## 2. Hardware and model sizing

**Reference hardware used for the numbers in this guide:** laptop with an NVIDIA RTX 3500 Ada
Generation Laptop GPU (**12 GB VRAM**).

| VRAM | What works well for agent coding |
|---|---|
| 8 GB | 7–12B models, 32K context |
| **12 GB** | **12–20B models at 64K context** (gpt-oss:20b, gemma4:12b) |
| 16–24 GB | 20–30B models at 64K–128K context |
| CPU only | Only usable for short chats, not for agent work |

What matters most is whether the model **plus its context** fits fully in VRAM. Once part of it
moves to the CPU, it runs 3–10× slower. Check with `ollama ps` (column `PROCESSOR`).

**Measured on the reference hardware** (64K context, Claude Code system prompt and tools ≈ 23–31K
tokens, end-to-end task = fix two bugs so the tests pass):

| Model | GPU split | Prefill tok/s | Gen tok/s | Valid tool calls | End-to-end fix |
|---|---|---|---|---|---|
| gpt-oss:20b | 89% GPU | 925 | 21.2 | 10/10 | ✅ 86 s |
| laguna-xs-2.1 | 98% GPU | 448 | 21.0 | 10/10 | ✅ 98 s |
| gemma4:12b | 100% GPU | 728 | 15.7 | 10/10 | ✅ 158 s |
| qwen3-coder:30b | 98% GPU | 409 | 10.6 | 8/10 | ✅ 510 s |

Quick speed check for any model: `ollama run <model> --verbose "write fizzbuzz in python"`. It prints
`prompt eval rate` and `eval rate` in tokens per second.

---

## 3. Install and configure Ollama

### 3.1 🐧 Ubuntu

**GPU driver** (NVIDIA):

```bash
sudo ubuntu-drivers install && sudo reboot
nvidia-smi                                        # shows the GPU and VRAM
```

**Install Ollama.** This creates a systemd service that runs as the user `ollama`:

```bash
curl -fsSL https://ollama.com/install.sh | sh
systemctl status ollama
curl -s localhost:11434/api/tags                  # should return JSON
```

**Configure the service** with `sudo systemctl edit ollama`, which writes
`/etc/systemd/system/ollama.service.d/override.conf`:

```ini
[Service]
Environment="OLLAMA_FLASH_ATTENTION=1"
Environment="OLLAMA_KV_CACHE_TYPE=q8_0"
Environment="OLLAMA_NUM_PARALLEL=1"
Environment="OLLAMA_KEEP_ALIVE=30m"
Environment="OLLAMA_CONTEXT_LENGTH=131072"
# Environment="OLLAMA_HOST=0.0.0.0:11434"    # only if other machines must reach it
# Environment="OLLAMA_MODELS=/data/ollama"     # move model storage
```

```bash
sudo systemctl daemon-reload && sudo systemctl restart ollama
```

Models are stored in `/usr/share/ollama/.ollama/models`.

### 3.2 🪟 Windows

**GPU driver:** install the current NVIDIA driver from nvidia.com, then run `nvidia-smi` in PowerShell.

**Install Ollama.** It runs as a tray app that starts at login, not as a service:

```powershell
winget install Ollama.Ollama          # or download OllamaSetup.exe from ollama.com/download
curl.exe -s http://localhost:11434/api/tags
```

**Configure.** Ollama reads **user environment variables**:

```powershell
setx OLLAMA_FLASH_ATTENTION 1
setx OLLAMA_KV_CACHE_TYPE q8_0
setx OLLAMA_NUM_PARALLEL 1
setx OLLAMA_KEEP_ALIVE 30m
setx OLLAMA_CONTEXT_LENGTH 131072
# setx OLLAMA_HOST 0.0.0.0:11434       # only if other machines must reach it (also opens a firewall prompt)
# setx OLLAMA_MODELS D:\ollama\models   # move model storage off C:
```

Then **quit Ollama from the tray icon and start it again**. `setx` only affects programs started
afterwards, so also open a new terminal.

Models are stored in `%USERPROFILE%\.ollama\models`.

### 3.3 What the settings do (both systems)

| Variable | Value | Effect |
|---|---|---|
| `OLLAMA_FLASH_ATTENTION` | `1` | Faster and uses less memory for long context |
| `OLLAMA_KV_CACHE_TYPE` | `q8_0` | About half the context memory, so more context fits in VRAM |
| `OLLAMA_NUM_PARALLEL` | `1` | One request at a time: all VRAM goes to one context |
| `OLLAMA_KEEP_ALIVE` | `30m` | Keeps the model loaded between agent turns (no reload delay) |
| `OLLAMA_CONTEXT_LENGTH` | e.g. `131072` | Server default. Each Modelfile's `num_ctx` overrides it |
| `OLLAMA_HOST` | `127.0.0.1:11434` (default) | `0.0.0.0` makes it reachable from the network |

> **Security:** Ollama has **no authentication**. With `OLLAMA_HOST=0.0.0.0` anyone on the
> network can use your GPU and models. Keep the default unless you need remote access, and then
> limit access with a firewall.

### 3.4 Pull models (both systems)

```bash
ollama pull gpt-oss:20b       # 13 GB: best speed/quality at 12 GB in the benchmark above
ollama pull gemma4:12b        # 8 GB: fits fully on the GPU
ollama list
```

---

## 4. Modelfiles: tuning a model for one kind of work

### 4.1 What a Modelfile can and can't do

```mermaid
flowchart TD
    Q{"Want a model that is<br/>better at X?"} --> A["1. Pick a base model trained for X<br/>(biggest effect)"]
    Q --> B["2. Modelfile: context, sampling,<br/>system prompt, template<br/>(shapes behaviour, not knowledge)"]
    Q --> C["3. ADAPTER: LoRA fine-tune on your data<br/>(the only Modelfile line that adds skill)"]
    Q --> D["4. Harness: good prompts, small tool set,<br/>verified steps (where this setup gains most)"]
```

A Modelfile **does not make a model smarter**. It sets the conditions the model runs under.
The real gains come from choosing the base model, setting the context correctly, and the
workflow around the model (sections 5–7).

### 4.2 Recommended layout

Keep one folder per custom model:

| 🐧 Ubuntu | 🪟 Windows |
|---|---|
| `~/ollama-models/gpt-oss-20b-code/Modelfile` | `%USERPROFILE%\ollama-models\gpt-oss-20b-code\Modelfile` |

### 4.3 The agent ("-code") version

This is all that's needed to use a model as a coding agent:

```dockerfile
FROM gpt-oss:20b
PARAMETER num_ctx 65536      # 64K: Claude Code's prompt + tools alone use ~23-31K tokens
PARAMETER num_predict 8192   # max tokens per reply
```

It has no `SYSTEM` block on purpose: agents send their own system prompt, which replaces it.

### 4.4 Template for a specialised chat model

```dockerfile
FROM qwen3-coder:30b                 # start from a model trained for the task

PARAMETER num_ctx 65536              # largest size that still runs 100% on GPU (check `ollama ps`)
PARAMETER num_predict 8192
PARAMETER temperature 0.2            # code: 0.1-0.3  |  chat/creative: 0.7-1.0
PARAMETER top_p 0.9
PARAMETER top_k 40
PARAMETER repeat_penalty 1.05        # keep low: code repeats legitimately

SYSTEM """You are a senior Python/TypeScript engineer. Give working code first, then a
short explanation. Follow the existing style. Never invent APIs; say when unsure."""

# ADAPTER ./my-domain-lora.gguf      # optional fine-tune on your own code base

MESSAGE user "Reverse a list in Python"
MESSAGE assistant "```python\nxs[::-1]\n```"
```

### 4.5 Build and check (both systems)

```bash
cd ~/ollama-models/gpt-oss-20b-code          # Windows: cd $HOME\ollama-models\gpt-oss-20b-code
ollama create gpt-oss-20b-code -f Modelfile
ollama run gpt-oss-20b-code "hello"
ollama ps                                    # PROCESSOR should say 100% GPU (or close)
ollama show gpt-oss-20b-code --parameters    # confirm num_ctx / num_predict
ollama show gpt-oss:20b --modelfile          # see a base model's template and defaults
```

### 4.6 Rules of thumb

- **Use `num_ctx` for agent work.** If it's too small, the agent forgets things. If it's too big,
  part of the model moves to the CPU and gets much slower. Raise it in steps of 16K and check `ollama ps`.
- **Use `SYSTEM` only for direct chat** (`ollama run`, simple chat apps). Agents replace it.
- **Measure before and after a change.** Use the same task, the same prompt, and `--verbose` timings.

---

## 5. `claude-local`: Claude Code backed by Ollama

Ollama supports the Anthropic Messages API (`/v1/messages`), so Claude Code can use it directly
through environment variables. A wrapper script sets them for that one session, so your normal
cloud `claude` setup stays unchanged.

### 5.1 Install Claude Code

| 🐧 Ubuntu | 🪟 Windows |
|---|---|
| `curl -fsSL https://claude.ai/install.sh \| bash` | Install **Git for Windows** first (Claude Code uses Git Bash for its Bash tool), then in PowerShell: `irm https://claude.ai/install.ps1 \| iex` |
| Config folder: `~/.claude/` | Config folder: `%USERPROFILE%\.claude\` |

On Windows, if Git Bash isn't found automatically, set
`setx CLAUDE_CODE_GIT_BASH_PATH "C:\Program Files\Git\bin\bash.exe"`.

### 5.2 Request flow

```mermaid
sequenceDiagram
    participant U as You
    participant W as claude-local
    participant C as claude (CLI)
    participant P as ollama-tool-proxy :11435
    participant O as Ollama :11434
    U->>W: claude-local -m gpt-oss
    W->>O: GET /api/tags (is it up?)
    W->>P: start if not running
    W->>O: ollama show --parameters → num_ctx, num_predict
    W->>C: claude --model gpt-oss-20b-code --effort medium --tools Bash,Read,Edit,Write
    loop every turn
        C->>P: POST /v1/messages
        P->>O: forward unchanged
        O-->>P: response (may call "Search"/"Open")
        P-->>C: unknown tools → Bash grep/find/sed<br/>and Edit indentation repaired
    end
```

### 5.3 What the wrapper must set (both systems)

| Setting | Value | Why |
|---|---|---|
| `ANTHROPIC_BASE_URL` | `http://127.0.0.1:11435` (proxy) or `http://localhost:11434` (direct) | Sends requests to the local model |
| `ANTHROPIC_AUTH_TOKEN` / `ANTHROPIC_API_KEY` | `ollama` / empty | Ollama ignores the token; an empty key avoids the cloud login |
| `NO_PROXY` | `localhost,127.0.0.1` | A corporate proxy must not intercept local traffic |
| `CLAUDE_CODE_MAX_CONTEXT_TOKENS` | the model's `num_ctx` | Otherwise Claude Code assumes a huge context, never compacts, and Ollama silently drops the oldest messages |
| `CLAUDE_CODE_MAX_OUTPUT_TOKENS` | the model's `num_predict` | Same reason |
| `ANTHROPIC_DEFAULT_OPUS_MODEL`, `..._SONNET_MODEL`, `..._HAIKU_MODEL`, `CLAUDE_CODE_SUBAGENT_MODEL` | the local model | Background tasks and sub-agents must not request a cloud model name from Ollama |
| `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` | `1` | No telemetry or update checks |
| `--effort` | `medium` | `high` makes reasoning models think for 1–2 min per turn; `low` makes more mistakes |
| `--tools` | `Bash,Read,Edit,Write` | Unfamiliar tools confuse small models and use up context |
| `--settings` | `local-settings.json` | Restricted permissions plus the plan-step Stop hook (section 7.5) |

The context and output limits should be **read from the model** (`ollama show <model> --parameters`),
so the Modelfile is the only place they're defined.

### 5.4a 🐧 Ubuntu: `~/.local/bin/claude-local`

The full script is [bin/claude-local](bin/claude-local) (adds a `laguna` alias and restarts the proxy when its code
has changed). The core of it:

```bash
#!/usr/bin/env bash
# Claude Code backed by a local Ollama model.
#   claude-local                 # default model
#   claude-local -m gemma        # alias or any `ollama list` name
#   claude-local -p "..."        # other args go straight to claude
set -euo pipefail

MODEL="${LOCAL_MODEL:-gpt-oss-20b-code}"
if [[ "${1:-}" == "-m" ]]; then MODEL="${2:?-m needs a model}"; shift 2; fi
case "$MODEL" in
  gpt-oss) MODEL="gpt-oss-20b-code" ;;
  gemma)   MODEL="gemma4-12b-code" ;;
esac

OLLAMA_URL="http://localhost:11434"
PROXY_PORT="${LOCAL_PROXY_PORT:-11435}"
export NO_PROXY="localhost,127.0.0.1${NO_PROXY:+,$NO_PROXY}" no_proxy="$NO_PROXY"
export ANTHROPIC_AUTH_TOKEN="ollama" ANTHROPIC_API_KEY=""

curl -sf -m 3 "$OLLAMA_URL/api/tags" >/dev/null || { echo "Ollama not reachable" >&2; exit 1; }

# Optional tool proxy (recommended for gpt-oss); LOCAL_PROXY=0 disables it.
if [[ "${LOCAL_PROXY:-1}" == 1 ]] && command -v ollama-tool-proxy >/dev/null; then
  if ! curl -sf -m 2 "http://127.0.0.1:$PROXY_PORT/api/tags" >/dev/null; then
    mkdir -p ~/.cache
    nohup ollama-tool-proxy --port "$PROXY_PORT" --upstream "$OLLAMA_URL" \
      >>~/.cache/ollama-tool-proxy.log 2>&1 &
    for _ in {1..10}; do
      curl -sf -m 1 "http://127.0.0.1:$PROXY_PORT/api/tags" >/dev/null && break; sleep 0.3
    done
  fi
  export ANTHROPIC_BASE_URL="http://127.0.0.1:$PROXY_PORT"
else
  export ANTHROPIC_BASE_URL="$OLLAMA_URL"
fi

params="$(ollama show "$MODEL" --parameters)" || { echo "No model '$MODEL'" >&2; exit 1; }
ctx="$(awk '$1=="num_ctx"{print $2}' <<<"$params")"
out="$(awk '$1=="num_predict"{print $2}' <<<"$params")"
[[ -z "$ctx" ]] && echo "warning: '$MODEL' sets no num_ctx; use a *-code model" >&2
export CLAUDE_CODE_MAX_CONTEXT_TOKENS="${LOCAL_CTX:-${ctx:-65536}}"
export CLAUDE_CODE_MAX_OUTPUT_TOKENS="${LOCAL_MAX_OUT:-${out:-8192}}"

export ANTHROPIC_DEFAULT_OPUS_MODEL="$MODEL" ANTHROPIC_DEFAULT_SONNET_MODEL="$MODEL" \
       ANTHROPIC_DEFAULT_HAIKU_MODEL="$MODEL" CLAUDE_CODE_SUBAGENT_MODEL="$MODEL"
export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1

effort=(--effort "${LOCAL_EFFORT:-medium}"); for a in "$@"; do [[ $a == --effort* ]] && effort=(); done
tools=(--tools "${LOCAL_TOOLS:-Bash,Read,Edit,Write}"); for a in "$@"; do [[ $a == --tools* ]] && tools=(); done

exec claude --model "$MODEL" "${effort[@]}" "${tools[@]}" \
     --settings "${LOCAL_SETTINGS:-$HOME/.claude/local-settings.json}" "$@"
```

```bash
chmod +x ~/.local/bin/claude-local      # ~/.local/bin must be on PATH
```

### 5.4b 🪟 Windows: `%USERPROFILE%\.local\bin\claude-local.ps1`

The repo version is [bin/windows/claude-local.ps1](bin/windows/claude-local.ps1) (it finds the proxy next to itself). The core of it:

```powershell
# Claude Code backed by a local Ollama model.
#   claude-local                 # default model
#   claude-local -m gemma        # alias or any `ollama list` name
#   claude-local -p "..."        # other args go straight to claude
$ErrorActionPreference = 'Stop'

$model = if ($env:LOCAL_MODEL) { $env:LOCAL_MODEL } else { 'gpt-oss-20b-code' }
$rest  = @($args)
if ($rest.Count -ge 2 -and $rest[0] -eq '-m') {
    $model = $rest[1]
    $rest  = if ($rest.Count -gt 2) { $rest[2..($rest.Count - 1)] } else { @() }
}
switch ($model) { 'gpt-oss' { $model = 'gpt-oss-20b-code' } 'gemma' { $model = 'gemma4-12b-code' } }

$ollamaUrl = 'http://localhost:11434'
$proxyPort = if ($env:LOCAL_PROXY_PORT) { $env:LOCAL_PROXY_PORT } else { '11435' }
$env:NO_PROXY = 'localhost,127.0.0.1'; $env:no_proxy = $env:NO_PROXY
$env:ANTHROPIC_AUTH_TOKEN = 'ollama'; $env:ANTHROPIC_API_KEY = ''

curl.exe -sf -m 3 --noproxy '*' "$ollamaUrl/api/tags" | Out-Null
if ($LASTEXITCODE) { Write-Error 'Ollama not reachable (is the tray app running?)'; exit 1 }

# Optional tool proxy (recommended for gpt-oss); LOCAL_PROXY=0 disables it.
$proxyScript = "$HOME\.local\bin\ollama-tool-proxy.py"
if ($env:LOCAL_PROXY -ne '0' -and (Test-Path $proxyScript)) {
    curl.exe -sf -m 2 --noproxy '*' "http://127.0.0.1:$proxyPort/api/tags" | Out-Null
    if ($LASTEXITCODE) {
        New-Item -ItemType Directory -Force "$HOME\.cache" | Out-Null
        Start-Process py -WindowStyle Hidden -RedirectStandardError "$HOME\.cache\ollama-tool-proxy.log" `
            -ArgumentList '-3', "`"$proxyScript`"", '--port', $proxyPort, '--upstream', $ollamaUrl
        foreach ($i in 1..10) {
            curl.exe -sf -m 1 --noproxy '*' "http://127.0.0.1:$proxyPort/api/tags" | Out-Null
            if (-not $LASTEXITCODE) { break }; Start-Sleep -Milliseconds 300
        }
    }
    $env:ANTHROPIC_BASE_URL = "http://127.0.0.1:$proxyPort"
} else {
    $env:ANTHROPIC_BASE_URL = $ollamaUrl
}

$params = ollama show $model --parameters 2>$null
if ($LASTEXITCODE) { Write-Error "No model '$model' (see: ollama list)"; exit 1 }
$ctx = $null; $out = $null
foreach ($l in $params) {
    if ($l -match '^\s*num_ctx\s+(\d+)')     { $ctx = $Matches[1] }
    if ($l -match '^\s*num_predict\s+(\d+)') { $out = $Matches[1] }
}
if (-not $ctx) { Write-Warning "'$model' sets no num_ctx; use a *-code model" }
$env:CLAUDE_CODE_MAX_CONTEXT_TOKENS = if ($env:LOCAL_CTX) { $env:LOCAL_CTX } elseif ($ctx) { $ctx } else { '65536' }
$env:CLAUDE_CODE_MAX_OUTPUT_TOKENS  = if ($env:LOCAL_MAX_OUT) { $env:LOCAL_MAX_OUT } elseif ($out) { $out } else { '8192' }

$env:ANTHROPIC_DEFAULT_OPUS_MODEL   = $model
$env:ANTHROPIC_DEFAULT_SONNET_MODEL = $model
$env:ANTHROPIC_DEFAULT_HAIKU_MODEL  = $model
$env:CLAUDE_CODE_SUBAGENT_MODEL     = $model
$env:CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC = '1'

$extra = @()
if (-not ($rest | Where-Object { "$_" -like '--effort*' })) {
    $extra += '--effort', $(if ($env:LOCAL_EFFORT) { $env:LOCAL_EFFORT } else { 'medium' }) }
if (-not ($rest | Where-Object { "$_" -like '--tools*' })) {
    $extra += '--tools', $(if ($env:LOCAL_TOOLS) { $env:LOCAL_TOOLS } else { 'Bash,Read,Edit,Write' }) }
$settings = if ($env:LOCAL_SETTINGS) { $env:LOCAL_SETTINGS } else { "$HOME\.claude\local-settings.json" }

& claude --model $model @extra --settings $settings @rest
exit $LASTEXITCODE
```

Make it callable from PowerShell, cmd and Windows Terminal:

```powershell
New-Item -ItemType Directory -Force $HOME\.local\bin | Out-Null
# Shim so `claude-local` works in cmd and without changing the execution policy:
Set-Content $HOME\.local\bin\claude-local.cmd '@powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0claude-local.ps1" %*'
# Add the folder to the user PATH (open a new terminal afterwards):
[Environment]::SetEnvironmentVariable('Path', "$([Environment]::GetEnvironmentVariable('Path','User'));$HOME\.local\bin", 'User')
```

The environment variables are set only for the `claude` process started by the script.
Your normal `claude` keeps working with the cloud.

### 5.5 The tool proxy (needed for gpt-oss models)

gpt-oss was trained with built-in `browser.search/find/open` tools, so it keeps calling `Search`,
`Find`, `Open`, `Grep` and `Glob` even when they aren't offered. Without the proxy, each of those
calls costs a wasted turn.

**What the proxy does** (Python standard library, `ThreadingHTTPServer`, about 250 lines):

1. Listens on `127.0.0.1:11435` and forwards every request to Ollama unchanged
   (both streaming SSE and non-streaming responses).
2. In a `/v1/messages` response, rewrites any `tool_use` whose name **isn't in the request's
   `tools` list** into a `Bash` call:
   - `open` / `view` / `read_file` + path → `cat -n FILE | sed -n 'START,+199p'`
   - a search for something that looks like a file name or contains `*` → `find PATH -name PATTERN | head -50`
   - a text search → `grep -rnF --exclude-dir=.git -- QUERY PATH | head -50`
   - anything else → `echo "There is no X tool. Available tools: ..."`
3. Repairs an `Edit` whose `old_string` fails only because of indentation, by matching it
   against the file on disk.
4. Logs one line per rewrite to stderr.

| | 🐧 Ubuntu | 🪟 Windows |
|---|---|---|
| Location | `~/.local/bin/ollama-tool-proxy` (executable, `#!/usr/bin/env python3`) | `%USERPROFILE%\.local\bin\ollama-tool-proxy.py` |
| Python | System `python3` | Python 3 from python.org (`py` launcher) |
| Log | `~/.cache/ollama-tool-proxy.log` | `%USERPROFILE%\.cache\ollama-tool-proxy.log` |

The proxy only matters for models that call tools they weren't given. Gemma- and Qwen-based
models usually work without it (`LOCAL_PROXY=0`).

---

## 6. GitHub Copilot with a local model

There are two Copilot front ends. They use the same agent files (section 7.6) but find local
models in different ways:

| | VS Code Copilot Chat (6.1) | Copilot CLI, `copilot` in a terminal (6.2) |
|---|---|---|
| How it reaches Ollama | The **Ollama** VS Code extension | Built in: a model provider in `~/.copilot/providers.json` |
| Model name in an agent's `model:` | `ollama-models/<model>`, e.g. `ollama-models/gpt-oss-20b-code:latest` | `<provider>/<model>`, e.g. `ollama/gpt-oss-20b-code:latest` |

If an agent lists no name the front end knows, Copilot quietly falls back to the current model, so
**Local Implementer** ends up on a cloud model (e.g. Sonnet). The shipped
`local-implementer.agent.md` lists both kinds of name; each front end uses the first one it knows.

### 6.1 VS Code Copilot Chat

1. Install the **Ollama** extension in VS Code. Your local models then show up in the Copilot
   Chat model picker (e.g. as `ollama-models/<name>`). Note the exact names; you need them in section 7.6.
2. Behind a corporate proxy, keep local traffic away from it in VS Code `settings.json`:
   ```json
   "http.noProxy": ["localhost", "127.0.0.1"]
   ```

| | 🐧 Ubuntu | 🪟 Windows |
|---|---|---|
| VS Code user settings | `~/.config/Code/User/settings.json` | `%APPDATA%\Code\User\settings.json` |
| Terminal for agent commands | bash (default) | Set **Git Bash** as default: `"terminal.integrated.defaultProfile.windows": "Git Bash"`. The role prompts use bash syntax (`cd X && ...`, `grep -n`) |

### 6.2 Copilot CLI

The Copilot CLI doesn't use the VS Code extension. It talks to Ollama's OpenAI-compatible endpoint
(`http://127.0.0.1:11434/v1`) itself, as a **bring-your-own-model (BYOK)** provider. GitHub-hosted
models stay available next to it, so the planner and reviewer agents still run in the cloud while
the implementer runs locally. Local models don't use Copilot credits.

The installers copy `copilot/providers.json` to `~/.copilot/providers.json`. It defines one provider
called `ollama` and the two `*-code` models the implementer uses:

```json
{
  "providers": [
    { "name": "ollama", "type": "openai", "baseUrl": "http://127.0.0.1:11434/v1", "modelProvider": "ollama" }
  ],
  "models": [
    { "id": "gpt-oss-20b-code:latest", "provider": "ollama", "maxPromptTokens": 56000, "maxOutputTokens": 8000 },
    { "id": "gemma4-12b-code:latest",  "provider": "ollama", "maxPromptTokens": 56000, "maxOutputTokens": 8000 }
  ]
}
```

- **The model ID is `<provider name>/<id>`**: `ollama/gpt-oss-20b-code:latest`. You use it in
  `--model`, `COPILOT_MODEL` and an agent's `model:` list.
- **Set `maxPromptTokens` + `maxOutputTokens` to fit `num_ctx`** (65536 in our Modelfiles). For a
  model it doesn't know, the CLI assumes 128K, so it would overfill the context before compacting.
- **To add a model** (e.g. `laguna-xs-2.1-code:latest`), add a `models` entry, or run `/model` in
  the CLI: Ollama models appear under **"Local and self-hosted"**, and selecting one saves it to
  `providers.json`. If you added models that way instead of using the shipped file, check the
  provider name `/model` shows and use it in the agent's `model:` line.
- **Don't use the `COPILOT_PROVIDER_BASE_URL` / `COPILOT_MODEL` environment variables** for this
  setup. They send *every* request, planner and reviewer included, to that one provider.
- The installer **skips** an existing `providers.json` that differs. Copy the `ollama` provider and
  the two model entries into your file by hand (or use `FORCE=1` / `-Force` to replace it).
- **Updating an older install:** the installer also skips `local-implementer.agent.md` if your copy
  differs, so the old one (VS Code names only) stays. Re-run with `FORCE=1` / `-Force`, or add the
  `ollama/...` names to its `model:` line yourself. An agent in `~/.copilot/agents/` overrides one
  with the same name in a repo's `.github/agents/`.

#### 6.2a 🐧 Ubuntu

```bash
npm install -g @github/copilot          # needs a recent Node.js; or see GitHub's install docs
copilot                                  # first start: run /login, then /config model to pick a
                                         # cloud default (e.g. Claude Sonnet), then /exit
./install.sh                             # copies the agents and ~/.copilot/providers.json
copilot --model ollama/gpt-oss-20b-code:latest -p "say hi"   # local model answers
```

| | 🐧 Ubuntu |
|---|---|
| Providers file | `~/.copilot/providers.json` |
| Agents | `~/.copilot/agents/` |
| Shell for agent commands | bash, so the role prompts work as written |
| Ollama address | `http://127.0.0.1:11434`; another local port: set `OLLAMA_HOST` before starting `copilot` |

#### 6.2b 🪟 Windows

```powershell
winget install GitHub.Copilot           # or: npm install -g @github/copilot
winget install Microsoft.PowerShell     # PowerShell 7 (pwsh); the CLI runs agent commands in it
copilot                                  # first start: /login, then /config model (cloud default), /exit
powershell -ExecutionPolicy Bypass -File .\install.ps1     # agents + %USERPROFILE%\.copilot\providers.json
copilot --model ollama/gpt-oss-20b-code:latest -p "say hi"
```

On Windows the CLI runs the agent's shell commands in **PowerShell** (`pwsh`), not Git Bash. The role
prompts are written for bash:

- `cd X && ...` works in PowerShell 7. It does **not** work in Windows PowerShell 5.1, which is
  why the CLI needs `pwsh`.
- `plan-step` works, through `plan-step.cmd`. Its Verify commands still run in Git Bash (section 7.3).
- `grep -n` isn't a PowerShell command. Put Git for Windows' tools on the **end** of your user `PATH`
  so it exists. Because they go at the end, the Windows `find` and `sort` still come first:

  ```powershell
  $u = [Environment]::GetEnvironmentVariable('Path','User')
  [Environment]::SetEnvironmentVariable('Path', "$u;C:\Program Files\Git\usr\bin", 'User')   # new terminal afterwards
  ```

| | 🪟 Windows |
|---|---|
| Providers file | `%USERPROFILE%\.copilot\providers.json` |
| Agents | `%USERPROFILE%\.copilot\agents\` |
| Shell for agent commands | PowerShell 7 (`pwsh`), plus Git's `usr\bin` on `PATH` for `grep` |
| Ollama address | `http://127.0.0.1:11434`; another local port: `setx OLLAMA_HOST 127.0.0.1:<port>` |

#### 6.2c Check it (both systems)

```text
copilot --model ollama/gpt-oss-20b-code:latest -p "Reply OK and name your model"   # → ollama/gpt-oss-20b-code:latest
copilot
> /agent local-implementer
 ● Model changed from GitHub Copilot • Claude Sonnet 5.5 to ollama/gpt-oss-20b-code:latest
```

If you see `Could not apply preferred model for Local Implementer: None of the agent's preferred
models are available; using the current model` instead, no name in the agent's `model:` list
matches `providers.json`: compare it with what `/model` shows.

---

## 7. The Planner → Implementer → Reviewer split

### 7.1 Why

A 20B local model with 64K context is good at *"make this test pass by editing these 2 files"*
and bad at *"design this feature"*. A cloud model is the other way round, and expensive per turn.

| Role | Runs on | Cost | Job |
|---|---|---|---|
| **Planner** | Cloud model | Low, one pass | Reads the code, decides the design, writes **tests** and a short **PLAN.md**, locks the tests |
| **Implementer** | Local model | Free, many turns | Implements one step at a time; `plan-step verify` decides whether a step passes |
| **Reviewer** | Cloud model | Low, one pass | Compares the code against the plan, fixes ≤5 lines, sends everything else back as new steps |

### 7.2 The loop

```mermaid
flowchart TD
    A["Task"] --> B["Planner (cloud)<br/>/plan-for-local &lt;task&gt;"]
    B --> C["Tests on disk<br/>plan-step lock tests/*"]
    B --> D["PLAN.md<br/>Context · Interfaces · Review focus · Steps · Done when"]
    C & D --> E["Implementer (local)<br/>claude-local → /execute-plan [folder]"]
    E --> F["plan-step next"]
    F --> G["Edit code for ONE step"]
    G --> H["plan-step verify"]
    H -- PASS: tick [x] --> F
    H -- "FAIL (< 4 tries, < 12 min)" --> G
    H -- "limit hit" --> X["plan-step block 'reason'<br/>step marked [!]"]
    F -- "all ticked" --> Y["plan-step done"]
    X & Y --> R["Reviewer (cloud)<br/>/review-local [folder]"]
    R -- "all good" --> Z["Delete PLAN.md + .plan/"]
    R -- "problems: append Fix steps,<br/>rewrite [!] steps smaller" --> E
```

### 7.3 `plan-step`: the referee

`plan-step` is what makes this work with a weak model. **The model never ticks a step itself.**
It's a single Python script (standard library only) that reads `PLAN.md` from the current folder,
the nearest parent folder, or `--plan <folder>` / env `PLAN_STEP_PLAN`, and keeps its state in
`.plan/` next to it.

| Command | Who uses it | What it does |
|---|---|---|
| `plan-step lock FILE...` | Planner | Stores SHA-256 hashes (and copies) of the test files in `.plan/` |
| `plan-step next` | Implementer | Prints Context + Interfaces + the **one** current step, the absolute plan folder, and the time budget |
| `plan-step verify` | Implementer | Fails if a locked file changed; otherwise runs the step's `Verify:` command with `bash -c` in the plan folder (300 s timeout). Exit code 0 → step marked `[x]` |
| `plan-step block "why"` | Implementer | Marks the step `[!]` and appends the reason to `## Notes from executor` |
| `plan-step done` | Implementer / Reviewer | Runs the `Done when` command and checks the locks again |
| `plan-step status` | Reviewer | Lists the steps and their state |
| `plan-step restore` | Anyone | Puts locked files back to the planner's version |

Limits: 4 failed verifies, or 12 minutes per step (env `PLAN_STEP_MINUTES`) → the step is blocked
automatically and the output says `STOP`.

**Step format** (the parser looks for `- [ ] N. title` and an indented `Verify:` line in backticks):

```markdown
- [ ] 3. Add retry to fetch()
  - Files: `client.py`
  - Do: wrap the request in up to 3 retries with 0.5 s backoff (see Interfaces)
  - Verify: `python3 -m pytest tests/test_client.py -k retry -q`
```

Marks: `[ ]` todo · `[x]` verified · `[!]` blocked.

#### Installing `plan-step`

The installers do this. By hand:

**🐧 Ubuntu.** Install it without the `.py` extension:

```bash
install -m 755 bin/plan-step.py ~/.local/bin/plan-step
install -m 755 bin/plan-step-stop-hook.py ~/.local/bin/plan-step-stop-hook
plan-step status          # "no PLAN.md" means it's installed
```

**🪟 Windows.** Keep the `.py` extension and add the two shims from `bin/windows/`, so the command
works both in Git Bash (where Claude Code and Copilot agents run commands) and in PowerShell/cmd:

```powershell
$bin = "$HOME\.local\bin"
Copy-Item bin\plan-step.py, bin\plan-step-stop-hook.py, bin\windows\plan-step, bin\windows\plan-step.cmd $bin
```

> **Windows: which `bash` runs the Verify commands.** A bare `bash` on Windows may be WSL's
> (`C:\Windows\System32\bash.exe`). `plan-step` therefore uses, in order: `PLAN_STEP_BASH`,
> `CLAUDE_CODE_GIT_BASH_PATH`, then Git for Windows' default `bash.exe` locations. It also prints
> paths with forward slashes (`cd C:/Users/...`), because Git Bash removes backslashes.
>
> Write `Verify:` commands that work in Git Bash: use `python` (or `py -3`) rather than `python3`
> if only the python.org installer is present, and avoid Linux-only tools.

### 7.4 File layout

| | 🐧 Ubuntu | 🪟 Windows |
|---|---|---|
| Helper scripts | `~/.local/bin/` | `%USERPROFILE%\.local\bin\` |
| Claude Code slash commands | `~/.claude/commands/` | `%USERPROFILE%\.claude\commands\` |
| Claude Code local-only settings | `~/.claude/local-settings.json` | `%USERPROFILE%\.claude\local-settings.json` |
| Copilot custom agents (all projects) | `~/.copilot/agents/` | `%USERPROFILE%\.copilot\agents\` |
| Copilot custom agents (one repo, shared with the team) | `.github/agents/` in the repo | same |
| Copilot CLI model providers (Ollama) | `~/.copilot/providers.json` | `%USERPROFILE%\.copilot\providers.json` |

```
.claude/commands/
├── plan-for-local.md   # run in normal (cloud) `claude`
├── execute-plan.md     # run in `claude-local`
└── review-local.md     # run in normal (cloud) `claude`

.copilot/
├── agents/
│   ├── local-planner.agent.md      # cloud model
│   ├── local-implementer.agent.md  # local Ollama model
│   └── local-reviewer.agent.md     # cloud model
└── providers.json                  # Copilot CLI only: the Ollama provider + models (section 6.2)
```

### 7.5 Claude Code: slash commands and settings

The complete files are in `claude/commands/` and `claude/local-settings*.json`. The versions below
are shortened to show the structure.

`disable-model-invocation: true` means only you can start a command; the model can't call it by
itself. `$ARGUMENTS` is whatever you type after the command.

**`plan-for-local.md`**, the planner:

````markdown
---
description: Investigate a task and write PLAN.md + tests for the local model to implement (run in cloud claude)
argument-hint: <what to build or fix>
disable-model-invocation: true
---
Task: $ARGUMENTS

You are the PLANNER. The point of this workflow is to save cloud tokens: a local model
(~20B, 64K context) writes the code; you only make the decisions it can't make.
It sees PLAN.md one step at a time via `plan-step next`, never this conversation.

## Hard limits
- Do NOT write the implementation: not in files, not in PLAN.md, not in a scratch folder.
- Investigate cheaply: read the relevant files, run at most a few one-line probes.
- PLAN.md: roughly 60-150 lines. You MAY write test files, exact signatures and constants,
  and at most ~10 lines for an algorithm the local model is likely to get wrong (say why).

## What you produce
1. Tests first, on disk (short, behaviour-focused, no network/hardware: use fakes).
   Then run `plan-step lock <test files>`.
2. PLAN.md in exactly this format:

```markdown
# Plan: <one-line goal>
## Context
<5-10 lines: what exists, chosen approach and why, constraints, where tests are>
## Interfaces
<every file/function/class/endpoint: exact signature, inputs, return shape, behaviour.
 What is created once vs per call, timeouts, thread counts.>
## Review focus
<3-5 failure modes a real user will hit, one line each with expected behaviour; each has a test>
## Steps
- [ ] 1. <title>
  - Files: `path`
  - Do: <what, referencing Interfaces; no code bodies>
  - Verify: `<one command; exit 0 = pass>`
## Done when
`<one command; exit 0 = pass>`
## Notes from executor
```

Rules for steps:
- 3-8 steps, 1-2 files each; each Verify passes ONLY when the step is really done and tests
  behaviour (not "compiles"/"exists"). Runs from the PLAN.md folder via `bash -c`, no backticks,
  under a minute, no servers left running (start in background, test, kill by PID).
- Prefer "create file X" or appends over edits in the middle of files.
- Mechanical rewrites of anything over ~80 lines: a locked `stepN.sh` does it; the step says
  "run `bash stepN.sh`".
- Target file over ~300 lines: split into part files (≤120 lines, one per step) joined by a
  locked `assemble.sh` before every Verify.
- One plan = one implementer session. Hardware/live checks go last with a 3x timeout.
- No "etc.", "as needed", "handle edge cases": name each case.

3. Self-check (requirements ↔ steps, names identical everywhere, each Review focus line tested,
   no function bodies). Then list the step titles and locked files, and tell the user:
   run `claude-local`, then `/execute-plan [folder]`.
````

**`execute-plan.md`**, the implementer. It is written for a weak model, so it is very explicit:

```markdown
---
description: Implement PLAN.md one step at a time with plan-step (run in claude-local)
argument-hint: "[plan folder, if PLAN.md is not in the current folder]"
disable-model-invocation: true
---
Plan folder: "$ARGUMENTS". If not empty, run every command as `plan-step --plan $ARGUMENTS <cmd>`.

ONE PLAN PER SESSION: if this conversation already worked on another plan, tell the user to
start a fresh `claude-local` (or /clear). Your context is too small for two plans.

You are the IMPLEMENTER. A planner already decided what to build; you write the code.
Use only Bash, Read, Edit and Write. There is NO Search, Find, Open or Browse tool: find text with
`grep -n "pattern" <file>` and list files with `ls`, both in Bash. Read takes `file_path`
(absolute) and optionally `offset` and `limit`. Read only the files the step names.

Loop:
1. Run `plan-step next`. It shows the context, interfaces and your ONE step.
   Never read or edit PLAN.md yourself.
2. Read the files the step names; implement exactly that, with names from Interfaces. Nothing extra.
3. Run `plan-step verify`.
   - PASS → back to 1.  FAIL → read the error, fix YOUR code, verify again.
   - STOP → `plan-step block "<what fails, key error line, what you tried>"` and end your turn.
4. When all steps are ticked, run `plan-step done` and report the result.

Editing rules:
- Write every function complete the first time. No stubs, placeholders or TODO bodies.
- Files under ~120 lines: Read, then Write the WHOLE file back, keeping every unchanged line.
- Larger files: Edit with a short, unique old_string. Never rewrite them, never use replace_all.
- The same change in several places: one Edit per place, including a line that differs at each place.
- Line numbers shown by Read are NOT part of the file. Copy indentation exactly.
- Change only what the step requires. Never reformat, re-quote, re-indent, reorder or rename.
- If a step says "run `bash stepN.sh`", run exactly that.
- Every shell command (except plan-step) starts with `cd <plan folder> && ` (absolute path from
  `plan-step next`). "Not found" means wrong folder: add the cd, don't search.
- Run tests ONLY via `plan-step verify`. Never edit tests, shared helpers or stepN.sh files.
- Don't delete code from earlier steps (verify re-runs their checks). No sub-agents.

Finish with a short summary taken only from plan-step output: steps ticked, any blocked step with
its key error line, and the `plan-step done` result. If a step is blocked, say so first.
```

**`review-local.md`**, the reviewer:

```markdown
---
description: Check the local model's work against PLAN.md and send fixes back to it (run in cloud claude)
argument-hint: "[plan folder, if PLAN.md is not in the current folder]"
disable-model-invocation: true
---
Plan folder: "$ARGUMENTS". If not empty, use `plan-step --plan $ARGUMENTS <cmd>` and read files
relative to that folder.

You are the REVIEWER. Keep this cheap: the local model does the fixing, not you.
1. Run `plan-step status` and `plan-step done`. Read "## Notes from executor" in PLAN.md.
2. Read the changed files (`git diff` / `git status`, or the files named in Interfaces). Check them
   against Interfaces, Context and Review focus: missing functions or entry points, expensive
   objects created per call, code in the wrong place, code from earlier steps removed, required
   behaviour without a test, security problems.
3. All good → say so and suggest deleting PLAN.md and .plan/.
   Problems → fix at most ~5 lines of obvious slips yourself. For everything else append
   `- [ ] N. Fix: ...` steps (exact file, what is wrong, what it must do, a Verify that fails
   until fixed; add and `plan-step lock` a test if needed). Rewrite blocked `[!]` steps smaller
   and reset them to `[ ]`. Then tell the user to run `/execute-plan` in claude-local again.
4. Report in a few lines: what passed, what you sent back, and why.
```

**`local-settings.json`**: permissions that enforce the roles in `claude-local` sessions only:

```json
{
  "permissions": {
    "defaultMode": "default",
    "allow": [
      "Read", "Glob", "Grep",
      "Bash(plan-step next)", "Bash(plan-step verify)", "Bash(plan-step status)",
      "Bash(plan-step done)", "Bash(plan-step block *)", "Bash(plan-step --plan *)",
      "Bash(bash step*.sh)", "Bash(bash assemble.sh)"
    ],
    "deny": [
      "Read(~/.ssh/**)", "Read(**/.env)", "Read(**/.env.*)", "Read(**/secrets.*)",
      "WebSearch", "Agent", "Skill",
      "Edit(**/PLAN.md)", "Edit(**/.plan/**)",
      "Bash(plan-step lock *)", "Bash(plan-step --plan * lock *)",
      "Edit(**/tests/**)", "Edit(**/*.test.*)", "Edit(**/test_*.py)", "Edit(**/step*.sh)"
    ]
  },
  "hooks": {
    "Stop": [{ "hooks": [{ "type": "command", "command": "<STOP-HOOK-COMMAND>", "timeout": 10 }] }]
  }
}
```

| | `<STOP-HOOK-COMMAND>` |
|---|---|
| 🐧 Ubuntu | `~/.local/bin/plan-step-stop-hook` |
| 🪟 Windows | `py -3 C:/Users/<you>/.local/bin/plan-step-stop-hook.py` (forward slashes; hooks run through Git Bash) |

Adjust the `Edit(...)` deny patterns to match where your project keeps its tests.

**The Stop hook** (`plan-step-stop-hook`, about 60 lines of Python): Claude Code sends it JSON on
stdin when the model tries to end its turn. It finds the active plan (the last
`plan-step --plan X` or `/execute-plan X` in the transcript, or the nearest `PLAN.md` above `cwd`).
If a step is still neither `[x]` nor `[!]`, it prints a message and exits with **code 2**, which
makes Claude Code tell the model to continue. If `stop_hook_active` is true it exits 0, so it
can't loop forever.

### 7.6 Copilot custom agents (VS Code and CLI)

These are the same three roles, as `*.agent.md` files (complete versions in `copilot/agents/`).
VS Code Copilot Chat and the Copilot CLI both read them from `~/.copilot/agents/`.
The frontmatter picks the model and tools for each role:

```yaml
# local-planner.agent.md
---
name: Local Planner
description: Investigate a task and write PLAN.md + locked tests for the local model. Does not implement.
tools: ['read', 'search', 'edit', 'execute']
model: ['claude-sonnet-5.5', 'auto']          # any strong cloud model available to you
model-policy: preferred
---
```

```yaml
# local-implementer.agent.md
---
name: Local Implementer
description: Implement PLAN.md one step at a time with plan-step, on a local Ollama model.
tools: ['read', 'edit', 'execute']            # no 'search': it grep's in the terminal instead
# First available wins. ollama-models/... = VS Code Ollama extension; ollama/... = Copilot CLI (providers.json).
model: ['ollama-models/gpt-oss-20b-code:latest', 'ollama-models/gemma4-12b-code:latest', 'ollama/gpt-oss-20b-code:latest', 'ollama/gemma4-12b-code:latest']
model-policy: preferred
reasoning-effort: medium
disable-model-invocation: true
---
```

```yaml
# local-reviewer.agent.md
---
name: Local Reviewer
description: Check the local model's work against PLAN.md; fix tiny slips, send everything else back as fix steps.
tools: ['read', 'search', 'edit', 'execute']
model: ['claude-sonnet-5.5', 'auto']
model-policy: preferred
---
```

**Model names differ between the two front ends** (section 6): VS Code knows the extension's
`ollama-models/...` names, the CLI knows `<provider>/<model>` from `providers.json`. With
`model-policy: preferred` each one takes the first name it knows, so one file serves both. If you
rename the provider or the models, update this list, or the implementer silently runs on the cloud model.

The **bodies** are the same as the Claude Code commands in 7.5, with these changes:

- **No `$ARGUMENTS`.** The user's chat message is the task (planner) or names the plan folder (implementer and reviewer).
  The implementer should say: *"If the message names a folder, use `plan-step --plan <folder>`;
  if it names none and `plan-step` says 'no PLAN.md', ask which folder."*
- **Tool names:** "terminal / file reading / file editing" instead of Bash/Read/Edit/Write.
- **Handover:** each agent ends by naming the next agent: planner → *"switch to Local Implementer
  in a NEW chat and send the plan folder (or 'go')"*, implementer → *"switch to Local Reviewer"*,
  reviewer → *"run Local Implementer again"* when it added fix steps.
- **No permission file:** Copilot has nothing like `local-settings.json`, so "never edit
  tests" is enforced only by `plan-step`'s hash check (verify fails until `plan-step restore`).

### 7.7 Using it day to day

**Claude Code (both systems):**

```text
cd my-project
claude                                   # cloud
> /plan-for-local add retry and timeout handling to the REST client
> /exit
claude-local                             # local model
> /execute-plan                          # or: /execute-plan plans/01_retry
> /exit
claude                                   # cloud
> /review-local
# if fix steps were added → claude-local, /execute-plan again
```

**VS Code Copilot:** choose **Local Planner** → describe the task → **new chat**, choose **Local
Implementer** → send the plan folder or "go" → choose **Local Reviewer** → repeat if fix steps were
added.

**Copilot CLI (both systems):**

```text
cd my-project
copilot --agent local-planner            # cloud
> add retry and timeout handling to the REST client
> /exit
copilot --agent local-implementer        # local model: "Model changed ... to ollama/gpt-oss-20b-code:latest"
> plans/01_retry                         # or: go
> /exit
copilot --agent local-reviewer           # cloud
> plans/01_retry
# if fix steps were added → copilot --agent local-implementer again
```

Inside a running session, `/agent local-implementer` switches agent (and model) too, but a fresh
session per role keeps the local model's 64K context clean. `--agent` takes the file name
(`local-implementer`), not the display name.

**Several plans:** use one folder per plan (each with its own `PLAN.md` and `.plan/`), lock them
with `plan-step --plan <folder> lock ...`, give the planner at most 3–5 plans per chat, and use
**one implementer session per plan**.

### 7.8 What makes a good plan for a ~20B model

| Do | Avoid |
|---|---|
| Verify commands that test behaviour (exit code) | "file compiles" / "function exists" checks |
| Exact signatures, JSON keys, ports, paths | "handle edge cases as needed" |
| Say what is created once vs per call | Leaving the local model to diagnose "it's slow" |
| A locked `stepN.sh` for mechanical rewrites over 80 lines | Asking the model to retype long files |
| Files over 300 lines split into parts + a locked `assemble.sh` | Edits in the middle of large files |
| Hardware or live checks as the **last** step, with 3× timeout | Gating early steps on real devices |

---

## 8. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `Ollama not reachable` | 🐧 `systemctl status ollama` · 🪟 is the tray app running? Both: `NO_PROXY` must include localhost |
| Settings have no effect | 🐧 `daemon-reload` + restart the service · 🪟 quit and restart the tray app, open a new terminal after `setx` |
| The model forgets early context, no compaction | The model has no `num_ctx`: use a `-code` version |
| Very slow, `ollama ps` shows a CPU/GPU split | Lower `num_ctx`, use `OLLAMA_KV_CACHE_TYPE=q8_0`, or a smaller model |
| "No such tool available: Search" | Proxy not running: check its log and `LOCAL_PROXY` |
| Each turn takes 1–2 min of reasoning | Use `--effort medium` or `LOCAL_EFFORT=low` |
| `FAIL: locked test files were changed` | `plan-step restore`, then fix the code instead |
| A step keeps failing and gets blocked | Expected: run the reviewer; it splits the step |
| 🪟 `claude-local.ps1 cannot be loaded` | Use the `.cmd` shim, or `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| 🪟 `plan-step: command not found` in Git Bash | The extensionless bash shim is missing, or has CRLF line endings |
| 🪟 Verify fails with WSL or path errors | `bash` resolved to WSL; run from Git Bash (see 7.3) |
| 🪟 Copilot agent commands fail (`&&`, `grep`) | VS Code: set Git Bash as the default terminal (6.1) · CLI: install PowerShell 7 and put Git's `usr\bin` on `PATH` (6.2b) |
| Copilot CLI: `/agent local-implementer` stays on Sonnet / "None of the agent's preferred models are available" | The agent's `model:` names don't match `providers.json`: use `ollama/<model>` (provider name + `/` + id) and check with `/model` (6.2) |
| Copilot CLI: still on Sonnet after fixing the agent in `.github/agents/` | An older `local-implementer.agent.md` in `~/.copilot/agents/` overrides it: update or delete that copy |
| Copilot CLI: "No supported model available" | No default model set: run `/config model` and pick a cloud model, or start with `--model` |
| Copilot CLI: local model loses track / context errors | `maxPromptTokens` + `maxOutputTokens` in `providers.json` must fit the Modelfile's `num_ctx` |
| Requests time out behind a corporate proxy | `NO_PROXY` / VS Code `http.noProxy` for localhost |

---

## 9. Setup checklists

### 🐧 Ubuntu

- [ ] NVIDIA driver installed, `nvidia-smi` works
- [ ] Ollama installed, `override.conf` applied, service restarted
- [ ] Base models pulled, `-code` models created from Modelfiles, `ollama ps` shows GPU
- [ ] Claude Code installed; `~/.local/bin` on `PATH`
- [ ] `./install.sh --models` (scripts, commands, agents, `local-settings.json`, `*-code` models)
- [ ] (VS Code Copilot) Ollama extension installed; agent model names match the model picker
- [ ] (Copilot CLI) `copilot` installed, `/login`, cloud default set with `/config model`; `~/.copilot/providers.json` in place;
      `copilot --model ollama/gpt-oss-20b-code:latest -p "say hi"` answers
- [ ] Test: `claude-local -p "say hi"`, then a small plan from start to finish

### 🪟 Windows

- [ ] NVIDIA driver installed, `nvidia-smi` works
- [ ] Ollama installed, `setx` variables set, tray app restarted
- [ ] Base models pulled, `-code` models created from Modelfiles, `ollama ps` shows GPU
- [ ] Git for Windows + Python 3 (python.org, with the `py` launcher) installed
- [ ] Claude Code installed
- [ ] `install.ps1 -Models` (scripts, shims, commands, agents, `local-settings.json`, `*-code` models, `PATH`)
- [ ] New terminal opened; `claude-local`, `plan-step` (PowerShell) and `plan-step` (Git Bash) all found
- [ ] (VS Code Copilot) Ollama extension; Git Bash as default terminal; agent model names match the model picker
- [ ] (Copilot CLI) `copilot` + PowerShell 7 installed, `/login`, cloud default set with `/config model`;
      `%USERPROFILE%\.copilot\providers.json` in place; Git's `usr\bin` on `PATH`;
      `copilot --model ollama/gpt-oss-20b-code:latest -p "say hi"` answers
- [ ] Test: `claude-local -p "say hi"`, then a small plan from start to finish
