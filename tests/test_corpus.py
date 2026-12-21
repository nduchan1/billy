"""The hunt corpus (~2,000 real phrasings with independently computed answers) must never get worse.

A case may improve (ask -> correct answer); a correct answer may never become an ask, a wrong time or a
wrong label. See tests/corpus_eval.py (and `python3 tests/corpus_eval.py --update` after an improvement).
"""

import corpus_eval as ce


def test_corpus_never_gets_worse():
    worse = []
    for case, status in ce.score(ce.load()):
        if ce.RANK[status] < ce.RANK[case["baseline"]]:
            worse.append(f"{case['baseline']} -> {status}: {case['msg']!r}")
    assert not worse, f"{len(worse)} corpus cases got worse:\n" + "\n".join(worse[:30])


def test_corpus_has_no_crashes_and_few_wrong_answers():
    statuses = [s for _, s in ce.score(ce.load())]
    assert statuses.count("WRONG") <= 4  # 3 known bad expectations + the 999-hour travel across a clock change
