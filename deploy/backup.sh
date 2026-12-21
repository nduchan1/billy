#!/bin/sh
# Database backup. Installed by deploy.sh as /opt/billy/bin/backup.sh (outside the app folder, so a
# rollback never breaks it) and run as the billy user:
#   daily by billy-backup.timer   -> backups/billy-YYYY-MM-DD.db, 14 days kept
#   by deploy.sh with a name      -> backups/<name>.db (the pre-deploy snapshot), the newest 10 kept
# deploy.sh copies its snapshot to your PC (backups/), so a lost VPS doesn't lose the data.
set -eu
cd /  # run as billy: the caller's working directory (e.g. /root) may be one billy can't enter, and find fails there
HOME_DIR="${BILLY_HOME:-/opt/billy}"
DB="$HOME_DIR/data/billy.db"
DIR="$HOME_DIR/backups"
[ -f "$DB" ] || exit 0
NAME="${1:-billy-$(date +%Y-%m-%d)}"
OUT="$DIR/$NAME.db"
"$HOME_DIR/venv/bin/python" - "$DB" "$OUT" <<'PY'
import sqlite3
import sys

src = sqlite3.connect(sys.argv[1])
dst = sqlite3.connect(sys.argv[2] + ".tmp")
src.backup(dst)  # a consistent copy even while Billy is writing
dst.close()
src.close()
PY
mv "$OUT.tmp" "$OUT"
chmod 600 "$OUT"
find "$DIR" -name 'billy-*.db' -mtime +14 -delete
# shellcheck disable=SC2012  # our own file names (predeploy-<time>-<rev>.db): no spaces or newlines
ls -1t "$DIR"/predeploy-*.db 2>/dev/null | tail -n +11 | while read -r old; do rm -f "$old"; done
