import pytest

from billy.understand import NotUnderstood, understand


@pytest.mark.parametrize(
    "msg",
    [
        "I need to send defense to land exactly 19:04:59 and the travel time is 3:06:08",
        "19:04:59 3:06:08",
        "land 19:04:59 travel 3:06:08",
        "travel 3:06:08 land 19:04:59",
        "def must land at 19:04:59, tt 3:06:08",
        "my def takes 3:06:08 and needs to arrive 19:04:59",
        "attack hits 19:04:59, my travel time 3:06:08",
        "travel time 3:06:08, landing 19:04:59",
    ],
)
def test_send_phrasings(msg):
    r = understand(msg)
    assert r.kind == "send"
    assert r.target == "19:04:59"
    assert r.durations == [("", "3:06:08")]


def test_keyword_after_time():
    r = understand("19:04:59 is when it lands, travel 3:06:08")
    assert r.target == "19:04:59" and r.durations == [("", "3:06:08")]


def test_long_travel_is_never_a_clock():
    r = understand("land 12:00:00, takes 25:00:01")
    assert r.target == "12:00:00" and r.durations == [("", "25:00:01")]


def test_unlabeled_order_reversed():
    r = understand("3:06:08 19:04:59")
    assert r.target == "19:04:59" and r.durations == [("", "3:06:08")]


def test_long_labeled_travel_ok():
    r = understand("land 19:04:59, travel 12:30:00")
    assert r.target == "19:04:59" and r.durations == [("", "12:30:00")]


def test_long_unlabeled_travel_asks():
    with pytest.raises(NotUnderstood, match="12:30:00"):
        understand("19:04:59 12:30:00")


def test_unlabeled_duration_over_24h_first():
    r = understand("27:00:00 19:04:59")
    assert r.target == "19:04:59" and r.durations == [("", "27:00:00")]


def test_multiple_villages():
    r = understand("land 23:50:01 Suedi 0:31:37, NotPooh W01 0:23:05, A12 oasis 0:20:00")
    assert r.kind == "send"
    assert r.target == "23:50:01"
    assert r.durations == [("Suedi", "0:31:37"), ("NotPooh W01", "0:23:05"), ("A12 oasis", "0:20:00")]


@pytest.mark.parametrize(
    "msg",
    [
        "palace build time 0:13:50, must finish 20:20:00",
        "build palace to be done 20:20:00, it takes 0:13:50",
        "I want my residence to complete at 20:20:00 build time 0:13:50",
    ],
)
def test_build(msg):
    r = understand(msg)
    assert r.kind == "build"
    assert r.target == "20:20:00"
    assert r.durations == [("", "0:13:50")]


@pytest.mark.parametrize(
    "msg",
    [
        "follow home: he hits 16:41:06, return 9:05, my travel 7:29",
        "he hit me 16:41:06 and his troops go home in 9:05, my troops need 7:29",
        "follow 16:41:06 9:05 7:29",
    ],
)
def test_follow(msg):
    r = understand(msg)
    assert r.kind == "follow"
    assert r.target == "16:41:06"
    assert r.his_return == "9:05"
    assert r.durations == [("", "7:29")]


@pytest.mark.parametrize(
    "msg",
    [
        "hello there",
        "land 19:04:59",
        "land 19:04:59 and 19:05:00 travel 1:00:00",
        "travel 3:06:08",
    ],
)
def test_not_understood(msg):
    with pytest.raises(NotUnderstood):
        understand(msg)


# --- forward: the SEND time is given, Billy works out the landing -------------------------------

@pytest.mark.parametrize(
    "msg",
    [
        "I send at 15:58:51, travel 3:06:08, when does it land?",  # the original misread
        "sent 15:58:51 travel 3:06:08",
        "I sent my def at 15:58:51, travel 3:06:08",
        "sent def to A12 at 15:58:51, travel 3:06:08",
        "send them all at 15:58:51 tt 3:06:08",
        "my send time is 15:58:51, travel 3:06:08",
        "15:58:51 is when I sent it, travel 3:06:08",
        "15:58:51 3:06:08 when does it land?",
        "when will it arrive if I send at 15:58:51 travel 3:06:08",
        "travel 3:06:08, sent at 15:58:51",
    ],
)
def test_forward_phrasings(msg):
    r = understand(msg)
    assert r.kind == "send"
    assert r.forward and r.sent == "15:58:51" and r.target == ""
    assert r.durations == [("", "3:06:08")]


def test_forward_build():
    r = understand("start building at 20:06:10, build time 0:13:50")
    assert r.kind == "build" and r.sent == "20:06:10" and r.durations == [("", "0:13:50")]


def test_forward_list():
    r = understand("sent 23:30:00 Suedi 0:31:37, NotPooh 0:23:05")
    assert r.sent == "23:30:00"
    assert r.durations == [("Suedi", "0:31:37"), ("NotPooh", "0:23:05")]


# --- backward phrasings that contain send words must stay backward -------------------------------

@pytest.mark.parametrize(
    "msg",
    [
        "send def to land at 19:04:59 tt 3:06:08",
        "send times for 19:04:59 travel 3:06:08",
        "19:04:59 3:06:08 when should I send?",
        "when do I send? land 19:04:59 travel 3:06:08",
        "what time should I send to land 19:04:59, travel 3:06:08",
        "sending troops 3:06:08 to land 19:04:59",
        "3:06:08 at A12, land 19:04:59",
        "I need to send defense to land exactly 19:04:59 and the travel time is 3:06:08",
    ],
)
def test_send_words_in_backward_requests(msg):
    r = understand(msg)
    assert not r.forward
    assert r.target == "19:04:59" and r.durations == [("", "3:06:08")]


# --- unclear direction: Billy asks ----------------------------------------------------------------

@pytest.mark.parametrize(
    "msg, match",
    [
        ("send 19:04:59 3:06:08", "when you send, or when it must land"),
        ("send def to A12 at 15:58:51, travel 3:06:08", "when you send, or when it must land"),
        ("start 20:06:10 palace build time 0:13:50", "start building, or when it must finish"),
        ("sent 15:58:51, lands 19:04:59", "send time .* and a landing time"),
        ("sent 15:58:51, sent 16:00:00, travel 3:06:08", "more than one send time"),
        ("sent 15:58:51 and 16:00:00, travel 3:06:08", "a send time or a travel time"),
        ("land 19:04:59 travel 3:06:08, when does it land?", "asked when it lands"),
        ("follow home: he sent at 16:41:06, return 9:05, my travel 7:29", "work out your send time myself"),
    ],
)
def test_unclear_direction_asks(msg, match):
    with pytest.raises(NotUnderstood, match=match):
        understand(msg)
