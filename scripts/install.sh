#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
SKILL_SRC="$REPO_DIR/skills/super-crawl"

if command -v python3 >/dev/null 2>&1; then
  REAL_HOME="$(python3 -c 'import pwd,os; print(pwd.getpwuid(os.getuid()).pw_dir)')"
else
  REAL_HOME="$HOME"
fi

unlink_legacy_omnisift() {
  local dir="$1"
  [ -d "$dir" ] || return 0
  local old="$dir/omnisift"
  if [ -L "$old" ]; then
    echo "Removing legacy symlink: $old -> $(readlink "$old")"
    rm -f "$old"
  fi
}

link_skill() {
  local target_dir="$1"
  local source_path="$2"
  mkdir -p "$target_dir"
  local link_path="$target_dir/super-crawl"
  ln -sfn "$source_path" "$link_path"
  echo "Linked $link_path -> $source_path"
}

if [ ! -f "$SKILL_SRC/SKILL.md" ]; then
  echo "Missing $SKILL_SRC/SKILL.md" >&2
  exit 1
fi

for d in \
  "$REAL_HOME/.agents/skills" \
  "$REAL_HOME/.gemini/config/skills" \
  "$REAL_HOME/.claude/skills" \
  "$REAL_HOME/.codex/skills"; do
  unlink_legacy_omnisift "$d"
done
if [ "$HOME" != "$REAL_HOME" ] && [ -d "$HOME/.agents/skills" ]; then
  unlink_legacy_omnisift "$HOME/.agents/skills"
fi

UNIVERSAL_LINK="$REAL_HOME/.agents/skills/super-crawl"
link_skill "$REAL_HOME/.agents/skills" "$SKILL_SRC"
link_skill "$REAL_HOME/.gemini/config/skills" "$UNIVERSAL_LINK"
link_skill "$REAL_HOME/.claude/skills" "$UNIVERSAL_LINK"
if [ -d "$REAL_HOME/.codex" ]; then
  link_skill "$REAL_HOME/.codex/skills" "$UNIVERSAL_LINK"
fi
if [ "$HOME" != "$REAL_HOME" ] && [ -d "$HOME/.agents/skills" ]; then
  if [ "$(cd "$HOME/.agents/skills" && pwd -P)" != "$(cd "$REAL_HOME/.agents/skills" && pwd -P)" ]; then
    link_skill "$HOME/.agents/skills" "$UNIVERSAL_LINK"
  fi
fi

# Install editable Python package & CLI/MCP entrypoints cleanly
uv tool uninstall omnisift >/dev/null 2>&1 || true
UV_TOOL_BIN_DIR="$REAL_HOME/.local/bin" \
  UV_TOOL_DIR="$REAL_HOME/.local/share/uv/tools" \
  uv tool install --editable --force "$REPO_DIR[captcha-local,tiktok-api]"

mkdir -p "$REAL_HOME/.local/bin"

cat >"$REAL_HOME/.local/bin/super-crawl-doctor" <<EOF
#!/usr/bin/env bash
exec bash "$REPO_DIR/scripts/doctor.sh" "\$@"
EOF
chmod +x "$REAL_HOME/.local/bin/super-crawl-doctor"

cat >"$REAL_HOME/.local/bin/super-crawl-update" <<EOF
#!/usr/bin/env bash
exec bash "$REPO_DIR/scripts/update.sh" "\$@"
EOF
chmod +x "$REAL_HOME/.local/bin/super-crawl-update"

echo "Installed super-crawl CLI/MCP, skill links, and helpers into $REAL_HOME/.local/bin"
