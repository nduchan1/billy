import pytest

from billy.smalltalk import chat


@pytest.mark.parametrize(
    "msg",
    [
        "hi", "hello", "hey", "yo", "good morning", "gm", "good night", "gn", "good evening",
        "how are you?", "thanks", "thank you", "good bot", "bad bot", "sorry", "who are you",
        "are you there", "bye", "good luck", "gg", "let's go", "i love you", "tell me a joke",
        "flip a coin", "roll a dice", "i'm bored", "coffee?", "should I attack him?",
    ],
)
def test_recognised(msg):
    reply = chat(msg, "Oet")
    assert reply, msg
    assert "{name}" not in reply


def test_not_small_talk():
    assert chat("blah blah", "Oet") is None
    assert chat("help me plan an op", "Oet") is None


def test_name_inserted():
    for _ in range(30):
        r = chat("hi", "Oet")
        assert "{" not in r


@pytest.mark.parametrize("msg, topic", [("good morning", "morning"), ("good night", "night"), ("tell me a joke", "joke")])
def test_right_topic(msg, topic):
    from billy.smalltalk import TOPICS
    replies = {r.format(name="X") for key, _, rs in TOPICS if key == topic for r in rs}
    for _ in range(10):
        assert chat(msg, "X") in replies


def test_no_immediate_repeat():
    last = None
    for _ in range(40):
        r = chat("hello", "X")
        assert r != last
        last = r
