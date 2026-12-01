#!/usr/bin/env bash
set -euo pipefail

if command -v python3 >/dev/null 2>&1; then
  REAL_HOME="$(python3 -c 'import pwd,os; print(pwd.getpwuid(os.getuid()).pw_dir)')"
else
  REAL_HOME="$HOME"
fi

echo "Checking super-crawl skill symlinks:"
for link in \
  "$REAL_HOME/.agents/skills/super-crawl" \
  "$REAL_HOME/.gemini/config/skills/super-crawl" \
  "$REAL_HOME/.claude/skills/super-crawl" \
  "$REAL_HOME/.codex/skills/super-crawl"; do
  if [ -L "$link" ] || [ -e "$link" ]; then
    echo "  OK  $link -> $(readlink "$link" 2>/dev/null || echo directory)"
  else
    echo "  MISS $link"
  fi
done

echo "Checking super-crawl binaries:"
for bin in super-crawl super-crawl-mcp super-crawl-doctor super-crawl-update; do
  if [ -x "$REAL_HOME/.local/bin/$bin" ]; then
    echo "  OK  $REAL_HOME/.local/bin/$bin"
  else
    echo "  MISS $REAL_HOME/.local/bin/$bin"
  fi
done

"$REAL_HOME/.local/bin/super-crawl" doctor
