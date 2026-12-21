"""Auto-deploy's state file: the line in `billy status` and the update messages (no Discord needed)."""

import json

import pytest

from billy.autodeploy import announcement, last_deploy, read_state, status_line

NOW = 1_800_000_000.0


def write(tmp_path, data):
    path = tmp_path / "state.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return str(path)


def state(**kw):
    base = {"checked_ts": NOW - 60, "state": "up_to_date", "running": "abc1234", "main": "abc1234", "detail": "",
            "pubkey": None, "last_deploy": None}
    base.update(kw)
    return base


def deploy(**kw):
    base = {"id": "1799999000-def5678", "ts": NOW - 100, "rev": "def5678", "from": "abc1234", "result": "deployed",
            "subject": "Catch up after restarts", "commits": [{"sha": "def5678", "subject": "Catch up after restarts"}],
            "detail": ""}
    base.update(kw)
    return base


@pytest.mark.parametrize("kw, want", [
    ({}, "🚀 Auto-deploy: on, up to date with main (`abc1234`)"),
    ({"state": "waiting", "main": "def5678", "detail": "a reminder is due at 14:02:00 (server time)"},
     "🚀 Auto-deploy: waiting for a quiet moment to install `def5678` (a reminder is due at 14:02:00 (server time))"),
    ({"state": "deploying", "main": "def5678"}, "🚀 Auto-deploy: installing `def5678` right now"),
    ({"state": "failed", "main": "def5678", "detail": "tests failed", "last_deploy": deploy(result="tests_failed")},
     "🚀 Auto-deploy: ⚠️ `def5678` failed (tests failed); still on `abc1234`. The next merge will be tried."),
    ({"state": "unreachable", "detail": "github.com timed out"}, "🚀 Auto-deploy: ⚠️ can't reach GitHub (github.com timed out)"),
    ({"state": "paused", "detail": "touch /opt/billy/autodeploy/paused"},
     "🚀 Auto-deploy: paused (touch /opt/billy/autodeploy/paused)"),
    ({"state": "error", "detail": "git fetch failed"}, "🚀 Auto-deploy: ⚠️ something went wrong (git fetch failed)"),
    ({"state": "dreaming"}, "🚀 Auto-deploy: ⚠️ unknown state `dreaming`"),
])
def test_status_line_for_each_state(tmp_path, kw, want):
    assert status_line(write(tmp_path, state(**kw)), NOW) == want


def test_status_shows_the_deploy_key_to_add(tmp_path):
    key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIJ billy-autodeploy@vmi3806833"
    text = status_line(write(tmp_path, state(state="needs_key", pubkey=key)), NOW)
    assert text.startswith("🚀 Auto-deploy: ⚠️ needs its GitHub key. Add this as a read-only deploy key (GitHub → repo "
                           "Settings → Deploy keys → Add deploy key, leave 'Allow write access' off):")
    assert text.endswith(f"```\n{key}\n```")


def test_status_warns_when_auto_deploy_stopped_checking(tmp_path):
    text = status_line(write(tmp_path, state(checked_ts=NOW - 25 * 60)), NOW)
    assert text.splitlines() == ["🚀 Auto-deploy: on, up to date with main (`abc1234`)",
                                 "⚠️ Auto-deploy hasn't checked for 25 min (its timer may be stopped)."]
    assert "hasn't checked" not in status_line(write(tmp_path, state(checked_ts=NOW - 9 * 60)), NOW)


def test_status_without_the_file_or_with_a_broken_one(tmp_path):
    assert status_line(str(tmp_path / "nope.json"), NOW) == "🚀 Auto-deploy: not set up"
    assert status_line(write(tmp_path, "{not json"), NOW) == "🚀 Auto-deploy: ⚠️ I can't read its state file."
    assert status_line(write(tmp_path, "[1, 2]"), NOW) == "🚀 Auto-deploy: ⚠️ I can't read its state file."
    (tmp_path / "bytes.json").write_bytes(b'{"state": "\xff"}')  # not UTF-8
    assert status_line(str(tmp_path / "bytes.json"), NOW) == "🚀 Auto-deploy: ⚠️ I can't read its state file."
    odd = status_line(write(tmp_path, state(state=["x"], checked_ts="soon", main=None, running=7)), NOW)
    assert odd.startswith("🚀 Auto-deploy: ⚠️")


def test_read_state_and_last_deploy(tmp_path):
    assert read_state(str(tmp_path / "nope.json")) is None
    s = read_state(write(tmp_path, state(last_deploy=deploy())))
    assert last_deploy(s)["rev"] == "def5678"
    assert last_deploy(state()) is None and last_deploy(state(last_deploy={"ts": 1})) is None


def test_announcement_for_a_deploy():
    assert announcement(deploy()) == "🚀 I've been updated to `def5678`: Catch up after restarts"
    commits = [{"sha": f"{i:07x}", "subject": f"change {i}"} for i in range(12, 0, -1)]
    text = announcement(deploy(commits=commits))
    lines = text.splitlines()
    assert lines[0] == "🚀 I've been updated to `def5678`: Catch up after restarts"
    assert lines[1] == "• `000000c` change 12" and len(lines) == 11  # at most 10 commits


@pytest.mark.parametrize("result, want", [
    ("tests_failed", "⚠️ Update to `def5678` skipped: its tests failed. I'm still on `abc1234`."),
    ("no_import", "⚠️ Update to `def5678` skipped: the new code doesn't load. I'm still on `abc1234`."),
    ("rolled_back", "⚠️ Update to `def5678` didn't start, so I went back to `abc1234`."),
])
def test_announcement_for_a_failed_deploy(result, want):
    assert announcement(deploy(result=result)) == want
    text = announcement(deploy(result=result, detail="FAILED tests/test_x.py::test_y\n```\nboom"))
    assert text.startswith(want + "\n```\n") and text.endswith("\n```") and text.count("```") == 2
    assert len(announcement(deploy(result=result, detail="x" * 5000))) < 1100


@pytest.mark.parametrize("commits", [5, "abc1234 x", {"sha": "abc1234"}, [5, None, "x"]])
def test_a_garbled_commit_list_is_left_out(commits):
    assert announcement(deploy(commits=commits)) == "🚀 I've been updated to `def5678`: Catch up after restarts"


def test_nothing_to_announce_when_billy_was_down_or_the_result_is_unknown():
    assert announcement(deploy(result="rollback_failed")) is None
    assert announcement(deploy(result="exploded")) is None
    assert "the version before" in announcement(deploy(result="rolled_back", **{"from": None}))
