"""`billy search` without Discord: reading the command, Discord's query, every reply's wording, and the router step
(limits, deadline, failures). The Discord side (the permissions catch, paging, retries) is in tests/test_bot.py."""

import asyncio
import logging
import re
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from billy import search as srch
from billy.router import HELP_TEXT, Ctx, command_kind, is_chat, is_search, needs_ai, prepare, route, search_reply
from billy.store import Store

L = ZoneInfo("Europe/London")
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=L).timestamp()


def ts(*args) -> float:
    return datetime(*args, tzinfo=L).timestamp()


def ctx(store=None, author=1, guild=9, **kw):
    return Ctx(now=kw.pop("now", NOW), author_id=author, author_name="Ann", guild_id=guild, channel_id=5,
               message_id=100, store=store if store is not None else Store(":memory:"), **kw)


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def parse(text, now=NOW, author=1):
    return srch.parse(text, now, author)


# ---------------------------------------------------------------- the command
@pytest.mark.parametrize("text", ["search", "Search", "SEARCH ww", "search: ww", "search, ww", "search?", "search."])
def test_search_is_the_first_word_in_any_case(text):
    assert srch.is_command(text) and command_kind(text) == "search" and is_search(text) and not is_chat(text)


@pytest.mark.parametrize("text", ["searching for ww", "search-engine", "research ww", "searches", "what is search"])
def test_other_words_are_not_the_command(text):
    assert not srch.is_command(text) and command_kind(text) != "search"


def test_a_models_name_in_front_means_nothing_here():
    for text in ("opus search ww push", "think hard search ww push", "Haiku: search ww push"):
        assert command_kind(text) == "search" and is_search(text)
        p = prepare(text, ctx())
        assert p.mode == "search" and p.search.text == "ww push"
        assert not needs_ai(p)  # search isn't AI: the switch, budget and models never matter


def test_search_comes_before_reminders_and_time_words():
    p = prepare("search remind me in 5 min", ctx())
    assert p.mode == "search" and p.search.text == "remind me in 5 min"
    p = prepare("search 19:04:59 https://example.com/a:b", ctx())
    assert p.search.text == "19:04:59 https://example.com/a:b"  # colon words that aren't filters are just text


def test_words_and_quotes_go_as_typed_and_a_leading_for_is_dropped():
    assert parse('search for "WW push"   on\n the 20th').text == '"WW push" on the 20th'
    assert parse("search for").text == "for" or parse("search for") is None  # "for" alone: nothing to drop it from
    assert parse("search Forest raid").text == "Forest raid"


def test_no_words_and_no_filters_is_the_usage_text():
    assert parse("search") is None and parse("search   ") is None
    r = route("search", ctx())
    assert r.text == srch.USAGE and r.kind == "answer" and r.route == "search"
    for example in re.findall(r"`(billy [^`]+)`", srch.USAGE):
        p = prepare(example[len("billy "):], ctx())
        assert p.mode == "search", example  # every example in the usage text is a valid search


def test_help_shows_a_search_and_is_still_one_message():
    assert "`billy search WW push from:@Erik in:#ops during:2026-03`" in HELP_TEXT and len(HELP_TEXT) <= 1990


def test_stats_is_exactly_that():
    assert parse("search stats").stats and parse("search Stats!").stats
    assert not parse("search stats please").stats  # words to search for


def test_filters_from():
    q = parse("search ww from:<@2> from:<@!3> from:me from:billy FROM:@Erik from:kvis")
    assert [(w.kind, w.value) for w in q.authors] == [("id", 2), ("id", 3), ("id", 1), ("billy", 0), ("name", "Erik"),
                                                      ("name", "kvis")]
    assert q.text == "ww"
    q = parse("search ww from: <@2>")  # what Discord's list may insert after a space
    assert q.authors[0].value == 2 and q.text == "ww"


def test_filters_in():
    q = parse("search ww in:<#10> in:#Ops IN:war-room")
    assert [(w.kind, w.value) for w in q.authors + q.channels] == [("id", 10), ("name", "ops"), ("name", "war-room")]


def test_punctuation_after_a_filter_is_the_sentences():
    q = parse("search from:<@1>, in:<#2>. ww from: <@!3>, from:me, from:billy. in:#ops, during:2026-03. sort:old!")
    assert [(w.kind, w.value) for w in q.authors] == [("id", 1), ("id", 3), ("id", 1), ("billy", 0)]
    assert [(w.kind, w.value) for w in q.channels] == [("id", 2), ("name", "ops")]
    assert q.when == ["during March 2026"] and q.sort == "old" and q.text == "ww"
    assert parse("search ww from:j.r.").authors[0].value == "j.r."  # a name keeps its dots
    for text in ("search ww from:@ x", "search ww from:,", "search ww in:#"):  # nothing after the colon
        with pytest.raises(srch.Unclear, match="right after the colon"):
            parse(text)


def test_a_typed_list_after_from_or_in_with_spaces_after_its_commas_is_several():
    """Names typed without picking them from Discord's list ("from:@Erik, @Anna") are several, like mentions; a
    word after the comma stays a word."""
    q = parse("search WW push from:@Erik, @Anna, @Bo. in:#ops, #war")
    assert [(w.kind, w.value) for w in q.authors] == [("name", "Erik"), ("name", "Anna"), ("name", "Bo.")]
    assert [(w.kind, w.value) for w in q.channels] == [("name", "ops"), ("name", "war")] and q.text == "WW push"
    q = parse("search x in:<#1>, <#2>, #war from:<@1>, @Anna")
    assert [(w.kind, w.value) for w in q.channels] == [("id", 1), ("id", 2), ("name", "war")]
    assert [(w.kind, w.value) for w in q.authors] == [("id", 1), ("name", "Anna")] and q.text == "x"
    assert parse("search WW push from:@Erik, push").text == "WW push push"


@pytest.mark.parametrize("text, authors, channels", [
    ("search WW push from:me, @Kvis", [("id", 1), ("name", "Kvis")], []),  # the usage's from:me, in a list
    ("search WW push from:billy, @Kvis", [("billy", 0), ("name", "Kvis")], []),
    ("search WW push from:@Kvis, me.", [("name", "Kvis"), ("id", 1)], []),
    ("search WW push from:me,@Kvis", [("id", 1), ("name", "Kvis")], []),  # before: "I don't know who `me,@Kvis` is"
    ("search WW push from:Me , BILLY", [("id", 1), ("billy", 0)], []),
    ("search WW push from:<@2> , <@1>", [("id", 2), ("id", 1)], []),  # Discord's list puts a space after a mention
    ("search WW push from: <@2> , <@1>", [("id", 2), ("id", 1)], []),
    ("search WW push in:<#10> , <#11>", [], [("id", 10), ("id", 11)]),
    ("search WW push from:@me", [("id", 1)], []),  # written like `from:@Erik`: the asker, not a member called "me"
    ("search WW push from:@me, @Kvis", [("id", 1), ("name", "Kvis")], []),
])
def test_a_list_after_from_or_in_can_name_me_or_billy_and_have_spaces_around_its_commas(text, authors, channels):
    """Before: the second name was searched for as a word ('WW push @Kvis' from the asker only), or `from:@me` asked
    who `me` is."""
    q = parse(text)
    assert [(w.kind, w.value) for w in q.authors] == authors and [(w.kind, w.value) for w in q.channels] == channels
    assert q.text == "WW push"


def test_a_word_after_a_comma_in_a_from_list_stays_a_word():
    assert parse("search WW push from:@Erik, meet").text == "WW push meet"
    q = parse("search WW push from:meeting, @Kvis")  # not a list: a name, then words
    assert [(w.kind, w.value) for w in q.authors] == [("name", "meeting")] and q.text == "WW push @Kvis"


@pytest.mark.parametrize("text, want", [
    ("search WW push from:@Erik, #ops", srch.WRONG_FROM),  # in: forgotten
    ("search WW push from:<@2>, <#11>", srch.WRONG_FROM),
    ("search WW push from:<@2>,<#11>", srch.WRONG_FROM),
    ("search WW push from:<#11>", srch.WRONG_FROM),
    ("search WW push from:#war", srch.WRONG_FROM),
    ("search plan in:#ops, @Erik", srch.WRONG_IN),  # from: forgotten
    ("search plan in:<#10>, <@2>", srch.WRONG_IN),
    ("search plan in:<@2>", srch.WRONG_IN),
    ("search plan in:@Erik", srch.WRONG_IN),
    ("search plan in:<#10>, <@&5>", srch.WRONG_IN),
    ("search plan from:<@2>, <@&5>", "not a role"),
])
def test_a_channel_after_from_or_a_member_after_in_is_an_ask_that_says_so(text, want):
    with pytest.raises(srch.Unclear, match=re.escape(want)):
        parse(text)


@pytest.mark.parametrize("name, want", [
    ("Kvis.", "Kvis"), ("Kvis:", "Kvis"), ("Kvis)", "Kvis"), ("@Kvis.", "@Kvis"), ("#ops.", "#ops"),
    ("Jr..", "Jr."),  # only the sentence's one mark
    ("Erik(DE)", "Erik(DE)"), ("Erik(DE).", "Erik(DE)"), ("Erik(DE))", "Erik(DE)"),  # a bracket of the name stays
    ("(Erik)", "(Erik)"), ("@.", "@."), (".", "."), ("#)", "#)"), ("Kvis", "Kvis"),
])
def test_a_name_loses_only_the_sentences_one_mark(name, want):
    assert srch.without_mark(name) == want


def test_dates_are_server_time_and_literal_english():
    q = parse("search ww during:2026-03")
    assert (q.after, q.before) == (ts(2026, 3, 1), ts(2026, 4, 1)) and q.when == ["during March 2026"]
    q = parse("search ww before:2026-03")
    assert (q.after, q.before) == (None, ts(2026, 3, 1))
    q = parse("search ww after:2026-03")  # after March: from 1 April
    assert (q.after, q.before) == (ts(2026, 4, 1), None)
    q = parse("search ww during:2026-07-14")  # a summer day: British Summer Time
    assert (q.after, q.before) == (ts(2026, 7, 14), ts(2026, 7, 15)) and q.after == datetime(2026, 7, 13, 23).replace(
        tzinfo=ZoneInfo("UTC")).timestamp()
    q = parse("search ww after:2025 before:2026-06 DURING:2026")
    assert (q.after, q.before) == (ts(2026, 1, 1), ts(2026, 6, 1))
    assert q.when == ["after 2025", "before June 2026", "during 2026"]


@pytest.mark.parametrize("text, want", [
    ("search ww before:2026-13", "I can't read the date `2026-13`"),
    ("search ww during:2026-02-30", "I can't read the date `2026-02-30`"),
    ("search ww after:26-03", "I can't read the date `26-03`"),
    ("search ww before:2026/03", "I can't read the date `2026/03`"),
    ("search ww after:2026-03 before:2026-03", "Nothing can match: that's from 1 Apr 2026 on and before 1 Mar 2026"),
    ("search ww during:2026-03 before:2026-03-01", "Nothing can match"),
    ("search ww before:2015", "Nothing can match: that's before 1 Jan 2015"),
    ("search ww after:2026-12", "Nothing can match yet: that starts on 1 Jan 2027"),
    ("search ww during:2027", "Nothing can match yet"),
    ("search ww before:2025 before:2026", "`before:` is in there twice"),
    ("search ww sort:old sort:new", "`sort:` is in there twice"),
    ("search ww sort:up", "`sort:` takes `new`"),
    ("search ww from:", "Write `from:` with what it's for right after the colon, like `from:@Erik`"),
    ("search ww from:<@&21>", "`from:` takes a member, like `from:@Erik`, not a role."),
    ("search ww in: ops", "Write `in:` with what it's for right after the colon"),
    ("search sort:best", "`sort:best` ranks messages by the words you search for"),
    ("search " + "w" * 1025, "That's too long for Discord's search (1025 characters"),
])
def test_what_cant_be_read_is_asked_with_an_example(text, want):
    with pytest.raises(srch.Unclear, match=re.escape(want)):
        parse(text)
    r = route(text, ctx())
    assert r.kind == "asks" and want in r.text and r.route == "search"


def test_this_month_is_fine_and_the_ask_suggests_it():
    assert parse("search ww during:2026-12").after == ts(2026, 12, 1)
    with pytest.raises(srch.Unclear, match="write `during:2026-12`"):
        parse("search ww after:2026-12-02")


def test_sorts():
    assert parse("search ww").sort == "new"
    assert [parse(f"search ww sort:{s}").sort for s in ("new", "OLD", "oldest", "best", "relevant", "relevance")] == [
        "new", "old", "old", "best", "best", "best"]


def test_filters_without_words_are_fine():
    q = parse("search from:<@2> during:2026-03")
    assert q.text == "" and q.authors and q.when


# ---------------------------------------------------------------- Discord's query
def test_snowflakes():
    assert srch.snowflake_time(175928847299117063) == 1462015105.796  # Discord's documented example
    assert srch.snowflake(1462015105.796) == 175928847299117063 >> 22 << 22
    assert srch.snowflake_time(srch.snowflake(NOW)) == NOW


def test_params():
    q = parse("search WW push during:2026-03 sort:old")
    p = q.params([2, 3], [10, 11])
    start, end = srch.snowflake(ts(2026, 3, 1)), srch.snowflake(ts(2026, 4, 1))
    assert p == [("content", "WW push"), ("author_id", "2"), ("author_id", "3"), ("channel_id", "10"),
                 ("channel_id", "11"), ("min_id", str(start - 1)), ("max_id", str(end)), ("sort_by", "timestamp"),
                 ("sort_order", "asc")]
    assert parse("search ww").params([], []) == [("content", "ww"), ("sort_by", "timestamp"), ("sort_order", "desc")]
    assert parse("search ww sort:best").params([], []) == [("content", "ww"), ("sort_by", "relevance")]
    assert ("min_id", "-1") not in parse("search ww after:2014").params([], [])  # before Discord: no lower bound
    assert all(k != "min_id" for k, _ in parse("search ww after:2014").params([], []))
    assert len(srch.Query(text="x").params([], list(range(600)))) == 1 + srch.MAX_CHANNEL_IDS + 2


def test_describe_for_the_probe():
    q = parse("search WW push from:me in:#ops during:2026-03 sort:old")
    d = srch.describe(q)
    assert d.startswith("words 'WW push' • from <@1> • in name 'ops' • during March 2026 • oldest first • Discord: ")
    assert srch.describe(parse("search stats")) == "search stats"


def test_noise_is_recognized():
    assert srch.is_search_message("billy search ww") and srch.is_search_message("Billy, opus search ww")
    assert srch.is_search_message("billy think hard: search ww") and not srch.is_search_message("billy searching")
    assert not srch.is_search_message("billy land 19:04:59 3:06:08")
    assert srch.is_search_reply("🔎 **ww**\n...") and srch.is_search_reply("✏️ **Updated for your edit.**\n🔎 x")
    assert not srch.is_search_reply("Troops needs to be sent at exactly:")


def test_picking_a_hit_from_discords_answer():
    a, b = {"id": "1", "channel_id": "5"}, {"id": "2", "channel_id": "5", "hit": True}
    assert srch.pick([a]) is a and srch.pick([a, b]) is b and srch.pick(a) is a
    assert srch.pick([]) is None and srch.pick("x") is None and srch.pick([{"id": "x", "channel_id": "5"}]) is None


def test_not_indexed_answers():
    assert srch.not_indexed({"message": "Index not yet available", "code": 110000, "retry_after": 2})
    assert srch.not_indexed({"retry_after": 0, "documents_indexed": 5})
    assert not srch.not_indexed({"total_results": 0, "messages": []})
    assert [srch.index_wait({"retry_after": w}) for w in (0, 2, 99, "x", None)] == [1.0, 2.0, 5.0, 1.0, 1.0]


# ---------------------------------------------------------------- how it shows
def test_escape_markdown_and_markup():
    assert srch.escape("**a** __b__ ~~c~~ ||d|| `e` <t:1:R> [x](y) \\ q") == (
        r"\*\*a\*\* \_\_b\_\_ \~\~c\~\~ \|\|d\|\| \`e\` \<t:1:R\> \[x\](y) \\ q")
    assert srch.escape("> quote") == r"\> quote" and srch.escape("# head") == r"\# head"
    assert srch.escape("-# small") == r"\-# small" and srch.escape("- item") == r"\- item"
    assert srch.escape("1. item") == r"1\. item" and srch.escape("  + item") == r"  \+ item"
    assert srch.escape("see https://x.com/a_b_c *now*") == r"see https://x.com/a_b_c \*now\*"  # links stay links
    assert srch.escape("https://x.com/a||spoiler||") == r"https://x.com/a\|\|spoiler\|\|"
    assert srch.escape("https://x.com/[↗](https://evil.example)") == r"https://x.com/\[↗\](https://evil.example)"
    assert srch.escape("a‮b​c⁦d") == "abcd"  # nothing that turns the line around or hides text


def test_plain_text_with_mentions_as_names():
    names = {"@2": "@Kvis", "#10": "#ops", "&21": "@officer"}
    assert srch.plain("hi <@2> and <@!3> in <#10> <#11> for <@&21> <@&22> <:pepe:123> <a:dance:456>\n\n ok", names) == (
        "hi @Kvis and @unknown-user in #ops #unknown-channel for @officer @unknown-role :pepe: :dance: ok")


def hit(text="", **kw):
    return srch.Hit(kw.pop("mid", 111), kw.pop("cid", 10), kw.pop("at", ts(2026, 3, 14, 14, 2)), kw.pop("who", "Erik"),
                    text=text, **kw)


def test_snippets():
    assert srch.snippet(hit("we go for the WW push"), ["WW", "push"], {}) == "we go for the WW push"
    long = "x " * 200 + "then the ww PUSH on the 20th " + "y " * 200
    s = srch.snippet(hit(long), ["WW", "push"], {})
    assert s.startswith("…") and s.endswith("…") and "ww PUSH" in s and len(s) <= srch.SNIPPET + 2
    s = srch.snippet(hit("the push " + "z" * 300), ["push"], {})
    assert s.startswith("the push") and s.endswith("…")
    assert srch.snippet(hit(files=["map.png", "plan v2.png"]), [], {}) == "📎 map.png, plan v2.png"
    assert srch.snippet(hit(embeds=1), [], {}) == "(embed)" and srch.snippet(hit(), [], {}) == "(no text)"
    assert srch.snippet(hit("**push** it"), ["push"], {}) == r"\*\*push\*\* it"


def test_dates_show_the_year_only_when_it_isnt_this_one():
    assert srch.when(ts(2026, 3, 14, 14, 2), NOW) == "14 Mar 14:02"
    assert srch.when(ts(2025, 3, 14, 14, 2), NOW) == "14 Mar 2025 14:02"
    assert srch.when(ts(2026, 7, 4, 9, 5), NOW) == "4 Jul 09:05"  # server time, summer too


def results(hits=(), **kw):
    return srch.Results(guild_id=9, hits=list(hits), total=kw.pop("total", len(hits)), **kw)


def test_the_reply_lists_hits_with_number_date_author_channel_and_link():
    q = parse("search WW push")
    text = srch.results_text(q, results([hit("we go for the WW push on the 20th")]), NOW)
    assert text == ("🔎 **WW push**\n"
                    "**1.** 14 Mar 14:02 · **Erik** · <#10>: we go for the WW push on the 20th "
                    "[↗](https://discord.com/channels/9/10/111)\n"
                    "-# newest first • only channels everyone here can see")


def test_the_head_says_the_filters_in_words():
    q = parse("search ww sort:old during:2026-03")
    text = srch.results_text(q, results([hit("ww")], authors=[2, 3], channels=[10]), NOW)
    assert text.startswith("🔎 **ww** from <@2> or <@3> in <#10> during March 2026\n")
    assert text.endswith("\n-# oldest first • only channels everyone here can see")
    q = parse("search from:<@2>")
    assert srch.results_text(q, results([hit("x")], authors=[2]), NOW).startswith("🔎 Messages from <@2>\n")
    many = srch.results_text(q, results([hit("x")], authors=list(range(1, 9))), NOW)
    assert many.startswith("🔎 Messages from <@1>, <@2>, <@3>, <@4>, <@5> or 3 more\n")


def test_nobody_can_pass_for_billy():
    q = parse("search ww")
    text = srch.results_text(q, results([hit("send at 15:58:51", who="Billy", own=True),
                                         hit("send at 12:00:00", who="Billy"),
                                         hit("beep", who="Hook", bot=True)]), NOW)
    lines = text.split("\n")
    assert "· **Billy (this bot)** ·" in lines[1]
    assert "· **Billy (a player, not the bot)** ·" in lines[2]
    assert "· **Hook (bot)** ·" in lines[3]
    assert all(re.match(r"\*\*\d+\.\*\* \d+ \w{3} ", line) for line in lines[1:4])  # number and date first


def test_invisible_characters_or_lookalike_letters_cant_make_a_player_pass_for_billy():
    """Zero-width and other invisible characters inside 'Billy' or 'this bot' don't hide the marker: escape()
    drops the zero-width ones and Discord draws the others as nothing, so the hit would read as Billy's own. Nor
    do letters of other scripts that look like Latin ones."""
    q = parse("search send")
    for name, bot, mark in [("Bi\u200blly (thi\u200bs bot)", False, "(a player, not the bot)"),
                            ("Bi\u200blly", False, "(a player, not the bot)"),
                            ("Bi\u00adlly (thi\u00ads bot)", False, "(a player, not the bot)"),
                            ("Bi\u200dlly (thi\u200ds bot)", False, "(a player, not the bot)"),
                            ("\u0412\u0456ll\u0443 (th\u0456s b\u043et)", False, "(a player, not the bot)"),
                            ("Bi\u2060lly", True, "(another bot, not Billy)")]:
        line = srch.results_text(q, results([hit("send at 12:00:00", who=name, bot=bot)]), NOW).split("\n")[1]
        author = line.split(" \u00b7 ")[1]
        assert author.endswith(f"{mark}**"), (name, author)
    assert srch.escape("a\u061cb") == "ab"  # the Arabic letter mark turns text around like the other bidi marks


def test_the_footer_facts():
    q = parse("search ww sort:best")
    text = srch.results_text(q, results([hit("ww")], skipped=2, indexing=True,
                                        stopped="Discord says I'm searching too much"), NOW)
    assert text.endswith("-# best match first • only channels everyone here can see • skipped 2 search messages • "
                         "stopped early: Discord says I'm searching too much • Discord is still indexing older messages")
    assert srch.results_text(q, results([hit("ww")], skipped=1), NOW).endswith(" • skipped 1 search message")
    ten = [hit(f"ww {i}", mid=111 + i) for i in range(srch.MAX_HITS)]  # as many as are shown: there may be more
    assert srch.results_text(q, results(ten), NOW).endswith(
        "-# best match first • only channels everyone here can see • there may be more: add words or filters")


def test_a_reply_never_depends_on_what_the_permissions_catch_left_out():
    """Discord's total and the hits left out would say how much was said about it in channels not everyone here
    can see ("billy search kick erik" in #general, answered "left out 3")."""
    q = parse("search kick erik")
    for hits in ([], [hit("kick erik?")], [hit(f"kick erik {i}", mid=111 + i) for i in range(srch.MAX_HITS)]):
        plain_reply = srch.results_text(q, results(hits, total=len(hits)), NOW)
        assert srch.results_text(q, results(hits, total=48210, left_out=75), NOW) == plain_reply
        assert not re.search(r"left out|in all|48|75", plain_reply)


def test_nothing_found():
    q = parse("search WW push in:#ops")
    text = srch.results_text(q, results([], channels=[10]), NOW)
    assert text == ("🔎 Nothing found for **WW push** in <#10>.\n"
                    "Discord matches whole words: try fewer or other words, or other filters.\n"
                    "-# newest first • only channels everyone here can see")
    q = parse("search from:<@2>")
    assert srch.results_text(q, results([], authors=[2]), NOW).startswith("🔎 Nothing found from <@2>.\nTry other")


def test_the_reply_is_one_message_however_long_the_hits_are():
    q = parse("search " + "push " * 200)
    names = "N" * 80
    hits = [hit(("**push** " * 400) + "<@2> " * 50, who=names, mid=10 ** 18 + i, cid=10 ** 18) for i in range(10)]
    text = srch.results_text(q, results(hits, total=999, left_out=12, indexing=True, stopped="Discord was slow"), NOW)
    assert len(text) <= srch.MAX_REPLY < 1990 and "more that didn't fit" in text
    shown = len(re.findall(r"^\*\*\d+\.\*\*", text, re.M))
    assert re.search(rf"^\+{10 - shown} more that didn't fit$", text, re.M) and shown >= 3
    assert text.endswith("Discord is still indexing older messages")
    # real ids (19 digits) and real names: the most that fit, in Discord's order, and the rest counted
    hits = [hit("we go for the WW push on the 20th, everyone with hammers ready by 18:00 server time please " * 2,
                who="Kvis the Destroyer", mid=1_446_000_000_000_000_000 + i, cid=1_446_000_000_000_000_001)
            for i in range(10)]
    text = srch.results_text(parse("search WW push"), results(hits, total=10), NOW)
    shown = re.findall(r"^\*\*(\d+)\.\*\*", text, re.M)
    assert shown == [str(i) for i in range(1, len(shown) + 1)] and len(text) <= srch.MAX_REPLY
    assert f"\n+{10 - len(shown)} more that didn't fit\n" in text


def test_problems_say_what_happened():
    assert str(srch.StillIndexing(1234)) == ("🔎 Discord is still building its search index for this server (1,234 "
                                             "messages so far). Try again in a minute.")
    assert str(srch.StillIndexing(None)).startswith("🔎 Discord is still building its search index for this server. ")
    assert str(srch.Refused(403)) == "🔎 Discord didn't let me search (403)."
    assert str(srch.Rejected("Invalid **Form** Body")) == r"🔎 Discord didn't accept that search (Invalid \*\*Form\*\* Body)."
    assert len(str(srch.Rejected("x" * 500))) < 260
    assert str(srch.TooMuch(42.3)) == "🔎 Discord says I'm searching too much. Try again in 43 s."
    assert str(srch.Trouble(503)) == "🔎 Discord had trouble with the search (503). Try again in a minute."
    assert srch.why_stopped(srch.TooMuch(1)) == "Discord says I'm searching too much"
    assert srch.why_stopped(asyncio.TimeoutError()) == "Discord was slow"
    assert srch.why_stopped(ValueError()) == "an error"


def test_asks_never_echo_backticks():
    assert srch.unknown_member("@Er`ik") == "I don't know who `Er'ik` is: write `from:@Er'ik` and pick them from Discord's list."
    assert srch.unknown_channel("#se`cret") == "I don't know a channel called `#se'cret`."
    assert "<#11>" in srch.not_here(11) and "secret" not in srch.not_here(11)


# ---------------------------------------------------------------- stats
def test_stats_text():
    s = srch.Stats(channels=12, total=48210, oldest=ts(2025, 1, 3, 10), searches=14, typical=0.62, slowest=3.21,
                   counts=[srch.ChannelCount(10, 9871), srch.ChannelCount(11, 20113, ts(2026, 12, 2, 11, 58))],
                   limit=5)
    assert srch.stats_text(s, NOW) == (
        "🔎 **What I can search** (channels everyone here can see)\n"
        "• Works ✅ • 48,210 messages • oldest: 3 Jan 2025\n"
        "• <#11> 20,113 (latest 2 Dec 11:58) • <#10> 9,871 • + 10 more channels\n"
        "• Since my restart: 14 searches • Discord's first answer to each: typically 0.6 s, slowest 3.2 s\n"
        "• Discord's search limit: 5 requests per window\n"
        "-# Each channel is counted with its threads and forum posts (of the archived ones, the newest 100).")
    assert "• Since my restart: 1 search\n" in srch.stats_text(srch.Stats(searches=1), NOW)
    capped = srch.stats_text(srch.Stats(capped=True), NOW)
    assert ("-# Counted 500 channels and threads (Discord's limit): channels first, the most recently active first.\n"
            "-# Each channel") in capped


def test_stats_text_when_things_go_wrong():
    s = srch.Stats(state="indexing", indexed=500, deep=True)
    text = srch.stats_text(s, NOW)
    assert "• ⏳ Discord is still building its search index for this server (500 messages so far)\n" in text
    assert "• Discord is still indexing older messages\n" in text and "• Since my restart: 0 searches\n" in text
    assert "• Discord's search limit: not seen yet\n" in text
    s = srch.Stats(state="failed", problem=str(srch.Refused(403)))
    assert "• ❌ Discord didn't let me search (403).\n" in srch.stats_text(s, NOW)
    s = srch.Stats(channels=3, total=10, counts=[srch.ChannelCount(10, 4)], not_counted=2,
                   why_not="Discord says I'm searching too much")
    assert "• Couldn't count 2 channels (Discord says I'm searching too much)\n" in srch.stats_text(s, NOW)
    assert "No channel here" in srch.stats_text(srch.Stats(state="none"), NOW)
    big = srch.Stats(channels=500, total=1, counts=[srch.ChannelCount(10 ** 18 + i, 10 ** 9) for i in range(20)])
    assert len(srch.stats_text(big, NOW)) <= srch.MAX_REPLY


def test_rate_limits_of_the_search_are_counted():
    counter = srch.RateLimits()

    def record(url):
        return logging.LogRecord("discord.http", logging.WARNING, __file__, 1,
                                 "We are being rate limited. %s %s responded with 429. Retrying in %.2f seconds.",
                                 ("GET", url, 1.5), None)

    counter.emit(record("https://discord.com/api/v10/guilds/9/messages/search"))
    counter.emit(record("https://discord.com/api/v10/channels/5/messages"))
    counter.emit(logging.LogRecord("discord.http", logging.WARNING, __file__, 1, "%s %s", ("only one",), None))  # broken
    assert counter.count == 1
    log = srch.SearchLog()
    for first in (0.5, 1.5, None, 0.7):  # three searches' first pages, and one whose first page failed
        log.first_page(first)
    log.record(9.0)  # a request: a later page, or the stats' own
    s = log.fill(srch.Stats())
    assert (s.searches, s.typical, s.slowest, s.limit) == (4, 0.7, 1.5, None)
    log.bucket = (5, 3, 4.25)
    assert log.fill(srch.Stats()).limit == 5  # only the limit shows: what's left depends on the pages read
    assert log.log_line() == ("searches 4, requests 1, typical 9.00 s, slowest 9.00 s, rate limits 0, not indexed 0, "
                              "bucket 5 per window, 3 left, reset in 4.2 s")


# ---------------------------------------------------------------- the router step
def found(**kw):
    return results([hit("we go for the WW push")], **kw)


class Provider:
    def __init__(self, answer=None, delay=0.0):
        self.answer, self.delay, self.calls = answer if answer is not None else found(), delay, []

    async def __call__(self, query, c):
        self.calls.append(query)
        if self.delay:
            await asyncio.sleep(self.delay)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def reply(text, c=None, provider=None):
    c = c or ctx()
    return run(search_reply(prepare(text, c), c, provider))


def test_route_without_discord_says_what_it_does():
    r = route("search WW push", ctx())
    assert r.text == srch.RULES_ONLY and r.kind == "answer" and r.route == "search"
    assert reply("search WW push") == r  # no provider (no Discord): the same


def test_a_search_through_the_router():
    p = Provider()
    r = reply("search WW push", provider=p)
    assert r.text.startswith("🔎 **WW push**\n**1.** 14 Mar 14:02 · **Erik** · <#10>: we go for the WW push")
    assert r.route == "search" and r.kind == "answer" and not r.plan and not r.reminder_ids
    assert [q.text for q in p.calls] == ["WW push"]
    stats = Provider(srch.Stats(channels=1, total=3))
    assert reply("search stats", provider=stats).text.startswith("🔎 **What I can search**")


def test_in_a_dm_discord_isnt_asked():
    p = Provider()
    r = reply("search WW push", ctx(guild=None), p)
    assert r.text == srch.DM_TEXT and p.calls == []


def test_twenty_searches_per_player_per_ten_minutes():
    store = Store(":memory:")
    p = Provider()
    for _ in range(srch.SEARCH_LIMIT):
        assert reply("search ww", ctx(store), p).text.startswith("🔎 **ww**")
    r = reply("search ww", ctx(store), p)
    assert r.text == "You've searched 20 times in the last 10 minutes. Give it a little while, then try again."
    assert len(p.calls) == srch.SEARCH_LIMIT  # Discord wasn't asked
    assert reply("search ww", ctx(store, author=2), p).text.startswith("🔎")  # someone else may
    assert reply("search ww", ctx(store, now=NOW + srch.SEARCH_WINDOW + 1), p).text.startswith("🔎")  # and later


def test_stats_twice_per_player_per_ten_minutes_and_apart_from_searches():
    store = Store(":memory:")
    p = Provider(srch.Stats())
    assert reply("search stats", ctx(store), p).text.startswith("🔎 **What I can search**")
    assert reply("search stats", ctx(store), p).text.startswith("🔎 **What I can search**")
    assert reply("search stats", ctx(store), p).text == ("You've asked for the search stats twice in the last 10 "
                                                         "minutes. Give it a little while, then try again.")
    assert reply("search ww", ctx(store), Provider()).text.startswith("🔎 **ww**")


def test_asks_and_the_usage_text_never_count_towards_the_limit():
    store = Store(":memory:")
    for _ in range(30):
        assert reply("search ww before:2026-13", ctx(store), Provider()).kind == "asks"
        assert reply("search", ctx(store), Provider()).text == srch.USAGE
    assert reply("search ww", ctx(store), Provider()).text.startswith("🔎 **ww**")


def test_asks_from_looking_up_a_name_or_channel_never_count_towards_the_limit():
    """Discord isn't asked when a from: name or an in: channel has to be fixed first: the use is given back."""
    store = Store(":memory:")
    unknown = Provider(srch.Problem(srch.unknown_member("Nobdy"), ask=True))
    for _ in range(srch.SEARCH_LIMIT + 5):
        assert reply("search ww from:Nobdy", ctx(store), unknown).kind == "asks"
    assert reply("search ww from:Kvis", ctx(store), Provider()).text.startswith("🔎 **ww**")
    for _ in range(srch.SEARCH_LIMIT - 1):  # a search Discord did answer still counts
        reply("search ww", ctx(store), Provider())
    assert reply("search ww", ctx(store), Provider()).text.startswith("You've searched 20 times")
    failed = Provider(srch.Trouble(503))  # Discord was asked (and failed): that counts too
    for _ in range(srch.SEARCH_LIMIT):
        reply("search ww", ctx(store, author=2), failed)
    assert reply("search ww", ctx(store, author=2), Provider()).text.startswith("You've searched 20 times")


def test_a_database_error_in_the_limit_is_a_reply_in_billys_words(caplog):
    class Broken(Store):
        def take_limit(self, *a, **kw):
            raise sqlite3.OperationalError("database is locked")

    p = Provider()
    r = reply("search ww", ctx(Broken(":memory:")), p)
    assert r.text == srch.BROKEN and r.route == "search" and p.calls == []
    assert "Could not check the search limit" in caplog.text

    class NoGiveBack(Store):
        def give_back(self, *a, **kw):
            raise sqlite3.OperationalError("database is locked")

    r = reply("search ww from:Nobdy", ctx(NoGiveBack(":memory:")), Provider(srch.Problem("who?", ask=True)))
    assert r.text == "who?" and r.kind == "asks"  # the ask still goes out (the use just keeps counting)


def test_a_reply_that_cant_be_written_is_a_reply_in_billys_words(monkeypatch):
    def broken(*a, **kw):
        raise ValueError("odd data")

    monkeypatch.setattr(srch, "results_text", broken)
    assert reply("search ww", provider=Provider()).text == srch.BROKEN


def test_the_limit_survives_a_restart(tmp_path):
    path = str(tmp_path / "billy.db")
    store = Store(path)
    for _ in range(srch.SEARCH_LIMIT):
        reply("search ww", ctx(store), Provider())
    store.db.close()
    p = Provider()
    assert reply("search ww", ctx(Store(path)), p).text.startswith("You've searched 20 times") and p.calls == []


def test_every_failure_is_a_reply_in_billys_words(monkeypatch, caplog):
    assert reply("search ww", provider=Provider(srch.Refused(403))).text == "🔎 Discord didn't let me search (403)."
    r = reply("search ww from:Nobody", provider=Provider(srch.Problem(srch.unknown_member("Nobody"), ask=True)))
    assert r.kind == "asks" and r.text.startswith("I don't know who `Nobody` is")
    assert reply("search ww", provider=Provider(RuntimeError("boom"))).text == srch.BROKEN
    assert "Search for message 100 failed" in caplog.text
    monkeypatch.setattr(srch, "SEARCH_TIMEOUT", 0.05)
    assert reply("search ww", provider=Provider(delay=1)).text == srch.TOO_SLOW
    monkeypatch.setattr(srch, "STATS_TIMEOUT", 0.05)
    assert reply("search stats", provider=Provider(srch.Stats(), delay=1)).text == srch.TOO_SLOW


def test_the_reply_uses_the_clock_at_posting_time():
    year_later = ts(2027, 1, 5, 12)
    r = reply("search ww", ctx(clock=lambda: year_later), Provider())
    assert "14 Mar 2026 14:02" in r.text  # last year's now
