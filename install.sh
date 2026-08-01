#!/usr/bin/env bash
# amcli installer — installs the `amaran` CLI (venv + pip + ~/.local/bin)
# and links the agent skill into local agent skill dirs.
#
# Run from a clone:  ./install.sh     (safe to re-run: updates + re-links)
#
# To install just the agent skill without cloning, use the skills.sh CLI
# instead:  npx skills add R44VC0RP/amcli
set -euo pipefail

REPO_URL="https://github.com/R44VC0RP/amcli.git"
INSTALL_DIR="${AMCLI_DIR:-$HOME/.local/share/amcli}"
BIN_DIR="$HOME/.local/bin"

# 1. Get the repo (use the current clone if run from one, else clone/update).
if [ -f "$(dirname "${BASH_SOURCE[0]:-$0}")/pyproject.toml" ]; then
  INSTALL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
  echo "using existing repo: $INSTALL_DIR"
elif [ -d "$INSTALL_DIR/.git" ]; then
  echo "updating $INSTALL_DIR"
  git -C "$INSTALL_DIR" pull --ff-only -q
else
  echo "cloning → $INSTALL_DIR"
  git clone --depth 1 "$REPO_URL" "$INSTALL_DIR"
fi
cd "$INSTALL_DIR"

# 2. Install the CLI.
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q -e .
mkdir -p "$BIN_DIR"
ln -sf "$INSTALL_DIR/.venv/bin/amaran" "$BIN_DIR/amaran"
echo "amaran CLI → $BIN_DIR/amaran"
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) echo "note: $BIN_DIR is not in your PATH — add it or call $BIN_DIR/amaran directly" ;;
esac

# 3. Link the skill wherever agents look for skills.
linked=0
for skills_dir in "$HOME/.config/opencode/skills" "$HOME/.claude/skills"; do
  if [ -d "$skills_dir" ]; then
    ln -sfn "$INSTALL_DIR" "$skills_dir/amaran-lights"
    echo "skill linked → $skills_dir/amaran-lights"
    linked=1
  fi
done
[ "$linked" -eq 1 ] || echo "note: no agent skills dir found; link $INSTALL_DIR into your agent's skills path manually"

# 4. One-time key import if the desktop app is present and not yet configured.
if [ -d "$HOME/Library/Application Support/amaran Desktop" ] && [ ! -f "$HOME/.config/amaran/lights.json" ]; then
  echo "importing mesh keys from the amaran Desktop database..."
  "$BIN_DIR/amaran" setup || echo "setup skipped — run \`amaran setup\` manually after pairing the lights in the app"
fi

echo
echo "done. quit the amaran Desktop app, then try: amaran lights"
