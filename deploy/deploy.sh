#!/usr/bin/env bash
# Deploy the committed HEAD to the VPS and restart Billy. Run from the repo root (Git Bash):  bash deploy/deploy.sh
#  1. runs the tests (no deploy if they fail)
#  2. uploads the code; the server side (deploy/server-deploy.sh) installs requirements and checks the new code
#     imports, BEFORE touching Billy
#  3. refuses while a reminder is due in the next 5 minutes (a restart then could make it late):
#     wait a bit, or deploy anyway with  FORCE=1 bash deploy/deploy.sh
#  4. stops Billy, snapshots the database (backups/predeploy-...db on the server), switches to the new
#     code and waits until Billy has logged in to Discord. If he doesn't, it rolls back: the previous
#     code, and the snapshot too if the new code had already changed the database. Exits with an error.
#  5. turns on automatic deploys (deploy/autodeploy.sh) and says whether GitHub accepts the server's deploy key
#  6. copies the snapshot to backups/ on this PC
# The server side carries on (and logs to /opt/billy/deploy.log) if this connection drops halfway, and waits
# for an automatic deploy that is running to finish first.
set -euo pipefail

# What runs over SSH: unpacks the uploaded code into a private folder first (so a stalled upload never holds the
# lock), then waits for any other deploy (automatic or by hand), moves the code to app.new and hands over to the NEW
# code's server-deploy.sh, which keeps the lock (fd 9). Its own failures exit 4 (nothing touched), like
# server-deploy.sh's. Small and self-contained, so it also works on a server that still runs an old version (no
# bin/autodeploy.sh, no autodeploy folder yet).
# test-deploy.sh runs it too:  bash deploy/deploy.sh --print-bootstrap
# shellcheck disable=SC2016  # single quotes on purpose: this expands on the server
BOOTSTRAP='set -eu
home="${BILLY_HOME:-/opt/billy}"
fail() { echo "$1: NOT deployed (nothing on the server was touched)." >&2; exit 4; }
find "$home" -maxdepth 1 -name "upload.*" -mmin +60 -exec rm -rf {} + 2>/dev/null || true
up=$(mktemp -d "$home/upload.XXXXXX") || fail "Could not make a folder for the upload"
cleanup() { rm -rf "$up"; }
trap cleanup EXIT
chmod 755 "$up"
tar -x -C "$up" || fail "The upload failed"
bash -n "$up/deploy/server-deploy.sh" || fail "The new deploy/server-deploy.sh has a syntax error"
exec 9>>"$home/deploy.lock" || fail "Could not open the deploy lock"
if ! flock -n 9; then
  echo "Another deploy is running on the server: waiting for it to finish (up to 10 min) ..."
  waited=0
  until flock -w 30 9; do
    waited=$((waited + 30))
    if [ "$waited" -ge 600 ]; then echo "It is still running: NOT deployed." >&2; exit 3; fi
    echo "  still waiting ($waited s) ..."
  done
fi
{ rm -rf "$home/app.new" && mv "$up" "$home/app.new"; } || fail "Could not move the upload to app.new"
trap - EXIT
BILLY_DEPLOY_LOCKED=1 BILLY_TREE=__TREE__ exec bash "$home/app.new/deploy/server-deploy.sh" __REV__ __SNAP__ __FORCE__'
if [ "${1:-}" = --print-bootstrap ]; then
  printf '%s\n' "$BOOTSTRAP"
  exit 0
fi

HOST="root@77.216.169.186"
KEY="$HOME/.ssh/id_ed25519"
# keepalives: a connection that dies silently is noticed within a minute instead of hanging
SSH=(ssh -i "$KEY" -o BatchMode=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=4 "$HOST")
FORCE="${FORCE:-0}"
case "$FORCE" in
  0|1) ;;
  *) echo "FORCE must be 0 or 1." >&2; exit 1 ;;
esac

if [ -n "$(git status --porcelain)" ]; then
  echo "Uncommitted changes. Commit first." >&2
  exit 1
fi

PY=""
for p in .venv/Scripts/python .venv/bin/python python3 python; do
  if [ -x "$p" ] || command -v "$p" >/dev/null 2>&1; then PY="$p"; break; fi
done
echo "Running the tests with $PY ..."
if ! "$PY" -m pytest -q; then
  echo "Tests failed: not deploying." >&2
  exit 1
fi

REV="$(git rev-parse --short=7 HEAD)"
TREE="$(git rev-parse 'HEAD^{tree}')"
SNAP="predeploy-$(date +%Y%m%d-%H%M%S)-$REV"
echo "Uploading $REV ..."
boot="${BOOTSTRAP//__REV__/$REV}"
boot="${boot//__SNAP__/$SNAP}"
boot="${boot//__FORCE__/$FORCE}"
boot="${boot//__TREE__/$TREE}"
rc=0
git archive --format=tar HEAD | "${SSH[@]}" "$boot" || rc=$?
case "$rc" in
  0) ;;
  1) echo "NOT deployed: Billy didn't come up with $REV, so the server rolled back to the previous version." >&2 ;;
  2) echo "Billy didn't come up with $REV and the ROLLBACK FAILED TOO: Billy is down." >&2 ;;
  3|4) echo "NOT deployed: nothing on the server was touched (see above)." >&2; exit "$rc" ;;
  *) echo "Deploy failed (exit $rc): see above, and /opt/billy/deploy.log on the server." >&2; exit "$rc" ;;
esac

mkdir -p backups
if "${SSH[@]}" "test -f /opt/billy/backups/$SNAP.db"; then
  echo "Copying the database snapshot to backups/ ..."
  scp -q -i "$KEY" -o BatchMode=yes "$HOST:/opt/billy/backups/$SNAP.db" backups/ && echo "Saved backups/$SNAP.db"
fi
if [ "$rc" != 0 ]; then exit "$rc"; fi
echo "Deployed $REV."
