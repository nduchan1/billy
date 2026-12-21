#!/usr/bin/env bash
# The server side of a deploy: switches Billy to the code in $BILLY_HOME/app.new and restarts him, safely.
# Run as root by deploy.sh (over SSH, once the code is uploaded) and by autodeploy.sh (once the tests passed):
#   bash server-deploy.sh <rev> <snapshot name> <force 0|1>
#  1. refuses while a reminder is due in the next 5 minutes (unless force is 1): a restart then could make it late
#  2. installs the requirements and checks the new code imports, BEFORE touching Billy
#  3. stops Billy, snapshots the database (backups/<snapshot name>.db), moves app.new to app (the old code is kept
#     as app.old), installs the units and timers, starts Billy and waits until he has logged in to Discord.
#     If he doesn't, it rolls back: the previous code, its requirements, and the snapshot too if the new code had
#     changed the database. Stopped halfway (SIGTERM: the service stopped, the server shutting down), it puts the
#     previous version back the same way before it exits.
#  4. by hand (not from autodeploy.sh): says whether auto-deploy is on, or shows the deploy key GitHub needs, and
#     tells auto-deploy how it went (a version deployed by hand isn't replaced until main gets a new commit)
# Exit codes: 0 deployed (or no token yet, so not started), 3 refused: a reminder is due soon or another deploy kept
# the lock for 10 minutes (nothing touched, try again later), 4 the requirements didn't install or the new code
# doesn't import (nothing touched), 1 didn't come up but rolled back fine, 2 the rollback failed too (Billy is down).
# How far it got, and in the end that exit code, is also in $BILLY_HOME/deploy.progress: so a caller can tell this
# script's own exit codes from any other failure, and a deploy that died halfway (killed, or the server lost power)
# can be put back later with:  bash server-deploy.sh --recover  (autodeploy.sh does that by itself, with the copy
# of this script in bin/; exit code 1 put back, 2 that failed too, 0 there was nothing to put back).
# It takes $BILLY_HOME/deploy.lock unless the caller already holds it (BILLY_DEPLOY_LOCKED=1), keeps going if the
# SSH connection drops, and logs to $BILLY_HOME/deploy.log. Optional: BILLY_TREE (the git tree of the new code, so
# auto-deploy can see when main has the same code), BILLY_DEPLOY_ID (a name for deploy.progress).
set -euo pipefail
# Run from / : every path here is absolute, and the commands run as billy (runuser) would fail in a working
# directory billy can't enter, such as /root when deploy.sh calls this over SSH (find exits 1 there).
cd /

APP="${BILLY_HOME:-/opt/billy}"
UNITS="${BILLY_UNITS:-/etc/systemd/system}"
PY=$APP/venv/bin/python
DB=$APP/data/billy.db
PROGRESS=$APP/deploy.progress
AUTO="${BILLY_AUTODEPLOY:-0}"  # 1 when autodeploy.sh runs this deploy
RECOVER=0
if [ $# -eq 1 ] && [ "$1" = --recover ]; then
  RECOVER=1
elif [ $# -ne 3 ]; then
  echo "usage: server-deploy.sh <rev> <snapshot name> <force 0|1>   or:  server-deploy.sh --recover" >&2
  exit 4
fi
# Keep going if the SSH connection drops (no hang-up signal), whatever this script is doing at that moment.
trap '' HUP

# One deploy at a time (by hand or automatic). deploy.sh's bootstrap and autodeploy.sh take the lock themselves
# and pass it on (fd 9), so they can unpack the code into app.new safely first.
if [ "${BILLY_DEPLOY_LOCKED:-0}" != 1 ]; then
  if ! exec 9>>"$APP/deploy.lock"; then
    echo "Can't open $APP/deploy.lock: NOT deployed." >&2
    exit 4
  fi
  if ! flock -n 9; then
    echo "Another deploy is running: waiting for it to finish (up to 10 min) ..."
    if ! flock -w 600 9; then
      echo "It is still running: NOT deployed." >&2
      exit 3
    fi
  fi
fi

progress_get() { sed -n "s/^$1=//p" "$PROGRESS" 2>/dev/null | head -n 1; }
if [ "$RECOVER" = 1 ]; then
  ID=$(progress_get id)
  REV=$(progress_get rev)
  SNAPFILE=$(progress_get snap)
  schema_before=$(progress_get schema)
  stage=$(progress_get stage)
  case "$stage" in
    stopped | swapped | rolling_back) ;;
    *) echo "There is no deploy to put back (${stage:-no $PROGRESS})."; exit 0 ;;
  esac
else
  REV="$1"
  SNAP="$2"
  FORCE="$3"
  SNAPFILE=$APP/backups/$SNAP.db
  ID="${BILLY_DEPLOY_ID:-$(date +%s)-$REV}"
  schema_before=""
  stage=untouched
fi
STARTED=$(date +%s)

# The deploy before this one died halfway (killed, or the server lost power) and nothing has put it back yet
# (auto-deploy does within a minute): put the previous version back first, so this deploy starts from the version
# that really ran and keeps that one as app.old.
if [ "$RECOVER" = 0 ]; then
  case "$(progress_get stage)" in
    stopped | swapped | rolling_back)
      echo "The deploy of $(progress_get rev) before this one died halfway: putting the previous version back first."
      if [ ! -f "$APP/bin/server-deploy.sh" ]; then
        echo "There is no $APP/bin/server-deploy.sh to do that with: NOT deployed. Look at $APP/deploy.log." >&2
        exit 3
      fi
      BILLY_DEPLOY_LOCKED=1 bash "$APP/bin/server-deploy.sh" --recover || true ;;
  esac
fi

# Logging: tee -p keeps logging to the file when the terminal side (SSH) is gone. tee also ignores SIGTERM/SIGINT:
# when they reach everything at once (a shutdown, Ctrl-C), this script still has its log while it puts the previous
# version back (tee ends when this script does).
exec > >(trap '' TERM INT; exec tee -p -a "$APP/deploy.log") 2>&1
TEE_PID=$!

# How far the deploy got, so a failure, or being stopped, can put things back instead of leaving Billy down:
#   untouched -> stopped (Billy stopped, the old code still in app) -> swapped (the new code in app)
#   -> rolling_back (the old code back in app) -> finished (with the exit code)
# It is also written to deploy.progress (replaced in one go), for the caller and for --recover.
has_token=0
venv_changed=0  # 1 once pip may have changed the venv for the new code
OUTCOME=""
progress() {  # progress <stage> [exit code]
  stage="$1"
  if [ "$1" = finished ]; then OUTCOME="$2"; fi
  { printf 'id=%s\nrev=%s\nstage=%s\nsnap=%s\nschema=%s\nrc=%s\n' "$ID" "$REV" "$1" "$SNAPFILE" "$schema_before" "${2:-}" \
      > "$PROGRESS.tmp" && mv -f "$PROGRESS.tmp" "$PROGRESS"; } 2>/dev/null || echo "(could not write $PROGRESS)" >&2
}
quit() { progress finished "$1"; exit "$1"; }  # a deliberate exit, whatever the stage
# shellcheck disable=SC2317  # called by the EXIT trap (shellcheck can't see that past the exits)
on_exit() {
  local rc=$?
  trap '' TERM INT  # putting things back must not be cut short
  set +e
  if [ "$stage" = finished ]; then
    rc="$OUTCOME"
  else
    if [ "$rc" -gt 128 ]; then
      echo "The deploy of $REV was stopped halfway (the service was stopped, or the server is shutting down)." >&2
    else
      echo "Unexpected error (exit $rc) while deploying $REV." >&2
    fi
    recover
    rc=$?
    progress finished "$rc"
  fi
  exec >&- 2>&-
  wait "$TEE_PID" 2>/dev/null
  exit "$rc"
}
trap on_exit EXIT
# Stopped (systemd's SIGTERM, or Ctrl-C): on_exit puts the previous version back, as for any other failure.
trap 'exit 143' TERM
trap 'exit 130' INT

# Root runs the deploy, but never with the deploy lock in a process of the billy user (fd 9: it could let go of it).
as_billy() { runuser -u billy -- "$@" 9>&-; }
schema() { as_billy "$PY" -c "import sqlite3, sys; print(sqlite3.connect(sys.argv[1]).execute('PRAGMA user_version').fetchone()[0])" "$1"; }

wait_login() {  # $1: journal time to look from. Reads the whole log (grep -q could stop early and miss it)
  local out i
  for i in $(seq 1 45); do
    out=$(journalctl -u billy --since "$1" --no-pager -q 2>/dev/null || true)
    case "$out" in *"Logged in as"*) return 0 ;; esac
    if [ $((i % 5)) = 0 ]; then echo "  waiting for Billy to log in ($i s) ..."; fi
    sleep 1
  done
  return 1
}

# shellcheck disable=SC2317  # called from restart_old/rollback only
start_and_wait() {  # (re)starts Billy on the code in app and waits until he has logged in to Discord
  local since
  if [ "$(systemctl is-system-running 2>/dev/null)" = stopping ]; then
    echo "The server is shutting down: Billy starts with this version when it is back." >&2
    return 0
  fi
  systemctl stop billy 2>/dev/null || true  # a fresh start, so the login seen is this one's
  since="$(date '+%Y-%m-%d %H:%M:%S')"
  systemctl start billy && wait_login "$since"
}

# shellcheck disable=SC2317  # called on the failure paths only
restore_requirements() {  # pip installed the new code's requirements: back to what the code in app wants
  if [ -f "$APP/app/requirements.txt" ]; then
    "$PY" -m pip install -q -r "$APP/app/requirements.txt" ||
      echo "(could not reinstall the requirements of the previous version)" >&2
  fi
}

# shellcheck disable=SC2317,SC2016  # called from rollback only; the $1/$2 are the inner shell's
restore_snapshot() {  # as billy: root never writes through a name in Billy's data folder (it could be a planted link)
  as_billy /bin/sh -c 'set -e; tmp=$(mktemp "$2.restore.XXXXXX"); cp "$1" "$tmp"; chmod 600 "$tmp"
    rm -f "$2-wal" "$2-shm"; mv -f "$tmp" "$2"' sh "$SNAPFILE" "$DB" ||
    echo "Restoring the snapshot failed: the database keeps the new code's changes." >&2
}

# shellcheck disable=SC2317  # called from recover only
restart_old() {  # after a failure between stopping Billy and switching the code: the old code runs again
  if [ ! -d "$APP/app" ] && [ -d "$APP/app.old" ]; then mv "$APP/app.old" "$APP/app"; fi
  restore_requirements
  if [ "$has_token" != 1 ]; then
    echo "NOT deployed (Billy wasn't running: no token)." >&2
    return 0
  fi
  if start_and_wait; then
    echo "NOT deployed: Billy runs $(cat "$APP/app/VERSION" 2>/dev/null || echo 'the previous version') again." >&2
  else
    echo "ROLLBACK FAILED TOO: Billy is down. Look at: journalctl -u billy -n 50" >&2
    return 1
  fi
}

# shellcheck disable=SC2317  # called on the failure paths only
rollback() {  # the new code is in app (or the rollback was cut short): the previous version back. Safe to repeat.
  trap '' TERM INT
  if [ "$stage" != rolling_back ]; then
    if [ ! -d "$APP/app.old" ]; then
      echo "There is no previous version to roll back to. Billy is down." >&2
      return 1
    fi
    echo "Rolling back to the previous version ..." >&2
    systemctl stop billy 2>/dev/null || true
    if [ -d "$APP/app" ]; then
      rm -rf "$APP/app.failed"
      mv "$APP/app" "$APP/app.failed"
    fi
    mv "$APP/app.old" "$APP/app"
    progress rolling_back
  fi
  restore_requirements
  if [ -n "$schema_before" ] && [ -f "$DB" ] && [ "$(schema "$DB")" != "$schema_before" ]; then
    # the new code migrated the database but never got online, so nothing is lost by going back
    echo "The new code had changed the database: restoring the snapshot." >&2
    restore_snapshot
  fi
  if [ -f "$APP/app/deploy/billy.service" ]; then cp "$APP/app/deploy/billy.service" "$UNITS/billy.service"; fi
  systemctl daemon-reload
  if [ "$has_token" != 1 ]; then
    echo "Rolled back (Billy isn't started: no token)." >&2
    return 0
  fi
  if start_and_wait; then
    echo "Rolled back: Billy runs $(cat "$APP/app/VERSION" 2>/dev/null || echo 'the previous version') again." >&2
  else
    echo "ROLLBACK FAILED TOO: Billy is down. Look at: journalctl -u billy -n 50" >&2
    return 1
  fi
}

# shellcheck disable=SC2317  # called by on_exit and --recover
recover() {  # puts things back after a failure, by stage. Exit code: 1 done, 2 that failed too, 4 nothing was touched
  trap '' TERM INT
  # stopped, but app.new is gone: it died right after moving the new code into app
  if [ "$stage" = stopped ] && [ ! -d "$APP/app.new" ] && [ -d "$APP/app" ]; then stage=swapped; fi
  case "$stage" in
    untouched)
      if [ "$venv_changed" = 1 ]; then restore_requirements; fi
      echo "Billy wasn't touched: NOT deployed, the old version keeps running." >&2
      return 4 ;;
    stopped)
      if restart_old; then return 1; else return 2; fi ;;
    *)
      if rollback; then return 1; else return 2; fi ;;
  esac
}

autodeploy_status() {  # $1: the exit code. Whoever deployed by hand sees whether auto-deploy is on, or its key
  local how=--failed-by-hand
  if [ "$AUTO" = 1 ]; then return 0; fi
  if [ "$1" = 0 ]; then how=--deployed-by-hand; fi
  echo
  timeout -k 10 120 bash "$APP/bin/autodeploy.sh" --setup "$how" "$REV" "$STARTED" || echo "(could not check auto-deploy)"
}

if [ -s "$APP/.env" ] && grep -q "^DISCORD_TOKEN=." "$APP/.env"; then has_token=1; fi

if [ "$RECOVER" = 1 ]; then
  echo "=== $(date '+%Y-%m-%d %H:%M:%S %Z'): the deploy of $REV stopped halfway ($stage): putting the previous version back"
  rc=0
  recover || rc=$?
  quit "$rc"
fi

progress untouched
how=""
if [ "$AUTO" = 1 ]; then how=" (automatic)"; fi
echo "=== $(date '+%Y-%m-%d %H:%M:%S %Z'): deploying $REV$how"

if [ ! -f "$APP/app.new/billy/__init__.py" ]; then
  echo "There is no new code in $APP/app.new: NOT deployed." >&2
  quit 4
fi
echo "$REV" > "$APP/app.new/VERSION"
case "${BILLY_TREE:-}" in
  "" | *[!0-9a-f]*) ;;
  *) echo "$BILLY_TREE" > "$APP/app.new/TREE" ;;  # what auto-deploy compares main's code with
esac

if [ "$FORCE" != 1 ] && [ -f "$DB" ]; then
  # A reminder that is more than 10 minutes late isn't being delivered anyway (Billy is down, or gave up
  # retrying it), so it doesn't hold a deploy back: the deploy may well be the fix.
  soon=$(as_billy "$PY" - "$DB" <<'PY'
import sqlite3, sys, time
now = time.time()
row = sqlite3.connect(sys.argv[1]).execute(
    "SELECT id, due_ts FROM reminders WHERE done = 0 AND due_ts > ? AND due_ts < ? ORDER BY due_ts LIMIT 1",
    (now - 600, now + 300),
).fetchone()
if row:
    print(f"#{row[0]} is due in {max(0, int(row[1] - now))} s")
PY
  ) || soon=""
  if [ -n "$soon" ]; then
    echo "Reminder $soon: restarting Billy now could make it late. NOT deployed." >&2
    if [ "$AUTO" = 1 ]; then
      echo "Auto-deploy tries again in a minute." >&2
    else
      echo "Try again in a few minutes, or deploy anyway with: FORCE=1 bash deploy/deploy.sh" >&2
    fi
    quit 3
  fi
fi

venv_changed=1
if ! "$PY" -m pip install -q -r "$APP/app.new/requirements.txt"; then
  echo "The requirements didn't install: NOT deployed, the old version keeps running." >&2
  restore_requirements
  quit 4
fi
# the AI library too: Billy imports it only when an API key is set, so a broken install would go unnoticed
if ! (cd "$APP/app.new" && "$PY" -c "import billy.bot, billy.router, anthropic"); then
  echo "The new code (or a library it needs) doesn't import: NOT deployed, the old version keeps running." >&2
  restore_requirements
  quit 4
fi
mkdir -p "$APP/data" "$APP/backups"
chown billy:billy "$APP/data" "$APP/backups"
chmod 700 "$APP/data" "$APP/backups"
# as billy, and regular files only: root never follows a link someone planted in Billy's data folder
as_billy find "$APP/data" -maxdepth 1 -type f -name 'billy.db*' -exec chmod 600 {} + 2>/dev/null || true
# The backup and auto-deploy scripts (with GitHub's pinned host keys, and this script for --recover) live outside
# the app folder, so a rollback can never leave them broken or missing. Each is copied in as a new file: a copy
# that is running right now (autodeploy.sh runs this) keeps its own.
install -d -m 755 "$APP/bin"
install_file() { install -m "$1" "$2" "$3.tmp" && mv -f "$3.tmp" "$3"; }
install_file 755 "$APP/app.new/deploy/backup.sh" "$APP/bin/backup.sh"
install_file 755 "$APP/app.new/deploy/autodeploy.sh" "$APP/bin/autodeploy.sh"
install_file 755 "$APP/app.new/deploy/server-deploy.sh" "$APP/bin/server-deploy.sh"
install_file 644 "$APP/app.new/deploy/github_known_hosts" "$APP/bin/github_known_hosts"

progress stopped
systemctl stop billy 2>/dev/null || true
if [ -f "$DB" ]; then
  as_billy /bin/sh "$APP/bin/backup.sh" "$SNAP"
  schema_before=$(schema "$DB")
  progress stopped  # with the schema, for a rollback after a crash
  echo "Database snapshot: $SNAPFILE (schema $schema_before)"
fi
rm -rf "$APP/app.old"
if [ -d "$APP/app" ]; then mv "$APP/app" "$APP/app.old"; fi
mv "$APP/app.new" "$APP/app"
progress swapped
cp "$APP/app/deploy/billy.service" "$APP/app/deploy/billy-backup.service" "$APP/app/deploy/billy-backup.timer" \
  "$APP/app/deploy/billy-autodeploy.service" "$APP/app/deploy/billy-autodeploy.timer" "$UNITS/"
systemctl daemon-reload
systemctl enable -q --now billy-backup.timer || echo "(could not enable the nightly backup timer)"
systemctl enable -q --now billy-autodeploy.timer || echo "(could not enable the auto-deploy timer)"

if [ "$has_token" = 1 ]; then
  systemctl enable -q billy
  since="$(date '+%Y-%m-%d %H:%M:%S')"
  if systemctl start billy && wait_login "$since"; then
    echo "Billy $REV is up."
    progress finished 0
  else
    echo "Billy $REV did NOT come up. Last log lines:" >&2
    journalctl -u billy --since "$since" --no-pager -q 2>/dev/null | tail -20 >&2 || true
    rc=1
    rollback || rc=2
    progress finished "$rc"
  fi
else
  echo "No token in $APP/.env yet - not starting Billy."
  progress finished 0
fi
autodeploy_status "$OUTCOME"
exit "$OUTCOME"
