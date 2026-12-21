"""The answer wording: a landing time must never look like a send time."""

from billy.reply import answer
from billy.understand import understand


def test_backward_headline():
    out = answer(understand("land 19:04:59 travel 3:06:08"))
    assert out.startswith("Troops needs to be sent at exactly:")
    assert "**15:58:51**" in out and "Lands: 19:04:59" in out


def test_forward_headline_is_different():
    out = answer(understand("sent at 15:58:51, travel 3:06:08"))
    assert out.startswith("🛬 Troops land at exactly:")
    assert "sent at exactly" not in out
    assert "**19:04:59**" in out and "Sent: 15:58:51" in out


def test_forward_build_headline():
    out = answer(understand("start building at 20:06:10, build time 0:13:50"))
    assert out.startswith("🛬 Building finishes at exactly:")
    assert "**20:20:00**" in out and "Started: 20:06:10" in out


def test_landing_list_sorted_with_next_day_note():
    out = answer(understand("sent 23:30:00 Suedi 0:31:37, NotPooh 0:23:05"))
    lines = out.splitlines()
    assert "Landing list" in lines[0]
    assert lines[1] == "• lands **23:53:05** NotPooh (travel 0:23:05)"
    assert lines[2] == "• lands **00:01:37 (the next day)** Suedi (travel 0:31:37)"


def test_send_list_unchanged():
    out = answer(understand("land 23:50:01 Suedi 0:31:37, NotPooh 0:23:05, A12 0:20:00"))
    assert out.splitlines() == [
        "**Send list**, everything lands at **23:50:01**:",
        "• **23:18:24** Suedi (travel 0:31:37)",
        "• **23:26:56** NotPooh (travel 0:23:05)",
        "• **23:30:01** A12 (travel 0:20:00)",
    ]
