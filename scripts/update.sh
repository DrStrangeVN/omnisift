#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

if [ -d "$REPO_DIR/.git" ]; then
  if [ -z "$(git -C "$REPO_DIR" status --porcelain)" ]; then
    if git -C "$REPO_DIR" remote get-url origin >/dev/null 2>&1; then
      echo "Pulling latest super-crawl..."
      git -C "$REPO_DIR" pull --ff-only
    fi
  else
    echo "WARN: $REPO_DIR has local changes; skipping git pull"
  fi
fi

bash "$REPO_DIR/scripts/install.sh"
bash "$REPO_DIR/scripts/doctor.sh"
