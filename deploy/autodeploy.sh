#!/usr/bin/env bash
# Automatic deploys. Installed by server-deploy.sh as /opt/billy/bin/autodeploy.sh (outside the app folder, like
# backup.sh, so a rollback never breaks it) and run every minute as root by billy-autodeploy.timer.
# Pull-based: the server asks GitHub for the newest commit on main with a read-only deploy key, so GitHub never
# gets access to the server. A new commit is tested (the full test suite, as the billy user, in a venv of its own),
# then deployed by the same server-deploy.sh as a deploy by hand, at a quiet moment: no reminder due in the next
# BILLY_QUIET_MIN minutes and nobody talking to Billy. Every run writes autodeploy/state.json, which Billy reads to
# announce deploys in Discord. A commit that failed is never tried again (no restart loops): the next one on main is.
# A deploy by hand of another commit isn't overridden either until main moves.
# A deploy that was stopped halfway (the service stopped, the server shut down) puts the previous version back
# before this script exits; one that died (killed, power cut) is put back by the next run, from deploy.progress.
#   autodeploy.sh --setup              makes the deploy key and says whether GitHub accepts it. server-deploy.sh
#                                      runs it after each deploy by hand (--deployed-by-hand <rev> <start time>,
#                                      or --failed-by-hand <rev>): the commit on main from before a deploy by hand
#                                      isn't deployed over that version, only the next one is
#   touch /opt/billy/autodeploy/pause  pauses auto-deploy (rm the file to resume)
# Settings (environment): BILLY_HOME, BILLY_REPO, BILLY_BRANCH, BILLY_QUIET_MIN, BILLY_TEST_CMD (run in the
# unpacked commit instead of the normal test run), DEPLOY_WEBHOOK_URL (or in $BILLY_HOME/.env: a Discord webhook
# that is told when a deploy left Billy down, the one thing Billy can't announce himself).
set -uo pipefail  # no -e: every failure is handled, and the state file always says what happened

HOME_DIR="${BILLY_HOME:-/opt/billy}"
REPO="${BILLY_REPO:-git@github.com:Blotgjutarn/billy.git}"
BRANCH="${BILLY_BRANCH:-main}"
QUIET_MIN="${BILLY_QUIET_MIN:-10}"
AD="$HOME_DIR/autodeploy"
KEY="$AD/key/id_ed25519"
KNOWN="$AD/known_hosts"
SRC="$AD/src"    # a bare clone of the repository (full history, for commit lists and same-code checks)
BUILD="$AD/build"  # where the tests run, owned by billy
TESTVENV="$AD/testvenv"  # the tests' venv: pip never touches the one Billy runs on for a commit that isn't deployed
HAND="$AD/hand"  # "<version> <unix time> <main as last seen>" of the last deploy by hand (GitHub may not answer then)
PROGRESS="$HOME_DIR/deploy.progress"  # how far the last deploy got, and its exit code (written by server-deploy.sh)
PY="$HOME_DIR/venv/bin/python"

# Git sees only what is set here (no git or ssh settings from elsewhere, e.g. a URL rewrite that would bypass the
# deploy key), and GitHub's host key must be the pinned one.
unset GIT_CONFIG_PARAMETERS GIT_CONFIG_COUNT GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY \
  GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_NAMESPACE GIT_SSH GIT_ASKPASS SSH_ASKPASS
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_TERMINAL_PROMPT=0
GIT_SSH_COMMAND="ssh -F /dev/null -i $(printf %q "$KEY") -o IdentitiesOnly=yes -o BatchMode=yes"
GIT_SSH_COMMAND+=" -o UserKnownHostsFile=$(printf %q "$KNOWN") -o GlobalKnownHostsFile=/dev/null -o StrictHostKeyChecking=yes"
GIT_SSH_COMMAND+=" -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=4"
export GIT_SSH_COMMAND

RUNNING=""  # the version Billy runs (app/VERSION)
MAIN=""     # the newest commit on the branch, short
PUBKEY=""
STATE=""
DETAIL=""
LOG=1       # 1: a changed state is logged (one line in the journal); --setup prints its own text instead
BUSY=0      # 1 while a deploy is on: a stop request then lets it put things back and be recorded first
CHILD=""    # the server-deploy.sh that runs
STOPPED=0   # 1 once the service was asked to stop

# The service is being stopped (systemctl stop, a timeout, the server shutting down). billy-autodeploy.service
# sends that to this script only (KillMode=mixed), so a deploy can put the previous version back before it ends.
# shellcheck disable=SC2317  # called by the TERM/INT trap
on_signal() {
  STOPPED=1
  if [ "$BUSY" != 1 ]; then exit 143; fi  # nothing touched yet (git, the tests): this commit is tried again next run
  trap '' TERM INT
  if [ -n "$CHILD" ]; then kill -TERM "$CHILD" 2>/dev/null; fi
}

waitfor() {  # waitfor <pid>: its exit code, waiting through stop requests
  while kill -0 "$1" 2>/dev/null; do wait "$1"; done
  wait "$1"
}

state() {  # state <state> [detail]: writes state.json for Billy (atomically), logs a line when it changed
  STATE="$1"
  DETAIL="${2:-}"
  python3 - "$AD" "$STATE" "$DETAIL" "$RUNNING" "$MAIN" "$PUBKEY" "$LOG" <<'PY'
import json, os, sys, time

ad, state, detail, running, main, pubkey, log = sys.argv[1:8]


def load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


path = os.path.join(ad, "state.json")
prev = load(path) or {}
data = {
    "checked_ts": time.time(),
    "state": state,
    "running": running or None,
    "main": main or prev.get("main"),
    "detail": detail,
    "pubkey": (pubkey or None) if state == "needs_key" else None,
    "last_deploy": load(os.path.join(ad, "last_deploy.json")),
}
tmp = path + ".tmp"
with open(tmp, "w") as f:
    json.dump(data, f, indent=2)
    f.write("\n")
    f.flush()
    os.fsync(f.fileno())
os.chmod(tmp, 0o644)
os.replace(tmp, path)
if log == "1" and (prev.get("state"), prev.get("detail")) != (state, detail):
    print(state + (f": {detail}" if detail else ""))
PY
}

handled() {  # handled <sha> <state> [detail]: this commit is dealt with (never tried again), and the state
  printf '%s\n%s\t%s\n' "$1" "$2" "${3:-}" > "$AD/last.tmp" && mv -f "$AD/last.tmp" "$AD/last"
  state "$2" "${3:-}"
}

# record <result> <sha> <from commit or ''> <from version> <subject> <output file or ''>: last_deploy.json, which
# Billy announces
record() {
  local commits=""
  if [ -n "$3" ]; then
    commits=$(git -C "$SRC" log --abbrev=7 --format='%h%x09%s' -n 10 "$3..$2" 2>/dev/null)
  fi
  COMMITS="$commits" python3 - "$AD" "$1" "${2:0:7}" "$4" "$5" "$6" <<'PY'
import json, os, sys, time

ad, result, rev, frm, subject, out = sys.argv[1:7]
commits = []
for line in os.environ["COMMITS"].splitlines():
    sha, _, subj = line.partition("\t")
    if sha:
        commits.append({"sha": sha, "subject": subj})
detail = ""
if out:
    try:
        with open(out, encoding="utf-8", errors="replace") as f:
            lines = f.read().strip().splitlines()
        detail = "\n".join(lines[-25:])[-1500:]
    except OSError:
        pass
ts = time.time()
data = {
    "id": f"{ts:.0f}-{rev}",
    "ts": ts,
    "rev": rev,
    "from": frm or None,
    "result": result,
    "subject": subject,
    "commits": commits[:10],
    "detail": detail,
}
path = os.path.join(ad, "last_deploy.json")
with open(path + ".tmp", "w") as f:
    json.dump(data, f, indent=2)
    f.write("\n")
    f.flush()
    os.fsync(f.fileno())
os.chmod(path + ".tmp", 0o644)
os.replace(path + ".tmp", path)
PY
}

alert() {  # alert <text>: posts to the optional webhook (Billy is down and can't post). Never fatal.
  local url="${DEPLOY_WEBHOOK_URL:-}"
  if [ -z "$url" ] && [ -f "$HOME_DIR/.env" ]; then
    url=$(sed -n 's/^DEPLOY_WEBHOOK_URL=//p' "$HOME_DIR/.env" | tail -n 1 | tr -d '\r"'"'")
  fi
  [ -n "$url" ] || return 0
  # the URL is a secret: it goes to curl on stdin, not on the command line where other users could see it
  python3 -c 'import json, sys; print(json.dumps({"content": sys.argv[1], "allowed_mentions": {"parse": []}}))' \
    "$1" > "$AD/alert.json" &&
    printf 'url = "%s"\n' "$url" |
    curl -fsS -m 15 -o /dev/null -K - -H "Content-Type: application/json" --data-binary @"$AD/alert.json" ||
    echo "(could not post the alert to the webhook)"
}

version() {  # the version in app/VERSION ('' when there is none: a server deployed before VERSION existed)
  if [ -f "$HOME_DIR/app/VERSION" ]; then tr -d '[:space:]' < "$HOME_DIR/app/VERSION"; fi
}

read_running() { RUNNING=$(version); }

is_sha() { case "$1" in "" | *[!0-9a-f]*) return 1 ;; esac; [ "${#1}" -ge 7 ]; }

is_running() {  # is_running <sha>: does Billy run this commit?
  is_sha "$RUNNING" && case "$1" in "$RUNNING"*) true ;; *) false ;; esac
}

running_commit() {  # the full sha of the running version, if the history has it
  is_sha "$RUNNING" && git -C "$SRC" rev-parse -q --verify "$RUNNING^{commit}" 2>/dev/null
}

same_code() {  # same_code <sha>: is it exactly the code that runs now (e.g. the merge of a branch deployed by hand)?
  local want have run
  want=$(git -C "$SRC" rev-parse -q --verify "$1^{tree}" 2>/dev/null) || return 1
  # app/TREE: the tree of the code that was deployed. It also covers a branch that GitHub squashed or rebased, whose
  # own commit never reaches main's history.
  have=""
  if [ -f "$HOME_DIR/app/TREE" ]; then have=$(tr -d '[:space:]' < "$HOME_DIR/app/TREE"); fi
  if [ -z "$have" ]; then
    run=$(running_commit) || return 1
    have=$(git -C "$SRC" rev-parse -q --verify "$run^{tree}" 2>/dev/null) || return 1
  fi
  [ -n "$want" ] && [ "$want" = "$have" ]
}

progress_get() { sed -n "s/^$1=//p" "$PROGRESS" 2>/dev/null | head -n 1; }

seen_main() {  # the commit on main the last run saw (state.json)
  python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("main") or "")' "$AD/state.json" 2>/dev/null
}

prepare() {  # the folders, the deploy key and GitHub's pinned host keys
  install -d -m 755 "$AD" && install -d -m 700 "$AD/key" || return 1
  if [ ! -s "$KEY" ]; then
    rm -f "$KEY" "$KEY.pub"
    ssh-keygen -q -t ed25519 -N '' -C "billy-autodeploy@$(uname -n)" -f "$KEY" < /dev/null || return 1
  fi
  chmod 600 "$KEY"
  if [ ! -s "$KEY.pub" ]; then  # the public half went missing: it is what GitHub needs, so make it again
    ssh-keygen -y -f "$KEY" > "$KEY.pub.tmp" 2>/dev/null && mv -f "$KEY.pub.tmp" "$KEY.pub"
  fi
  PUBKEY=$(cat "$KEY.pub" 2>/dev/null)
  # server-deploy.sh installs the pinned keys next to this script, before it touches Billy, so they are there even
  # when the code that runs is older than auto-deploy (e.g. after the first deploy rolled back)
  local pinned="$HOME_DIR/bin/github_known_hosts"
  if [ ! -f "$pinned" ]; then pinned="$HOME_DIR/app/deploy/github_known_hosts"; fi
  if [ -f "$pinned" ] && ! cmp -s "$pinned" "$KNOWN"; then install -m 644 "$pinned" "$KNOWN"; fi
  return 0
}

git_error() {  # the last lines git wrote to stderr, on one line
  grep -v '^[[:space:]]*$' "$AD/git.err" 2>/dev/null | tail -n 3 | tr '\n' ' ' | cut -c 1-300
}

ls_remote() {  # sets REMOTE_SHA to the branch's newest commit; on failure writes the state and returns 1
  local out rc err
  REMOTE_SHA=""
  if ! command -v git >/dev/null; then
    state error "git isn't installed on the server (apt-get install -y git)"
    return 1
  fi
  out=$(git ls-remote --exit-code "$REPO" "refs/heads/$BRANCH" 2>"$AD/git.err")
  rc=$?
  if [ "$rc" = 0 ]; then
    REMOTE_SHA="${out%%[[:space:]]*}"
    if is_sha "$REMOTE_SHA"; then
      MAIN="${REMOTE_SHA:0:7}"
      return 0
    fi
    state error "git ls-remote gave something unexpected: ${out:0:100}"
    return 1
  fi
  if [ "$rc" = 2 ]; then
    state error "there is no branch $BRANCH in the repository"
    return 1
  fi
  if grep -q -e "Permission denied" -e "publickey" "$AD/git.err"; then
    state needs_key "GitHub doesn't accept the server's deploy key yet"
  elif grep -q "Repository not found" "$AD/git.err"; then
    state needs_key "GitHub says the repository is not found: is the deploy key added to it?"
  else
    err=$(git_error)
    state unreachable "${err:-git ls-remote failed}"
  fi
  return 1
}

quiet_problem() {  # prints why this is a bad moment to restart Billy (nothing when it's quiet)
  local db="$HOME_DIR/data/billy.db"
  [ -f "$db" ] || return 0
  # As billy, read-only: root must never create files in Billy's data folder (he couldn't write them). Without the
  # deploy lock (fd 9): no process of the billy user gets to hold it.
  runuser -u billy -- "$PY" - "$db" "$QUIET_MIN" <<'PY' 2>/dev/null 9>&-
import sqlite3, sys, time
from pathlib import Path

db, quiet_min = sys.argv[1], float(sys.argv[2])
now = time.time()


def clock(ts):
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        return datetime.fromtimestamp(ts, ZoneInfo("Europe/London")).strftime("%H:%M:%S")
    except Exception:
        return time.strftime("%H:%M:%S", time.localtime(ts))


try:
    con = sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
except sqlite3.Error:
    sys.exit()


def first(sql, *args):
    try:
        return con.execute(sql, args).fetchone()
    except sqlite3.Error:  # a table or column an older schema doesn't have
        return None


# A reminder more than 10 minutes late isn't being delivered anyway (Billy is down, or gave up retrying it).
row = first("SELECT MIN(due_ts) FROM reminders WHERE done = 0 AND due_ts > ? AND due_ts < ?", now - 600, now + quiet_min * 60)
if row and row[0] is not None:
    print(f"a reminder is due at {clock(row[0])} (server time)")
    sys.exit()
row = first("SELECT MAX(created_ts) FROM answers")
if row and row[0] is not None and row[0] > now - 180:
    print(f"Billy answered a message at {clock(row[0])} (server time)")
    sys.exit()
# Billy is answering a message or an edit (seconds, a minute or two with the AI or a search; an older note was
# left by a run that stopped)
row = first("SELECT value FROM meta WHERE key = 'answering_since'")
try:
    since = float(row[0]) if row else None
except (TypeError, ValueError):
    since = None
if since is not None and since > now - 600:
    print(f"Billy is answering a message (since {clock(since)} server time)")
PY
}

fetch() {  # fetch <sha>: makes sure the commit is in src (cloned on first use). 1: fetch failed, 2: the branch moved
  if [ ! -d "$SRC/objects" ]; then
    rm -rf "$SRC"
    { git init -q --bare "$SRC" && chmod 700 "$SRC"; } 2>"$AD/git.err" || return 1
  fi
  git -C "$SRC" cat-file -e "$1^{commit}" 2>/dev/null && return 0
  git -C "$SRC" fetch -q "$REPO" "+refs/heads/$BRANCH:refs/remotes/origin/$BRANCH" 2>"$AD/git.err" || return 1
  # deploy the newest commit only, not one that was already replaced while this run looked
  [ "$(git -C "$SRC" rev-parse -q --verify "refs/remotes/origin/$BRANCH")" = "$1" ] || return 2
}

hand_wins() {  # hand_wins <sha>: was this commit already on main when the version that runs was deployed by hand?
  local rev ts seen ct
  [ -s "$HAND" ] || return 1
  read -r rev ts seen < "$HAND"
  rm -f "$HAND"  # decided now, either way: a later commit on main is newer than that deploy
  [ -n "$rev" ] && [ "$rev" = "$RUNNING" ] || return 1
  if is_sha "$seen"; then case "$1" in "$seen"*) return 0 ;; esac; fi  # seen on main before it (e.g. it was waiting)
  case "$ts" in "" | *[!0-9]*) return 1 ;; esac
  ct=$(git -C "$SRC" log -1 --format=%ct "$1" 2>/dev/null)
  case "$ct" in "" | *[!0-9]*) return 1 ;; esac
  [ "$ct" -lt "$ts" ]
}

test_venv() {  # the tests' venv: the commit's requirements (read from git, not the billy-owned copy) and pytest
  local want
  want=$({ cat "$AD/test-requirements.txt"; echo pytest; } | sha256sum | cut -c 1-16)
  if [ -x "$TESTVENV/bin/python" ] && [ "$(cat "$TESTVENV/.requirements" 2>/dev/null)" = "$want" ]; then return 0; fi
  echo "Setting up the venv for the tests ..."
  rm -rf "$TESTVENV"
  "$PY" -m venv "$TESTVENV" &&
    "$TESTVENV/bin/python" -m pip install -q -r "$AD/test-requirements.txt" pytest &&
    echo "$want" > "$TESTVENV/.requirements"
}

run_tests() {  # runs the tests of the commit unpacked in $BUILD (output: $AD/tests.out)
  if [ -n "${BILLY_TEST_CMD:-}" ]; then
    (cd "$BUILD" && bash -c "$BILLY_TEST_CMD")
    return
  fi
  # The full suite, as the unprivileged billy user (without the deploy lock, fd 9), with the requirements the
  # commit would run on.
  if ! test_venv; then
    echo "The requirements didn't install into the tests' venv."
    return 1
  fi
  (cd "$BUILD" && runuser -u billy -- env HOME="$BUILD" BILLY_DB="$BUILD/test.db" PYTHONDONTWRITEBYTECODE=1 \
    timeout -k 10 600 "$TESTVENV/bin/python" -m pytest -q -p no:cacheprovider 9>&-)
}

put_back() {  # a deploy died halfway (killed, power cut): its own copy of server-deploy.sh puts the old version back
  local script="$HOME_DIR/bin/server-deploy.sh"
  if [ ! -f "$script" ]; then
    echo "There is no $script to put it back with." > "$AD/recover.out"
    return 1
  fi
  BILLY_DEPLOY_LOCKED=1 bash "$script" --recover > "$AD/recover.out" 2>&1 < /dev/null &
  CHILD=$!
  waitfor "$CHILD"
  CHILD=""
}

# conclude <sha> <exit code> <from commit or ''> <from version> <output file> <cut 0|1>: records what the deploy did
# (0 deployed, 1 rolled back, 2 the rollback failed too, 4 not deployed, nothing touched); cut: it was stopped halfway
conclude() {
  local sha="$1" short="${1:0:7}" rc="$2" from="$3" fromv="$4" out="$5" why="didn't come up" subject result
  subject=$(git -C "$SRC" log -1 --format=%s "$sha" 2>/dev/null)
  read_running
  if [ "$6" = 1 ]; then why="was stopped halfway (auto-deploy was stopped, or the server restarted)"; fi
  case "$rc" in
    0) record deployed "$sha" "$from" "$fromv" "$subject" ""
       handled "$sha" up_to_date ""
       return ;;
    1) result=rolled_back ;;
    2) result=rollback_failed ;;
    *) result=no_import ;;
  esac
  record "$result" "$sha" "$from" "$fromv" "$subject" "$out"
  case "$result" in
    no_import) handled "$sha" failed "$short doesn't install or import: not deployed" ;;
    rolled_back) handled "$sha" failed "$short $why: rolled back to ${RUNNING:-the previous version}" ;;
    *)
      handled "$sha" failed "$short $why and the rollback failed too: Billy is down"
      alert "⚠️ Billy is DOWN: the automatic deploy of $short ($subject) $why, and going back to ${fromv:-the previous version} failed too. On the server: journalctl -u billy -n 50" ;;
  esac
}

# finish <same run 0|1> [exit code]: the deploy in $AD/attempt ended (or its run died): what it did, from
# deploy.progress (an exit code alone could come from anything, e.g. a script that doesn't run), with the old version
# put back first if it died halfway. Returns 1 when Billy was never touched and the commit is simply tried again.
finish() {
  local sha="" id="" from="" fromv="" stage="" rc put=0 cut=0 out="$AD/deploy.out"
  read -r sha id from fromv < "$AD/attempt"
  if ! is_sha "$sha"; then rm -f "$AD/attempt"; return 1; fi
  if [ "$from" = - ]; then from=""; fi
  if [ "$fromv" = - ]; then fromv=""; fi
  if [ -n "$id" ] && [ "$(progress_get id)" = "$id" ]; then stage=$(progress_get stage); fi
  case "$stage" in
    stopped | swapped | rolling_back)
      put_back
      put=1
      cat "$AD/deploy.out" "$AD/recover.out" > "$AD/interrupted.out" 2>/dev/null
      out="$AD/interrupted.out"
      stage=$(progress_get stage) ;;
  esac
  if [ "$stage" = finished ]; then
    rc=$(progress_get rc)
    # stopped before anything was touched (server-deploy.sh then says 4): nothing happened, so it is tried again
    if [ "$rc" = 4 ] && [ "$STOPPED" = 1 ] && [ "$put" = 0 ]; then rc=""; fi
  elif [ -n "$stage" ] && [ "$stage" != untouched ]; then
    state error "the deploy of ${sha:0:7} stopped halfway and couldn't be put back: see $HOME_DIR/deploy.log"
    return 0  # the attempt stays: tried again next run
  elif [ "$1" = 1 ] && [ "$STOPPED" != 1 ]; then
    # no word from it (e.g. a script that doesn't run, or deploy.progress couldn't be written): the facts
    if [ "${2:-}" = 0 ] && [ "$(version)" = "${sha:0:7}" ]; then rc=0; else rc=4; fi
  else
    rc=""  # the run died, or was stopped, before Billy was touched: nothing happened
  fi
  case "$rc" in
    "" | 3)
      rm -f "$AD/attempt"
      if [ "$rc" = 3 ]; then  # refused (a reminder came due meanwhile): not handled, so tried again
        state waiting "$(grep -m 1 'NOT deployed' "$AD/deploy.out" || echo 'the deploy script said not now')"
      else
        state waiting "the deploy of ${sha:0:7} was stopped before Billy was touched: it is tried again"
      fi
      return 1 ;;
  esac
  if [ "$put" = 1 ] || [ "$STOPPED" = 1 ]; then cut=1; fi
  conclude "$sha" "$rc" "$from" "$fromv" "$out" "$cut"
  rm -f "$AD/attempt"
}

deploy() {  # deploy <sha>: tests the commit, then deploys it
  local sha="$1" short="${1:0:7}" subject from rc tree id
  subject=$(git -C "$SRC" log -1 --format=%s "$sha" 2>/dev/null)
  from=$(running_commit) || from=""

  state deploying "testing $short: $subject"
  rm -rf "$BUILD"
  mkdir -m 700 "$BUILD" && chown billy:billy "$BUILD" &&
    git -C "$SRC" archive "$sha" | runuser -u billy -- tar -x -C "$BUILD" 9>&-
  rc=$?
  if [ "$rc" != 0 ]; then
    rm -rf "$BUILD"
    state error "could not unpack $short to test it"
    return
  fi
  git -C "$SRC" show "$sha:requirements.txt" > "$AD/test-requirements.txt" 2>/dev/null || : > "$AD/test-requirements.txt"
  run_tests > "$AD/tests.out" 2>&1 &
  waitfor $!
  rc=$?
  rm -rf "$BUILD"
  if [ "$rc" != 0 ]; then
    record tests_failed "$sha" "$from" "$RUNNING" "$subject" "$AD/tests.out"
    handled "$sha" failed "the tests failed for $short: not deployed"
    return
  fi

  state deploying "deploying $short: $subject"
  rm -rf "$HOME_DIR/app.new"
  if ! { mkdir -p "$HOME_DIR/app.new" && git -C "$SRC" archive "$sha" | tar -x -C "$HOME_DIR/app.new"; }; then
    rm -rf "$HOME_DIR/app.new"
    state error "could not unpack $short to deploy it"
    return
  fi
  if ! bash -n "$HOME_DIR/app.new/deploy/server-deploy.sh" 2> "$AD/deploy.out"; then
    record no_import "$sha" "$from" "$RUNNING" "$subject" "$AD/deploy.out"
    handled "$sha" failed "$short has a syntax error in deploy/server-deploy.sh: not deployed"
    return
  fi
  id="$(date +%s)-$short"
  tree=$(git -C "$SRC" rev-parse -q --verify "$sha^{tree}" 2>/dev/null)
  # From here on, a stop request lets the deploy finish or put the old version back, and then it is recorded. If
  # this run dies instead (a power cut), the next one sees the attempt and finishes it from deploy.progress.
  BUSY=1
  echo "$sha $id ${from:--} ${RUNNING:--}" > "$AD/attempt"
  if [ "$STOPPED" = 1 ]; then rm -f "$AD/attempt"; exit 143; fi
  BILLY_DEPLOY_LOCKED=1 BILLY_AUTODEPLOY=1 BILLY_DEPLOY_ID="$id" BILLY_TREE="$tree" \
    bash "$HOME_DIR/app.new/deploy/server-deploy.sh" "$short" "predeploy-$(date +%Y%m%d-%H%M%S)-$short" 0 \
    > "$AD/deploy.out" 2>&1 < /dev/null &
  CHILD=$!
  waitfor "$CHILD"
  rc=$?
  CHILD=""
  finish 1 "$rc"
}

setup() {  # --setup [--deployed-by-hand <rev> [time] | --failed-by-hand <rev>]: the deploy key, a word on GitHub
  local slug="${REPO#git@github.com:}" how="${1:-}" rev="${2:-}"
  slug="${slug%.git}"
  LOG=0
  if [ "$how" = --deployed-by-hand ] && [ -n "$rev" ]; then
    # remembered, so it holds even if GitHub can't be asked right now (the next run then sees main's commit time)
    printf '%s %s %s\n' "$rev" "${3:-$(date +%s)}" "$(seen_main)" > "$HAND.tmp" && mv -f "$HAND.tmp" "$HAND"
  fi
  if ls_remote; then
    if is_running "$REMOTE_SHA"; then
      handled "$REMOTE_SHA" up_to_date ""
    elif [ "$how" = --deployed-by-hand ]; then
      # right after a deploy by hand: that wins, so the current main isn't deployed over it (even if it was waiting
      # for a quiet moment), only the next commit on main is
      handled "$REMOTE_SHA" up_to_date "${RUNNING:-another version} was deployed by hand: $BRANCH ($MAIN) is deployed when it moves again"
      echo "$BRANCH on GitHub ($MAIN) is other code: auto-deploy leaves this version alone until $BRANCH gets a new commit."
    elif [ "$how" = --failed-by-hand ] && is_sha "$rev" && case "$REMOTE_SHA" in "$rev"*) true ;; *) false ;; esac; then
      # main itself didn't come up: trying it again automatically would only fail again
      handled "$REMOTE_SHA" failed "$MAIN didn't come up when it was deployed by hand: not tried automatically"
      echo "Auto-deploy won't try $MAIN either: it deploys the next commit on $BRANCH."
    else
      state waiting "checking $BRANCH ($MAIN) within a minute"
    fi
    if [ -e "$AD/pause" ]; then
      echo "Auto-deploy is paused. Resume it: rm $AD/pause"
    else
      echo "Auto-deploy is on: every minute the server checks $BRANCH on GitHub and deploys new commits by itself"
      echo "(the tests first, at a quiet moment). Pause it: touch $AD/pause   Resume: rm $AD/pause"
    fi
  elif [ "$STATE" = needs_key ]; then
    cat <<EOF
Auto-deploy needs one step from you: GitHub must accept the server's deploy key ($DETAIL).
  1. GitHub -> $slug -> Settings -> Deploy keys -> Add deploy key
  2. Title: billy VPS
  3. Key: paste this whole line:
$PUBKEY
  4. Leave "Allow write access" OFF, then click "Add key".
The server tries again every minute, so that's all.
EOF
  else
    echo "Auto-deploy can't reach GitHub just now ($DETAIL). It tries again every minute."
  fi
}

recover_interrupted() {  # a deploy that died halfway (killed, power cut): the previous version back, then recorded
  if [ -s "$AD/attempt" ]; then  # an automatic one: finish its bookkeeping too
    BUSY=1
    if finish 0; then exit 0; fi  # put back (or it couldn't be) and recorded: the next run goes on from there
    BUSY=0                        # it never touched Billy: this run goes on, and tries that commit again
  fi
  case "$(progress_get stage)" in
    stopped | swapped | rolling_back) ;;
    *) return 0 ;;
  esac
  BUSY=1  # a deploy by hand died halfway
  if put_back; then
    read_running
    echo "a deploy by hand of $(progress_get rev) died halfway: put back, Billy runs ${RUNNING:-the previous version}"
  else
    state error "a deploy by hand of $(progress_get rev) died halfway and couldn't be put back: see $HOME_DIR/deploy.log"
  fi
  exit 0
}

main() {
  read_running
  if [ "${1:-}" = --setup ]; then
    # no lock: server-deploy.sh runs this while it holds it (and a timer run waits for that)
    prepare || { echo "autodeploy: could not set up $AD" >&2; exit 1; }
    setup "${2:-}" "${3:-}" "${4:-}"
    exit 0
  fi

  exec 9>>"$HOME_DIR/deploy.lock"
  flock -n 9 || exit 0  # a deploy (by hand or automatic) is running: try again next minute
  trap on_signal TERM INT
  prepare || { echo "autodeploy: could not set up $AD" >&2; exit 1; }
  recover_interrupted  # even when paused: it only ever puts the version that ran before back
  if [ -e "$AD/pause" ]; then
    state paused "auto-deploy is paused (rm $AD/pause to resume)"
    exit 0
  fi

  ls_remote || exit 0
  local sha="$REMOTE_SHA" last="" done_state="" done_detail=""
  if [ -f "$AD/last" ]; then
    last=$(head -n 1 "$AD/last")
    IFS=$'\t' read -r done_state done_detail < <(sed -n 2p "$AD/last")
  fi

  if is_running "$sha"; then
    if [ "$sha" != "$last" ]; then handled "$sha" up_to_date ""; else state up_to_date ""; fi
    exit 0
  fi
  if [ "$sha" = "$last" ]; then  # dealt with before: nothing to do until the branch moves
    if [ "$done_state" = failed ]; then
      state failed "$done_detail"
    elif same_code "$sha"; then
      state up_to_date "$BRANCH ($MAIN) has the same code as the running version"
    else
      state up_to_date "${RUNNING:-another version} was deployed by hand: $BRANCH ($MAIN) is deployed when it moves again"
    fi
    exit 0
  fi

  fetch "$sha"
  case $? in
    0) ;;
    2) state waiting "$BRANCH moved while it was being fetched: the newest commit is tried next minute"; exit 0 ;;
    *) state unreachable "fetching $MAIN failed: $(git_error)"; exit 0 ;;
  esac
  if same_code "$sha"; then  # e.g. the merge commit of a branch that was deployed by hand: no needless restart
    handled "$sha" up_to_date "$BRANCH ($MAIN) has the same code as the running version"
    exit 0
  fi
  if hand_wins "$sha"; then  # main was already there when GitHub couldn't be asked after a deploy by hand
    handled "$sha" up_to_date "${RUNNING:-another version} was deployed by hand: $BRANCH ($MAIN) is deployed when it moves again"
    exit 0
  fi
  if ! git -C "$SRC" cat-file -e "$sha:deploy/server-deploy.sh" 2>/dev/null; then
    handled "$sha" failed "$MAIN is older than auto-deploy (no deploy/server-deploy.sh): deploy it by hand"
    exit 0
  fi
  local why
  why=$(quiet_problem)
  if [ -n "$why" ]; then
    state waiting "$why"
    exit 0
  fi
  deploy "$sha"
  exit 0
}

main "$@"
