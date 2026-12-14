#!/usr/bin/env bash
# Install the local LLM coding setup for the current user (Ubuntu / Linux).
#
#   ./install.sh            # install scripts, Claude commands, Copilot agents + providers.json, local-settings.json
#   ./install.sh --models   # also build the *-code Ollama models (base models must be pulled first)
#   FORCE=1 ./install.sh    # overwrite files that already exist and differ
set -euo pipefail
cd "$(dirname "$0")"

BIN="$HOME/.local/bin"
FORCE="${FORCE:-0}"

put() {  # put SRC DST [MODE]
  local src="$1" dst="$2" mode="${3:-644}"
  mkdir -p "$(dirname "$dst")"
  if [[ -e "$dst" ]] && ! cmp -s "$src" "$dst" && [[ "$FORCE" != 1 ]]; then
    echo "skip   $dst (exists and differs; FORCE=1 to overwrite)"
    return
  fi
  install -m "$mode" "$src" "$dst"
  echo "ok     $dst"
}

put bin/claude-local             "$BIN/claude-local"          755
put bin/ollama-tool-proxy.py     "$BIN/ollama-tool-proxy"     755
put bin/plan-step.py             "$BIN/plan-step"             755
put bin/plan-step-stop-hook.py   "$BIN/plan-step-stop-hook"   755

for f in claude/commands/*.md; do put "$f" "$HOME/.claude/commands/$(basename "$f")"; done
for f in copilot/agents/*.md;  do put "$f" "$HOME/.copilot/agents/$(basename "$f")"; done
put claude/local-settings.json "$HOME/.claude/local-settings.json"
put copilot/providers.json    "$HOME/.copilot/providers.json"   # Copilot CLI: Ollama models (section 6.2)

if [[ "${1:-}" == "--models" ]]; then
  for dir in modelfiles/*/; do
    name="$(basename "$dir")"
    base="$(awk '$1=="FROM"{print $2; exit}' "$dir/Modelfile")"
    if ollama show "$base" >/dev/null 2>&1; then
      ollama create "$name" -f "$dir/Modelfile" >/dev/null && echo "model  $name (from $base)"
    else
      echo "skip   model $name: base '$base' not pulled (ollama pull $base)"
    fi
  done
fi

case ":$PATH:" in
  *":$BIN:"*) ;;
  *) echo; echo "NOTE: $BIN is not on PATH. Add to ~/.bashrc:  export PATH=\"\$HOME/.local/bin:\$PATH\"" ;;
esac
command -v python3 >/dev/null || echo "NOTE: python3 not found; plan-step and the proxy need it."
command -v claude  >/dev/null || echo "NOTE: claude not found; install Claude Code first."
command -v ollama  >/dev/null || echo "NOTE: ollama not found; install Ollama first."
command -v copilot >/dev/null || echo "NOTE: copilot not found (only needed for the Copilot CLI route, section 6.2)."
