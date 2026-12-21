#!/usr/bin/env bash
# Tests the server side of deploys without a server (Linux/WSL, a cloud checkout or CI):  bash deploy/test-deploy.sh
# Runs deploy.sh's SSH bootstrap (which hands over to server-deploy.sh), server-deploy.sh on its own, and
# autodeploy.sh against a fake /opt/billy in a temp folder (BILLY_HOME, BILLY_UNITS), with fake systemctl,
# journalctl, chown, runuser, sleep, ssh, curl and venv python. "Starting Billy" runs the real Store() of that
# version, so database migrations (and restoring the snapshot on a rollback) are real.
# The new code is the working tree, as a commit on main in a local bare repository that auto-deploy pulls from
# (with the history up to HEAD, so OLD_REV, the version the server runs before, is in it).
# Runs as root or as an ordinary user, and never touches the real /opt/billy, /etc or the repository itself.
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
# Everything below writes under $T only: stop right here if it couldn't be made (with T empty, the fakes would be
# written over /bin/systemctl and the rest)
T="$(mktemp -d)" || T=""
if [ -z "$T" ] || [ ! -d "$T" ]; then echo "mktemp -d failed: not testing." >&2; exit 1; fi
trap 'rm -rf "$T"' EXIT
OLD_REV="${OLD_REV:-6fabb60}"  # the version that runs on the server before this deploy
unset FORCE CUT DUE_IN NEW_FAILS NO_LOGIN OLD_NO_LOGIN FAIL_BACKUP BREAK FAKE_TESTS_FAIL DEPLOY_WEBHOOK_URL \
  BILLY_TEST_CMD BILLY_BRANCH BILLY_QUIET_MIN BILLY_AUTODEPLOY BILLY_DEPLOY_LOCKED BILLY_TREE BILLY_DEPLOY_ID \
  SLOW_BACKUP FAKE_SLEEP UPLOAD FAKE_TESTS_SLOW BROKEN_SDK
SLEEP="$(command -v sleep)"
export H="$T" SLEEP
export BILLY_HOME="$T/opt/billy" BILLY_UNITS="$T/etc/systemd/system" BILLY_REPO="$T/remote.git"
APP="$BILLY_HOME"
AD="$APP/autodeploy"
mkdir -p "$T/bin"

# --- fakes ---------------------------------------------------------------------------------------------------
# systemctl: "start billy" runs the version's Store() (real migrations) and logs in, unless told not to.
# The new code is any version except the one in $H/old_version (or none at all).
cat > "$T/bin/systemctl" <<'EOF'
#!/bin/bash
echo "systemctl $*" >> "$H/calls.log"
APP=$H/opt/billy
ver=$(cat "$APP/app/VERSION" 2>/dev/null || echo old)
new=1
if [ "$ver" = old ] || [ "$ver" = "$(cat "$H/old_version")" ]; then new=0; fi
case "$*" in
  is-system-running) if [ -e "$H/shutting_down" ]; then echo stopping; else echo running; fi ;;
  "stop billy") : > "$H/journal" ;;
  "start billy")
    echo "$ver" >> "$H/starts"
    (cd "$APP/app" && python3 -c "import sys; from billy.store import Store; Store(sys.argv[1])" "$APP/data/billy.db") \
      2>>"$H/start_err" || exit 1
    if [ "$new" = 1 ] && [ -n "${NEW_FAILS:-}" ]; then exit 1; fi
    if [ "$new" = 1 ] && [ -n "${NO_LOGIN:-}" ]; then exit 0; fi
    if [ "$new" = 0 ] && [ -n "${OLD_NO_LOGIN:-}" ]; then exit 0; fi
    echo "Logged in as Billy#9778 version $ver" >> "$H/journal" ;;
esac
exit 0
EOF
# runuser: runs the command as the current user (FAIL_BACKUP: the snapshot fails, e.g. a full disk; SLOW_BACKUP=<s>:
# it takes that long). Notes it when a process of the billy user would get the deploy lock (fd 9).
# $H/root stands for root's home (where a deploy by hand starts over SSH): the billy user can't enter it, so any
# command run as billy from there fails, as the real find did ("Failed to restore initial working directory").
mkdir -p "$T/root"
cat > "$T/bin/runuser" <<'EOF'
#!/bin/bash
if [ "$PWD" = "$H/root" ]; then echo "runuser in $PWD (billy can't enter it): $*" >> "$H/cwd.log"; exit 1; fi
if [ -e "/proc/$$/fd/9" ]; then echo "fd 9 open: $*" >> "$H/fd9.log"; fi
case "$*" in
  *backup.sh*)
    if [ -n "${FAIL_BACKUP:-}" ]; then echo "backup.sh: disk full" >&2; exit 1; fi
    if [ -n "${SLOW_BACKUP:-}" ]; then "$SLEEP" "$SLOW_BACKUP"; fi ;;
esac
while [ "$1" != "--" ]; do shift; done
shift
exec "$@"
EOF
# ssh: never reaches GitHub from a test; records how git called it, and GitHub doesn't know the key
cat > "$T/bin/ssh" <<'EOF'
#!/bin/bash
echo "$*" >> "$H/ssh.log"
echo "git@github.com: Permission denied (publickey)." >&2
exit 255
EOF
# curl: records what the webhook would have got (the URL comes on stdin with -K -, the body from a file)
cat > "$T/bin/curl" <<'EOF'
#!/bin/bash
cat > "$H/hook.cfg"
while [ $# -gt 0 ]; do
  if [ "$1" = --data-binary ]; then cp "${2#@}" "$H/hook.json"; shift; fi
  shift
done
exit 0
EOF
cat > "$T/bin/journalctl" <<'EOF'
#!/bin/bash
cat "$H/journal" 2>/dev/null
exit 0
EOF
printf '#!/bin/sh\nexit 0\n' > "$T/bin/chown"
# waiting for Billy to log in: fast (FAKE_SLEEP=<s>: slower, so there is time to stop a deploy halfway)
# shellcheck disable=SC2016  # single quotes on purpose: the fake reads FAKE_SLEEP when it runs
printf '#!/bin/sh\nexec %s "${FAKE_SLEEP:-0.02}"\n' "$SLEEP" > "$T/bin/sleep"
# the venv python: pip only notes what it was asked (and from which venv); "-m venv" makes a venv of the same kind.
# For "-c" (the deploy's import check) its Anthropic SDK is a stand-in (BROKEN_SDK=1: one that doesn't import); the
# real test run (-m pytest) has whatever the machine has.
mkdir -p "$T/sdk/anthropic" "$T/sdk-broken/anthropic"
echo '"""A stand-in for the Anthropic SDK: the deploy only checks that it imports."""' > "$T/sdk/anthropic/__init__.py"
echo 'raise ImportError("a broken install")' > "$T/sdk-broken/anthropic/__init__.py"
cat > "$T/py" <<'EOF'
#!/bin/bash
if [ "$1" = "-c" ]; then
  if [ -n "${BROKEN_SDK:-}" ]; then sdk="$H/sdk-broken"; else sdk="$H/sdk"; fi
  export PYTHONPATH="$sdk${PYTHONPATH:+:$PYTHONPATH}"
fi
if [ "$1" = "-m" ] && [ "$2" = "pip" ]; then
  echo "$0 $*" >> "$H/pip.log"
  for a in "$@"; do if [ -f "$a" ]; then sed 's/^/    /' "$a" >> "$H/pip.log"; fi; done
  exit 0
fi
if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then
  mkdir -p "$3/bin" && cp "$0" "$3/bin/python" && echo "$3" >> "$H/venvs.log"
  exit
fi
exec python3 "$@"
EOF
chmod +x "$T/bin/"* "$T/py"
git -C "$REPO" rev-parse --short=7 "$OLD_REV" > "$T/old_version"
OLD_SHORT="$(cat "$T/old_version")"

# --- the repository auto-deploy pulls from ---------------------------------------------------------------------
gitr() { git -C "$T/remote.git" -c user.name=Test -c user.email=test@example.invalid "$@"; }
unset GIT_CONFIG_PARAMETERS GIT_CONFIG_COUNT  # settings injected through the environment don't belong in a test
git init -q --bare "$T/remote.git"
git -C "$REPO" -c push.negotiate=false push -q --no-verify "$T/remote.git" "HEAD:refs/heads/main" ||
  { echo "could not set up the test repository"; exit 1; }
# The working tree's code (untracked files too) as a tree in the test repository. Git writes the objects there,
# not into the real repository, and sees only those (HEAD's came with the push): with the real repository as an
# alternate, a file whose content it already has (staged, stashed) would not be copied, and the tree would be broken.
WT_TREE="$(cd "$REPO" && GIT_INDEX_FILE="$T/index" GIT_OBJECT_DIRECTORY="$T/remote.git/objects" \
  sh -c 'git read-tree HEAD && git add -A -- . && git rm -r -q --cached --ignore-unmatch -- .claude &&
         git write-tree')" ||
  { echo "could not read the working tree"; exit 1; }
commit() {  # commit <subject> [tree] [parent]: a new commit (default: the working tree's code on top of main), moves main
  local c
  c="$(gitr commit-tree "${2:-$WT_TREE}" -p "${3:-$(gitr rev-parse refs/heads/main)}" -m "$1")" &&
    gitr update-ref refs/heads/main "$c" && echo "$c"
}
NEW="$(commit "Test: the new version")"
NEW_SHORT="${NEW:0:7}"

# --- the fake server ------------------------------------------------------------------------------------------
# server: a fresh fake /opt/billy that runs OLD_REV in the old layout (no VERSION, no bin/, no autodeploy/), with
# one reminder due in DUE_IN seconds. server_v: the same, but app/VERSION says which version runs.
server() {
  rm -rf "${T:?}/opt" "${T:?}/etc" "$T"/{calls.log,starts,journal,start_err,out,tests.log,ssh.log,hook.cfg,hook.json} \
    "$T"/{pip.log,venvs.log,fd9.log,shutting_down}
  mkdir -p "$APP/venv/bin" "$APP/app" "$APP/data" "$BILLY_UNITS"
  cp "$T/py" "$APP/venv/bin/python"
  git -C "$REPO" archive "$OLD_REV" | tar -x -C "$APP/app"
  echo "DISCORD_TOKEN=abc" > "$APP/.env"
  (cd "$APP/app" && python3 -c "
import sys, time; from billy.store import Store
Store(sys.argv[1]).add_reminder(9, 5, 1, [1], time.time() + float(sys.argv[2]), 'x')" "$APP/data/billy.db" "${DUE_IN:-3600}")
}
server_v() { server; echo "$OLD_SHORT" > "$APP/app/VERSION"; }

BOOT="$(bash "$REPO/deploy/deploy.sh" --print-bootstrap)"
code() {  # code [rev]: the commit a deploy by hand uploads: UPLOAD, or for "handmade" other code (HANDC), or NEW
  if [ -n "${UPLOAD:-}" ]; then echo "$UPLOAD"; elif [ "${1:-}" = handmade ]; then echo "$HANDC"; else echo "$NEW"; fi
}
boot() {  # boot [rev]: the bootstrap as deploy.sh sends it
  local b="${BOOT//__REV__/${1:-new}}"
  b="${b//__SNAP__/predeploy-test}"
  b="${b//__FORCE__/${FORCE:-0}}"
  printf '%s' "${b//__TREE__/$(gitr rev-parse "$(code "$@")^{tree}")}"
}
upload() { gitr archive --format=tar "$(code "$@")" | head -c "${TRUNCATE:-999999999}"; }  # TRUNCATE: it breaks off
manual() {  # manual [rev]: a deploy by hand, as deploy.sh does it: the code "over SSH" into the bootstrap
  local b
  b="$(boot "$@")"
  if [ -n "${CUT:-}" ]; then  # the SSH connection drops after CUT bytes of output
    upload "$@" | PATH="$T/bin:$PATH" bash -c "$b" 2>&1 | head -c "$CUT" > "$T/out"
    sleep 2
  else
    (cd "$T/root" && upload "$@" | PATH="$T/bin:$PATH" bash -c "$b") > "$T/out" 2>&1
    echo "exit=$?" >> "$T/out"
  fi
}

# direct: server-deploy.sh on its own (it takes the lock itself), with the new code already in app.new
# (BREAK=1: code that doesn't import)
direct() {
  rm -rf "$APP/app.new" && mkdir -p "$APP/app.new"
  gitr archive --format=tar "$NEW" | tar -x -C "$APP/app.new"
  if [ -n "${BREAK:-}" ]; then echo "this is not python (" >> "$APP/app.new/billy/router.py"; fi
  (cd "$T/root" && PATH="$T/bin:$PATH" bash "$APP/app.new/deploy/server-deploy.sh" new predeploy-test 0) > "$T/out" 2>&1
  echo "exit=$?" >> "$T/out"
}

# auto: one auto-deploy run, as the timer starts it. The tests are faked for speed (FAKE_TESTS_FAIL=1: they fail),
# unless BILLY_TEST_CMD is set; set but empty means the real test run.
# shellcheck disable=SC2016  # single quotes on purpose: autodeploy.sh runs this with bash -c
FAKE_TESTS='echo ran >> "$H/tests.log"; if [ -n "${FAKE_TESTS_SLOW:-}" ]; then "$SLEEP" "$FAKE_TESTS_SLOW"; fi
if [ -n "${FAKE_TESTS_FAIL:-}" ]; then echo "FAILED tests/test_timecalc.py::test_send - assert 1 == 2"; exit 1; fi'
auto() {
  BILLY_TEST_CMD="${BILLY_TEST_CMD-$FAKE_TESTS}" PATH="$T/bin:$PATH" bash "$REPO/deploy/autodeploy.sh" "$@" > "$T/out" 2>&1
  echo "exit=$?" >> "$T/out"
}
# auto_bg: the same in the background, in a process group of its own: kill -TERM "$BG" is what systemd does when it
# stops the service (KillMode=mixed: the script only), kill -KILL -- "-$BG" is a power cut
auto_bg() {
  BILLY_TEST_CMD="${BILLY_TEST_CMD-$FAKE_TESTS}" PATH="$T/bin:$PATH" setsid bash "$REPO/deploy/autodeploy.sh" > "$T/out" 2>&1 &
  BG=$!
}
until_called() {  # until_called <systemctl args>: waits (up to 20 s) until the fake systemctl got that call
  local _
  for _ in $(seq 1 200); do grep -qxF "systemctl $1" "$T/calls.log" 2>/dev/null && return 0; "$SLEEP" 0.1; done
  return 1
}
billy_last() { grep -E '^systemctl (start|stop) billy$' "$T/calls.log" 2>/dev/null | tail -n 1; }  # the last start/stop
changed() {  # changed <subject> <path> <content> [<path> <content> ...]: a commit on main, the working tree with these files
  local subject="$1" t="$WT_TREE" blob sub
  shift
  while [ $# -gt 1 ]; do
    blob="$(printf '%s\n' "$2" | gitr hash-object -w --stdin)"
    case "$1" in
      */*)
        sub="$(gitr ls-tree "$t:${1%%/*}" | put "${1#*/}" "100644 blob $blob")"
        t="$(gitr ls-tree "$t" | put "${1%%/*}" "040000 tree $sub")" ;;
      *) t="$(gitr ls-tree "$t" | put "$1" "100644 blob $blob")" ;;
    esac
    shift 2
  done
  commit "$subject" "$t"
}
put() {  # put <name> <mode type sha>: the ls-tree lines on stdin with that entry replaced (or added), as a new tree
  { awk -F '\t' -v n="$1" '$2 != n'; printf '%s\t%s\n' "$2" "$1"; } | gitr mktree
}
# other code, on no branch: what "manual handmade" deploys (a branch deployed by hand)
HANDC="$(gitr commit-tree "$(gitr ls-tree "$WT_TREE" | put HANDMADE "100644 blob $(echo handmade | gitr hash-object -w --stdin)")" \
  -p "$NEW" -m "Test: a branch deployed by hand")"

schema() { python3 -c "import sqlite3, sys; print(sqlite3.connect(sys.argv[1]).execute('PRAGMA user_version').fetchone()[0])" "$1"; }
running() { cat "$APP/app/VERSION" 2>/dev/null || echo old; }
js() {  # js <key>[.<key or index>...]: a value from autodeploy/state.json ('' when missing or null)
  python3 - "$AD/state.json" "$1" <<'PY'
import json, sys
try:
    with open(sys.argv[1]) as f:
        v = json.load(f)
except (OSError, ValueError):
    v = None
for k in sys.argv[2].split("."):
    if isinstance(v, list):
        v = v[int(k)] if int(k) < len(v) else None
    elif isinstance(v, dict):
        v = v.get(k)
    else:
        v = None
print("" if v is None else json.dumps(v) if isinstance(v, (dict, list)) else v)
PY
}
starts() { if [ -f "$T/starts" ]; then wc -l < "$T/starts"; else echo 0; fi; }
last() { head -n 1 "$AD/last" 2>/dev/null; }
reminders_done() { python3 -c "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); c.execute('UPDATE reminders SET done = 1'); c.commit()" "$APP/data/billy.db"; }
eq() { [ "$1" = "$2" ]; }                                       # eq <a> <b>
empty() { [ ! -s "$1" ]; }                                      # empty <file>: missing or empty (e.g. no systemctl calls)
absent() { [ ! -e "$1" ]; }                                     # absent <file>
has() { grep -qF -- "$2" "$1" 2>/dev/null; }                    # has <file> <text>
contains() { case "$1" in *"$2"*) true ;; *) false ;; esac; }  # contains <string> <text>
not() { ! "$@"; }                                               # not <check...>
fails=0
check() {  # check "what" condition...
  local what="$1"; shift
  if "$@"; then echo "  ok    $what"; else echo "  FAIL  $what"; fails=$((fails + 1)); sed 's/^/        | /' "$T/out" | tail -15; fi
}

# --- deploys by hand ------------------------------------------------------------------------------------------
echo "normal deploy (deploy.sh's bootstrap, on a server with the old layout)"
server
manual
check "the new version runs" eq "$(running)" new
check "it says so" has "$T/out" "Billy new is up"
check "exit code 0" has "$T/out" "exit=0"
check "the database was migrated" [ "$(schema "$APP/data/billy.db")" -gt 0 ]
check "a pre-deploy snapshot was taken" [ -f "$APP/backups/predeploy-test.db" ]
check "backup.sh lives outside the app folder" [ -x "$APP/bin/backup.sh" ]
check "the backup unit uses it" has "$BILLY_UNITS/billy-backup.service" "ExecStart=/bin/sh /opt/billy/bin/backup.sh"
check "autodeploy.sh lives outside the app folder" [ -x "$APP/bin/autodeploy.sh" ]
check "the auto-deploy unit uses it" has "$BILLY_UNITS/billy-autodeploy.service" "ExecStart=/bin/bash /opt/billy/bin/autodeploy.sh"
check "the auto-deploy timer is installed" [ -f "$BILLY_UNITS/billy-autodeploy.timer" ]
check "and turned on" has "$T/calls.log" "enable -q --now billy-autodeploy.timer"
check "it says auto-deploy is on" has "$T/out" "Auto-deploy is on"
check "the deploy key was made (private, 600)" eq "$(stat -c %a "$AD/key/id_ed25519")" 600
check "the lock is free again" flock -n "$APP/deploy.lock" true
check "no process of the billy user got the deploy lock (fd 9)" absent "$T/fd9.log"
check "server-deploy.sh is in bin/ too (to put back a deploy that died)" [ -f "$APP/bin/server-deploy.sh" ]
check "deploy.progress has the outcome" eq "$(sed -n 's/^stage=//p;s/^rc=//p' "$APP/deploy.progress" | tr '\n' /)" "finished/0/"
check "the code's git tree is noted (app/TREE)" eq "$(cat "$APP/app/TREE")" "$(gitr rev-parse "$NEW^{tree}")"

echo "the new code migrates the database, then fails"
server
NEW_FAILS=1 manual
check "rolled back to the old version" eq "$(running)" old
check "the snapshot was restored (old schema)" eq "$(schema "$APP/data/billy.db")" "$(schema "$APP/backups/predeploy-test.db")"
check "the old version started again" has "$T/out" "Rolled back: Billy runs"
check "exit code 1 (rolled back)" has "$T/out" "exit=1"

echo "the new code starts but never logs in"
server
NO_LOGIN=1 manual
check "rolled back" eq "$(running)" old
check "progress lines while waiting" has "$T/out" "waiting for Billy to log in"

echo "the new code never logs in, and neither does the old one"
server
NO_LOGIN=1 OLD_NO_LOGIN=1 manual
check "it says so" has "$T/out" "ROLLBACK FAILED TOO"
check "exit code 2" has "$T/out" "exit=2"

echo "a reminder is due in 2 minutes"
DUE_IN=120 server
manual
check "refused, nothing touched" has "$T/out" "NOT deployed"
check "Billy wasn't stopped" empty "$T/calls.log"
check "exit code 3" has "$T/out" "exit=3"
DUE_IN=120 server
FORCE=1 manual
check "FORCE=1 deploys anyway" eq "$(running)" new

echo "a reminder is 20 minutes overdue (Billy was down)"
DUE_IN=-1200 server
manual
check "it doesn't hold the deploy back" eq "$(running)" new

echo "the snapshot fails after Billy was stopped"
server
FAIL_BACKUP=1 manual
check "not deployed" eq "$(running)" old
check "the old version was started again" eq "$(tail -n 1 "$T/starts" 2>/dev/null)" old
check "it says what happened" has "$T/out" "Unexpected error"
check "exit code 1" has "$T/out" "exit=1"

echo "another deploy is running"
server
(exec 8>>"$APP/deploy.lock"; flock 8; sleep 1) &
for _ in $(seq 1 200); do flock -n "$APP/deploy.lock" true || break; done
manual
wait
check "it waited for it" has "$T/out" "Another deploy is running"
check "then deployed" eq "$(running)" new

echo "the SSH connection drops halfway"
server
CUT=200 NO_LOGIN=1 manual
check "the server side still rolled back" eq "$(running)" old
check "and logged it" has "$APP/deploy.log" "Rolled back: Billy runs"

echo "server-deploy.sh on its own, with new code that doesn't import"
server
BREAK=1 direct
check "not deployed" eq "$(running)" old
check "exit code 4" has "$T/out" "exit=4"
check "Billy wasn't stopped" empty "$T/calls.log"
BROKEN_SDK=1 direct
check "an AI library that doesn't import isn't deployed either" eq "$(running)" old
check "(exit code 4)" has "$T/out" "exit=4"
check "(Billy wasn't stopped)" empty "$T/calls.log"
direct
check "good code deploys (taking the lock itself)" eq "$(running)" new

echo "server-deploy.sh and everything it runs get SIGTERM while Billy is stopped for the snapshot"
server
rm -rf "$APP/app.new" && mkdir -p "$APP/app.new" && gitr archive --format=tar "$NEW" | tar -x -C "$APP/app.new"
SLOW_BACKUP=1 PATH="$T/bin:$PATH" setsid bash "$APP/app.new/deploy/server-deploy.sh" new predeploy-test 0 > "$T/out" 2>&1 &
pid=$!
until_called "stop billy"
kill -TERM -- "-$pid"  # to all its processes at once (as at a shutdown), its log (tee) too
wait "$pid"
echo "exit=$?" >> "$T/out"
check "Billy runs the old version again" eq "$(billy_last)/$(running)" "systemctl start billy/old"
check "it says it was stopped halfway" has "$T/out" "stopped halfway"
check "exit code 1 (put back)" has "$T/out" "exit=1"
check "deploy.progress says so" eq "$(sed -n 's/^stage=//p;s/^rc=//p' "$APP/deploy.progress" | tr '\n' /)" "finished/1/"

echo "the upload breaks off halfway"
server
TRUNCATE=300000 manual
check "exit code 4 (nothing touched), not 'rollback failed'" has "$T/out" "exit=4"
check "it says the upload failed" has "$T/out" "The upload failed: NOT deployed"
check "Billy wasn't touched" empty "$T/calls.log"
check "no half upload left behind" eq "$(ls -d "$APP"/upload.* "$APP/app.new" 2>/dev/null)" ""

echo "a deploy by hand of code whose server-deploy.sh doesn't parse"
BROKEN="$(changed "Test: a typo in server-deploy.sh" deploy/server-deploy.sh "$(gitr cat-file -p "$WT_TREE:deploy/server-deploy.sh")
fi")"
gitr update-ref refs/heads/main "$NEW"
server
UPLOAD="$BROKEN" manual
check "exit code 4 (nothing touched)" has "$T/out" "exit=4"
check "it says why" has "$T/out" "syntax error: NOT deployed"
check "Billy wasn't touched" empty "$T/calls.log"

echo "the first deploy (old layout) doesn't come up"
server
NO_LOGIN=1 manual
check "rolled back" eq "$(running)" old
check "GitHub's pinned host keys are in place for auto-deploy anyway" cmp -s "$REPO/deploy/github_known_hosts" "$AD/known_hosts"

echo "links planted in Billy's data folder, then a rollback that restores the snapshot"
server
echo "not a database" > "$T/victim_restore"
echo x > "$T/victim_chmod" && chmod 755 "$T/victim_chmod"
ln -s "$T/victim_restore" "$APP/data/billy.db.restore"
ln -s "$T/victim_chmod" "$APP/data/billy.db-x"
NEW_FAILS=1 manual
check "the snapshot was restored" eq "$(schema "$APP/data/billy.db")" "$(schema "$APP/backups/predeploy-test.db")"
check "not through the planted link" eq "$(cat "$T/victim_restore")" "not a database"
check "no chmod through a link either" eq "$(stat -c %a "$T/victim_chmod")" 755
check "the database is a file, not a link" not test -L "$APP/data/billy.db"

# --- automatic deploys ----------------------------------------------------------------------------------------
echo "auto-deploy: nothing new on main"
server_v
gitr update-ref refs/heads/main "$(git -C "$REPO" rev-parse "$OLD_REV")"
auto
check "nothing happens" empty "$T/calls.log"
check "no tests" absent "$T/tests.log"
check "state up_to_date" eq "$(js state)" up_to_date
check "running = main" eq "$(js running)/$(js main)" "$OLD_SHORT/$OLD_SHORT"
auto
check "the next run logs nothing" eq "$(cat "$T/out")" "exit=0"
gitr update-ref refs/heads/main "$NEW"

echo "auto-deploy: a new commit on main (the real test run)"
server_v
BILLY_TEST_CMD='' auto
check "the tests ran and passed" has "$AD/tests.out" " passed"
check "the new version runs" eq "$(running)" "$NEW_SHORT"
check "state up_to_date" eq "$(js state)" up_to_date
check "last_deploy: deployed" eq "$(js last_deploy.result)" deployed
check "last_deploy: rev and from" eq "$(js last_deploy.rev)/$(js last_deploy.from)" "$NEW_SHORT/$OLD_SHORT"
check "last_deploy: an id" contains "$(js last_deploy.id)" "-$NEW_SHORT"
check "last_deploy: the subject" eq "$(js last_deploy.subject)" "Test: the new version"
check "last_deploy: the commits, newest first" eq "$(js last_deploy.commits.0.sha) $(js last_deploy.commits.0.subject)" "$NEW_SHORT Test: the new version"
check "last_deploy: the earlier ones too" [ -n "$(js last_deploy.commits.1.sha)" ]
check "last_deploy: at most 10" eq "$(js last_deploy.commits.10)" ""
check "state.json is readable by Billy" eq "$(stat -c %a "$AD/state.json")" 644
check "never left half-written" absent "$AD/state.json.tmp"
check "a pre-deploy snapshot was taken" [ -f "$(echo "$APP/backups/predeploy-"*"-$NEW_SHORT.db")" ]
check "the deploy log says it was automatic" has "$APP/deploy.log" "deploying $NEW_SHORT (automatic)"
check "one journal line per change" [ "$(grep -c . "$T/out")" -le 4 ]
check "the tests ran in a venv of their own" eq "$(cat "$T/venvs.log")" "$AD/testvenv"
check "pip never read the copy the billy user owns" not has "$T/pip.log" "$AD/build"
check "no process of the billy user got the deploy lock (fd 9)" absent "$T/fd9.log"
: > "$T/calls.log"
auto
check "the next run does nothing" empty "$T/calls.log"
check "and logs nothing" eq "$(cat "$T/out")" "exit=0"
check "GitHub's pinned host keys are in place" cmp -s "$APP/app/deploy/github_known_hosts" "$AD/known_hosts"

echo "auto-deploy: the tests fail"
server_v
FAKE_TESTS_FAIL=1 auto
check "not deployed" eq "$(running)" "$OLD_SHORT"
check "Billy untouched" empty "$T/calls.log"
check "state failed" eq "$(js state)" failed
check "last_deploy tests_failed" eq "$(js last_deploy.result)" tests_failed
check "with the test output" contains "$(js last_deploy.detail)" "FAILED tests/test_timecalc.py"
auto
check "not tested again next run" eq "$(wc -l < "$T/tests.log")" 1
check "nor deployed" empty "$T/calls.log"
check "still failed" eq "$(js state)" failed

echo "auto-deploy: the new code never logs in"
server_v
NO_LOGIN=1 DEPLOY_WEBHOOK_URL=https://discord.example/api/webhooks/1/x auto
check "rolled back" eq "$(running)" "$OLD_SHORT"
check "last_deploy rolled_back" eq "$(js last_deploy.result)" rolled_back
check "state failed" eq "$(js state)" failed
check "no webhook (Billy can announce it himself)" absent "$T/hook.json"
n="$(starts)"
auto
check "not tried again" eq "$(starts)/$(running)" "$n/$OLD_SHORT"

echo "auto-deploy: the rollback fails too"
server_v
echo "DEPLOY_WEBHOOK_URL=https://discord.example/api/webhooks/1/abc" >> "$APP/.env"
NO_LOGIN=1 OLD_NO_LOGIN=1 auto
check "last_deploy rollback_failed" eq "$(js last_deploy.result)" rollback_failed
check "the webhook got the URL (on stdin) and a safe JSON message" python3 - "$T/hook.cfg" "$T/hook.json" <<'PY'
import json, sys
cfg = open(sys.argv[1]).read()
msg = json.load(open(sys.argv[2]))
assert 'url = "https://discord.example/api/webhooks/1/abc"' in cfg, cfg
assert msg["allowed_mentions"] == {"parse": []}, msg
assert "Billy is DOWN" in msg["content"], msg
PY

echo "auto-deploy: a reminder is due in 2 minutes"
DUE_IN=120 server_v
auto
check "waits" eq "$(js state)" waiting
check "and says why" contains "$(js detail)" "a reminder is due at "
check "Billy untouched, no tests yet" eq "$(starts)/$(cat "$T/tests.log" 2>/dev/null)" "0/"
auto
check "still waiting next minute" eq "$(js state)" waiting
reminders_done
auto
check "deploys once it's quiet" eq "$(running)" "$NEW_SHORT"

echo "auto-deploy: Billy answered a message a minute ago"
server_v
python3 - "$APP/data/billy.db" <<'PY'
import sqlite3, sys, time
c = sqlite3.connect(sys.argv[1])
cols = [r[1] for r in c.execute("PRAGMA table_info(answers)")]
if not cols:  # an old version that doesn't keep answers yet
    c.execute("CREATE TABLE answers (message_id INTEGER PRIMARY KEY, created_ts REAL NOT NULL)")
    cols = ["message_id", "created_ts"]
row = dict.fromkeys(cols, 0) | {"message_id": 1, "created_ts": time.time() - 60}
c.execute(f"INSERT INTO answers ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", [row[k] for k in cols])
c.commit()
PY
auto
check "waits" eq "$(js state)/$(running)" "waiting/$OLD_SHORT"
check "and says why" contains "$(js detail)" "Billy answered a message at "

echo "auto-deploy: Billy is answering a message"
answering() {  # answering <seconds ago>: Billy's note that he has been answering a message since then
  python3 - "$APP/data/billy.db" "$1" <<'PY'
import sqlite3, sys, time
c = sqlite3.connect(sys.argv[1])
c.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('answering_since', ?)", (str(time.time() - float(sys.argv[2])),))
c.commit()
PY
}
server_v
answering 30
auto
check "waits" eq "$(js state)/$(running)" "waiting/$OLD_SHORT"
check "and says why" contains "$(js detail)" "Billy is answering a message"
answering 3600
auto
check "a note left by a run that stopped long ago doesn't hold it up" eq "$(running)" "$NEW_SHORT"

echo "auto-deploy: server-deploy.sh refuses (a reminder came due meanwhile)"
DUE_IN=120 server_v
BILLY_QUIET_MIN=0 auto
check "waiting" eq "$(js state)/$(running)" "waiting/$OLD_SHORT"
check "not marked as handled" absent "$AD/last"
reminders_done
auto
check "tried again next minute" eq "$(running)" "$NEW_SHORT"

echo "auto-deploy: paused"
server_v
mkdir -p "$AD" && touch "$AD/pause"
auto
check "state paused" eq "$(js state)" paused
check "nothing happens" eq "$(starts)/$(running)" "0/$OLD_SHORT"

echo "auto-deploy: a deploy by hand is running"
server_v
exec 8>>"$APP/deploy.lock"
flock 8
auto
exec 8>&-
check "skipped quietly" eq "$(cat "$T/out")" "exit=0"
check "nothing written or deployed" eq "$(starts)/$(running)/$(js state)" "0/$OLD_SHORT/"

echo "auto-deploy: GitHub can't be reached"
server_v
BILLY_REPO="$T/nowhere.git" auto
check "state unreachable" eq "$(js state)" unreachable
check "nothing happens" eq "$(starts)/$(running)" "0/$OLD_SHORT"
check "the run itself doesn't fail (no failing unit every minute)" has "$T/out" "exit=0"

echo "auto-deploy: GitHub doesn't know the deploy key yet"
server_v
BILLY_REPO=git@github.com:Blotgjutarn/billy.git auto
check "state needs_key" eq "$(js state)" needs_key
check "with the public key" eq "$(js pubkey)" "$(cat "$AD/key/id_ed25519.pub")"
for o in "-F /dev/null" "-i $AD/key/id_ed25519" "IdentitiesOnly=yes" "UserKnownHostsFile=$AD/known_hosts" \
  "GlobalKnownHostsFile=/dev/null" "StrictHostKeyChecking=yes" "BatchMode=yes"; do
  check "git's ssh gets: $o" has "$T/ssh.log" "$o"
done
rm -f "$AD/key/id_ed25519.pub"
BILLY_REPO=git@github.com:Blotgjutarn/billy.git auto
check "a lost public key is made again" contains "$(js pubkey)" "$(ssh-keygen -y -f "$AD/key/id_ed25519" | cut -d ' ' -f 1,2)"
BILLY_REPO=git@github.com:Blotgjutarn/billy.git auto --setup
check "--setup shows the key" has "$T/out" "$(cat "$AD/key/id_ed25519.pub")"
check "and where to add it" has "$T/out" "GitHub -> Blotgjutarn/billy -> Settings -> Deploy keys -> Add deploy key"
check "read-only" has "$T/out" 'Leave "Allow write access" OFF'

echo "auto-deploy: a deploy of another commit by hand"
server_v
auto
manual handmade
auto
check "isn't overridden while main stays" eq "$(running)/$(js state)" "handmade/up_to_date"
check "and says so" contains "$(js detail)" "handmade was deployed by hand"
MOVED="$(commit "Test: main moves")"
auto
check "main moves: deployed" eq "$(running)" "${MOVED:0:7}"

echo "auto-deploy: a deploy by hand while main waits for a quiet moment"
DUE_IN=120 server_v
gitr update-ref refs/heads/main "$NEW"
auto
check "main is waiting" eq "$(js state)" waiting
FORCE=1 manual handmade
check "the deploy by hand says main stays out" has "$T/out" "auto-deploy leaves this version alone"
reminders_done
auto
check "main isn't deployed over it once quiet" eq "$(running)/$(js state)" "handmade/up_to_date"
gitr update-ref refs/heads/main "$MOVED"

echo "auto-deploy: main gets the same code (the merge of a branch deployed by hand)"
server_v
manual "$NEW_SHORT"
: > "$T/calls.log"
MERGE="$(commit "Merge pull request #2")"
auto
check "no restart" empty "$T/calls.log"
check "still running it" eq "$(running)" "$NEW_SHORT"
check "marked as done, up to date" eq "$(last)/$(js state)" "$MERGE/up_to_date"

echo "auto-deploy: main gets the same code by a squash merge (the branch's own commit never reaches main)"
server_v
TIP="$(gitr commit-tree "$WT_TREE" -p "$(git -C "$REPO" rev-parse HEAD)" -m "Test: the branch")"
UPLOAD="$TIP" manual "${TIP:0:7}"
: > "$T/calls.log"
SQUASH="$(commit "Test: the branch, squashed")"
auto
check "no restart" empty "$T/calls.log"
check "marked as done, up to date" eq "$(last)/$(js state)" "$SQUASH/up_to_date"

echo "auto-deploy: a run died before its deploy touched Billy"
server_v
gitr update-ref refs/heads/main "$NEW"
mkdir -p "$AD" && echo "$NEW" > "$AD/attempt"
auto
check "nothing happened, so that commit is simply tried again" eq "$(running)/$(js state)" "$NEW_SHORT/up_to_date"
check "the marker is gone" absent "$AD/attempt"

echo "auto-deploy: main is older than auto-deploy"
server_v
gitr update-ref refs/heads/main "$(git -C "$REPO" rev-parse "$OLD_REV^")"
auto
check "not deployed" eq "$(starts)/$(running)/$(js state)" "0/$OLD_SHORT/failed"
check "says why" contains "$(js detail)" "deploy it by hand"
gitr update-ref refs/heads/main "$NEW"

echo "auto-deploy: a deploy by hand fails while main has a new commit"
server_v
gitr update-ref refs/heads/main "$NEW"
NO_LOGIN=1 manual handmade
check "rolled back" eq "$(running)" "$OLD_SHORT"
check "main isn't put aside for that" not has "$T/out" "leaves this version alone"
auto
check "main's commit is deployed next run" eq "$(running)" "$NEW_SHORT"

echo "auto-deploy: a deploy by hand of main's own commit fails"
server_v
NO_LOGIN=1 manual "$NEW_SHORT"
check "rolled back" eq "$(running)" "$OLD_SHORT"
check "auto-deploy won't try it" eq "$(last)/$(js state)" "$NEW/failed"
n="$(starts)"
auto
check "and doesn't" eq "$(starts)/$(running)" "$n/$OLD_SHORT"

echo "auto-deploy: a deploy by hand while GitHub can't be reached, and main waits for a quiet moment"
DUE_IN=120 server_v
auto
check "main is waiting" eq "$(js state)" waiting
FORCE=1 BILLY_REPO="$T/nowhere.git" manual handmade
check "the deploy by hand couldn't ask GitHub" has "$T/out" "can't reach GitHub"
reminders_done
auto
check "main isn't deployed over it once quiet" eq "$(running)/$(js state)" "handmade/up_to_date"
check "and says why" contains "$(js detail)" "handmade was deployed by hand"
MOVED2="$(commit "Test: main moves again")"
auto
check "main moves: deployed" eq "$(running)" "${MOVED2:0:7}"
gitr update-ref refs/heads/main "$NEW"

echo "auto-deploy: a deploy by hand whose upload stalls doesn't hold the lock"
server_v
( "$SLEEP" 3 ) | PATH="$T/bin:$PATH" bash -c "$(boot)" > "$T/out.stalled" 2>&1 &
pid=$!
"$SLEEP" 0.5
check "the lock is free while the upload stalls" flock -n "$APP/deploy.lock" true
auto
check "auto-deploy isn't locked out" eq "$(running)" "$NEW_SHORT"
wait "$pid"
check "the stalled upload fails without touching anything" has "$T/out.stalled" "The upload failed: NOT deployed"
check "and leaves nothing behind" eq "$(ls -d "$APP"/upload.* 2>/dev/null)" ""

echo "auto-deploy: main's server-deploy.sh doesn't parse"
server_v
echo "DEPLOY_WEBHOOK_URL=https://discord.example/api/webhooks/1/abc" >> "$APP/.env"
gitr update-ref refs/heads/main "$BROKEN"
auto
check "not deployed, Billy untouched" eq "$(starts)/$(running)" "0/$OLD_SHORT"
check "no_import, not 'rollback failed'" eq "$(js last_deploy.result)/$(js state)" "no_import/failed"
check "no 'Billy is down' alarm" absent "$T/hook.json"
gitr update-ref refs/heads/main "$NEW"

echo "auto-deploy: a commit changes the requirements and its tests fail (the real test run)"
req="$(printf 'discord.py~=3.0\ntzdata\n' | gitr hash-object -w --stdin)"
one="$(printf 'def test_fail():\n    assert False\n' | gitr hash-object -w --stdin)"
t1="$(gitr ls-tree "$WT_TREE" | put tests "040000 tree $(printf '100644 blob %s\ttest_zz_fail.py\n' "$one" | gitr mktree)")"
FAILING="$(commit "Test: discord.py 3, and its tests fail" "$(gitr ls-tree "$t1" | put requirements.txt "100644 blob $req")")"
server_v
BILLY_TEST_CMD='' auto
check "not deployed" eq "$(running)/$(js last_deploy.result)/$(last)" "$OLD_SHORT/tests_failed/$FAILING"
check "the failing test is in the detail" contains "$(js last_deploy.detail)" "test_fail"
check "the tests ran in a venv of their own" eq "$(cat "$T/venvs.log")" "$AD/testvenv"
check "with the commit's requirements, read from git as root" has "$T/pip.log" "$AD/testvenv/bin/python -m pip install -q -r $AD/test-requirements.txt pytest"
check "(the new ones)" has "$T/pip.log" "discord.py~=3.0"
check "the venv Billy runs on wasn't touched" not has "$T/pip.log" "$APP/venv/bin/python"
gitr update-ref refs/heads/main "$NEW"

echo "auto-deploy is stopped (SIGTERM) while the tests run"
server_v
FAKE_TESTS_SLOW=5 auto_bg
for _ in $(seq 1 100); do [ -s "$T/tests.log" ] && break; "$SLEEP" 0.1; done
kill -TERM "$BG"
wait "$BG"
rc=$?
kill -TERM -- "-$BG" 2>/dev/null  # the fake test run, left alone by the stopped script (systemd would kill it)
check "it stops right away, Billy untouched" eq "$rc/$(starts)" "143/0"
check "nothing marked as handled" absent "$AD/last"
auto
check "the next run tests and deploys it" eq "$(running)" "$NEW_SHORT"

echo "auto-deploy is stopped (SIGTERM) while Billy is stopped for the deploy"
server_v
SLOW_BACKUP=1 auto_bg
until_called "stop billy"
kill -TERM "$BG"
wait "$BG"
check "Billy runs the old version again" eq "$(billy_last)/$(running)" "systemctl start billy/$OLD_SHORT"
check "recorded as rolled back" eq "$(js last_deploy.result)/$(js state)" "rolled_back/failed"
check "and why" contains "$(js detail)" "was stopped halfway"
check "the run is over (no attempt left)" absent "$AD/attempt"
n="$(starts)"
auto
check "not tried again" eq "$(starts)/$(running)" "$n/$OLD_SHORT"

echo "auto-deploy is stopped while the server shuts down"
server_v
touch "$T/shutting_down"
SLOW_BACKUP=1 auto_bg
until_called "stop billy"
kill -TERM "$BG"
wait "$BG"
rm -f "$T/shutting_down"
check "the old code is back, left for the boot to start" eq "$(billy_last)/$(running)" "systemctl stop billy/$OLD_SHORT"
check "rolled back, no 'Billy is down'" eq "$(js last_deploy.result)" rolled_back

echo "auto-deploy dies (a power cut) while the new code is starting"
server_v
FAKE_SLEEP=0.3 NO_LOGIN=1 auto_bg
until_called "start billy"
"$SLEEP" 0.5
kill -KILL -- "-$BG"
wait "$BG" 2>/dev/null
check "(the new code was left in place, never seen logging in)" eq "$(running)" "$NEW_SHORT"
auto
check "the next run puts the old version back" eq "$(billy_last)/$(running)" "systemctl start billy/$OLD_SHORT"
check "and the snapshot" eq "$(schema "$APP/data/billy.db")" "$(schema "$(echo "$APP"/backups/predeploy-*-"$NEW_SHORT".db)")"
check "recorded as rolled back, not up to date" eq "$(js last_deploy.result)/$(js state)" "rolled_back/failed"
n="$(starts)"
auto
check "not tried again" eq "$(starts)/$(running)" "$n/$OLD_SHORT"

echo "auto-deploy: a deploy by hand died (a power cut) after switching the code"
server_v
upload handmade | FAKE_SLEEP=0.3 NO_LOGIN=1 PATH="$T/bin:$PATH" setsid bash -c "$(boot handmade)" > "$T/out" 2>&1 &
pid=$!
until_called "start billy"
"$SLEEP" 0.5
kill -KILL -- "-$pid"
wait "$pid" 2>/dev/null
check "(the new code was left in place)" eq "$(running)" handmade
mkdir -p "$AD" && touch "$AD/pause"  # the killed deploy never got as far as setting auto-deploy up
auto
check "the next auto-deploy run puts the old version back (even paused)" eq "$(billy_last)/$(running)" "systemctl start billy/$OLD_SHORT"
check "and says so" has "$T/out" "died halfway: put back"
auto
check "and otherwise stays paused" eq "$(js state)/$(running)" "paused/$OLD_SHORT"
rm "$AD/pause"
auto
check "then main is deployed as usual" eq "$(running)" "$NEW_SHORT"

echo "a deploy by hand right after one that died halfway"
server_v
upload handmade | FAKE_SLEEP=0.3 NO_LOGIN=1 PATH="$T/bin:$PATH" setsid bash -c "$(boot handmade)" > "$T/out" 2>&1 &
pid=$!
until_called "start billy"
"$SLEEP" 0.5
kill -KILL -- "-$pid"
wait "$pid" 2>/dev/null
manual
check "it puts that one back first" has "$T/out" "died halfway: putting the previous version back first"
check "then deploys" eq "$(running)" new
check "keeping the version that really ran as app.old" eq "$(cat "$APP/app.old/VERSION")" "$OLD_SHORT"

if [ "$fails" = 0 ]; then echo "All deploy checks passed."; else echo "$fails deploy check(s) FAILED."; exit 1; fi
