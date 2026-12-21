#!/usr/bin/env bash
# Copy the newest database backup (nightly or pre-deploy) from the VPS to ./backups (run from the repo root in Git Bash).
set -euo pipefail
HOST="root@77.216.169.186"
KEY="$HOME/.ssh/id_ed25519"
mkdir -p backups
latest="$(ssh -i "$KEY" -o BatchMode=yes "$HOST" 'ls -1t /opt/billy/backups/*.db 2>/dev/null | head -1' || true)"
if [ -z "$latest" ]; then
  echo "No backups on the server yet."
  exit 1
fi
scp -q -i "$KEY" -o BatchMode=yes "$HOST:$latest" backups/
echo "Saved backups/$(basename "$latest")"
