# Changelog

What changed in Billy, newest first. Each section names the commits it came from. The bugs behind the
"Fixed" lines are described one by one (what players saw, why, what Billy does now, and the test that keeps
it fixed) in [docs/FIXLOG.md](docs/FIXLOG.md). All times are Travian server time (London).

A "Known limitations at this point" list describes that commit, so it can name things fixed later;
the newest section's "Still open now" list is the current state.

## Not on main yet: branch `claude/watcher-fixes-2`

### The attack watcher's second live run (2026-12-07)

**Fixed** (details: [FIXLOG W2](docs/FIXLOG.md#w2))

- Turning the watcher off made Billy say it was "back and looking again" (W2-02). Billy now says it was switched off, or that it is running but can't see the game.
- In the extension (Attack notifier 1.3.0, not in this repo): an incoming attack on a village without a rally point was never reported, and one unreadable village could keep the others from being checked (W2-01). Such a village now gets a ⚠️ warning post.

## Merged into main: branch `claude/watcher-links` (`9d5f2ba`)

### The attack watcher's first live run (2026-12-06)

**Fixed** (details: [FIXLOG W](docs/FIXLOG.md#w))

- Landings were ~4 s early (W-01). Billy now gives the game's own arrival second whenever it agrees with the countdown within 2 s.
- The watcher's posts showed a wall of letters (W-02): its data now hides in a link (the village name opens its rally point).

## Merged into main: branch `claude/attack-watcher`

### The attack watcher's reports (2026-12-06)

A team member runs a small browser extension (the "Attack Watcher", its own project outside this repo) on an always-on computer at home. It reads the game in that player's own logged-in browser and posts to a Discord webhook in a channel. **Billy itself still never touches Travian:** he only reads what the watcher posts. No database change, nothing to set up on the server.

**Added**

- A watcher report of new real attacks on a village gets an answer: each attack's landing in server time, worked out from the game's countdown (±1 s, so the exact second is still checked at the rally point), soonest first, with a ready `billy land HH:MM:SS tt <your travel time>` line for the cut. When the game's own arrival clock disagrees with the countdown by more than 1 s, the answer shows both. When the watcher computer's clock is more than 2 s off Discord's, Billy corrects for it and says so.
- The watcher keeps one status message up to date (edited after every look) with the time its next look is due. When that is 10 min overdue, Billy says in that channel that it has gone quiet (attacks are NOT being watched; check the computer), once, and says when it is back. Time Billy was down himself doesn't count against it.
- Reports are read from the `-# w1 <data>` line at the end of a webhook message (`billy/watcher.py`). Other webhook messages, and garbled data, are ignored; game text (names, villages) is shown as written: it can't ping, format or fake a timestamp.
- **Which unit is coming** (`billy/speed.py`): the watcher sends both villages' squares and the last time it saw the attacked village's list without the new attack. The attack was sent between then and when it was first seen, so its travel time lies in a window; Billy lists the unit speeds and tournament square levels that fit it, e.g. "↳ speed: **catapults** (TS 3)" or "**catapults** (TS 2–4) or **rams/chief** (TS 0)". The travel formula matches the in-game travel simulator to the second (first 20 fields at base speed, the rest +20% per TS level; troop speed ×2 on the group's 3x servers). Each attacker village's possible TS levels are remembered for 3 days per game server (meta `ts_seen`) and narrow later answers ("Attacker TS from its attacks so far: (-147|-33): TS 3"). Only when nothing fits without one, a speed artefact (the titan boots: ×1.5 great, ×2 slight or unique) is tried and named. Without an earlier look at that village's list, the answer says the speed is unknown this time.

**Still open now**

- A report posted while Billy is down isn't answered when he is back (the watcher's own message still says village, count and first countdown).
- Unit speeds: Spartans and Vikings aren't in the speed table yet; hero boots/horse aren't tried; the troop speed factor (2) is fixed for 3x servers (the group plays 3x).

## Merged into main: branch `claude/optimistic-gates-4poaov`

Two parts, built together as phases 0 and 1 of the AI-native proposal ([docs/design/ai-native.md](docs/design/ai-native.md)): safety rails for the optional AI, and `billy search`, Discord's own message search with no AI. Once this is merged into `main`, auto-deploy installs it by itself. The database goes to version 7 (a new table and three new columns; the deploy's snapshot and rollback cover it as before). Nothing needs to be set up.

### `billy search` and safety rails for the AI (2026-12-05)

Commits: `74fc6b6` (database version 6), `32ed071` (the AI safety rails), `d03d6dd` (`billy search`), `3d1e861` and `7b3fcd1` (the two merged), `a0a298e` (search replies say nothing about hidden channels), `f0915d5` (the review fixes), `d6dc77c` (a typed list after `from:` or `in:` with spaces after the commas counts as several), `897851b` (the second review's fixes), `50d460f`, `7545b0f`, `835e84d`, `847e99a` and `f66057a` (the third review's fixes and three more found while making them), `4b1f046`, `536dc8c` and `c238a1a` (the fourth review's fixes), `1155e51` (the fixes of Copilot's review), `af46281` (the fixes of their review). The group wants to know whether Discord's message search is good enough to be Billy's long-term memory (months back, not just the 7 days questions about the past read), and the AI agent planned for phase 2 would use it as its search tool. So `billy search` is a plain command first: it costs nothing and needs no AI. The safety rails make the AI that is already live safer to run: a timing answer no longer waits minutes for a slow API, a failing API is left alone for a while, and chat can't use up the money timing checks need.

A review with five lenses (search safety, search correctness, the deadline and breaker, budget and limits, and a blind hunt for regressions) found 12 findings. Verifiers confirmed 9 distinct issues and refuted one (the "Timing checks take about" line in `billy ai` counts calls with an answer: that is the documented design). All 9 are fixed in `f0915d5`. A second review of those fixes (clean stops, search leaks, search correctness) found 11 more. 10 were confirmed and fixed in `897851b`, with two more found while fixing them; one was refuted (LEAK-2: the search stats could in theory still reflect Discord's rate limit, which can't be shown to happen and lost what it could tell with the LEAK-1 fix). A third review of those (clean stops and answers, search scope and names, lookalike letters) found 14 more, each with a test that failed. Verifiers confirmed the five most severe they re-ran and refuted one: that a search without `in:` missed archived threads, since JDA's documentation, written against the live API, says that searching a channel also searches its threads (Billy names the archived threads anyway until that is measured). The other 13 are fixed in `50d460f` and `835e84d`, and three more found while fixing them in `7545b0f`, `847e99a` and `f66057a`. A fourth review of those (answers kept in step, search and history scope, lookalike letters) found 14 more, each with a test that failed. Verifiers re-ran the six most severe and confirmed all six. They are fixed in `4b1f046`, `536dc8c` and `c238a1a`, with two more found while fixing them. Copilot's review of the pull request then found 3 more, each confirmed by reading the code; they are fixed in `1155e51`. A review of those fixes found 7 more. Verifiers re-ran each one: they confirmed 5 and found the other 2 older than the fixes. All 7 are fixed in `af46281`.

**Added**

- `billy search`: Discord's own message search, with no AI. `billy search WW push from:@Erik in:#ops during:2026-03 sort:old`.
  - Words: Discord matches whole words. `from:@Erik`, `from:me`, `from:billy` (who wrote it; several: `from:@Erik, @Anna`), `in:#ops` (a channel or thread), `during:2026-03`, `before:2026-03-14`, `after:2025` (server time), `sort:old` or `sort:best` (newest first if you don't say). `billy search` alone explains it.
  - A reply lists up to 10 hits, each with its number, date, author, channel, the text around your words and a link to the message (↗). Billy's own messages show as "Billy (this bot)"; a player whose name reads "Billy" or "this bot" (also with invisible characters or lookalike letters) shows as "(a player, not the bot)", so no hit can pass for one of his answers. Formatting in a hit is shown as text, and mentions as names; nothing pings.
  - Only messages from channels that everyone who can see the channel you ask in can also see and scroll back in, and that you and Billy can read (a voice channel's chat: also join). Never private threads; age-restricted channels only when you ask in one. Hits from other channels are left out without a trace: the reply has no total, no "N left out" and no time taken, because those would tell the people here how much was said where they can't look. The footer says "only channels everyone here can see", and "there may be more: add words or filters" when it shows 10 hits.
  - Threads count with their channel: `in:#ops` also searches #ops's threads, `in:` a forum searches its posts, and a search without `in:` takes in archived threads and forum posts too (the newest 100 of each channel). `in:` also takes a thread's or forum post's name, archived ones included. With more than 500 channels and threads (Discord's limit), threads are left out before channels, the least recently active first, and the footer says so.
  - `in:` a channel not everyone here can see: "I can't search #x for you here: not everyone here can see it. Ask me in #x". One where not everyone who can see it can scroll back: "I can't search #x for you: not everyone who can see it can read its older messages, so I don't quote them". A name Billy doesn't know, or several members it could be: he asks you to write `from:@Name` and pick them from Discord's list. A full stop after a name (`in:#ops.`) is fine.
  - `billy search stats`: how many messages there are and since when, the busiest channels everyone here can see, how many searches since Billy's restart and how fast Discord answers their first page, and Discord's search limit. When the total had to leave channels out (Discord's limit of 500 channels and threads), it says so.
  - 20 searches and 2 stats per player per 10 minutes, kept in the database (a restart doesn't reset them). Asks about the command, a name or a channel don't count.
  - It works the same with the AI on, off, paused or over budget. Editing the search message runs it again, and the catch-up answers a search Billy missed while he was away.
  - For oet, the log has one line per search (hits shown and left out, results read, pages, seconds; never a word of what was found) and one per `billy search stats` (requests, times, Discord's rate limits and its "not indexed yet" answers since the restart), to measure Discord's search.
- One deadline for the AI check of a timing message: 45 s, or 10 s when the send (or build start) is due within 5 minutes. Then Billy answers from his rules alone: "-# 🤖 The AI double-check took too long, so this answer is from my rules alone." (an ask the AI was rescuing: "The AI took too long to read it, so I'm asking"). Before, a hanging API could hold the answer for up to 6 minutes. A call the deadline cuts off is booked at its input cost and shows as "too slow" in `billy ai`.
- A circuit breaker: 3 AI service errors (not refusals or unusable answers) within 2 minutes pause the AI for 5 minutes, and Billy answers as with the AI off. Then the first call that finishes decides. `billy status`: "🤖 AI: ⚠️ paused for 5 min (AI service errors: 3 in 1 min)"; `billy ai` names the last error.
- Money kept for timing checks: chat and questions about the past stop at the budget minus a reserve ($15 a month and $3 a day by default; `BILLY_AI_TIMING_RESERVE_USD` and `BILLY_AI_TIMING_RESERVE_DAILY_USD`, each at most half its limit), or just before that, once what's left can't pay for a chat on the group's default model. Then chat gets the old small talk, and so does a question about the past (only the chat AI can tell one, and it isn't asked then; one whose money runs out while Billy answers it says when the money is back), and `billy status` says "on for timing checks only until …". A chat or a question about the past is made only when the most it could cost (a refused attempt retried server-side included) fits in what's left for them. A question about the past that doesn't fit says so ("That could cost up to $0.61, more than the AI budget left today ($0.30)."), and so does a chat on a model you named ("An answer from Opus 5.5 could cost up to $0.67, more than the AI budget left today ($0.40). Ask again without naming a model: Sonnet 5.5 answers then."). Timing checks go on until the whole budget is used.
- `billy ai` says where the month's spend is heading ("On pace for about $12.40 this month (last 7 days: $0.41 a day)", with a warning and the day the AI would pause when that is over the limit) and how long timing checks take ("Timing checks take about 4.2 s (slowest 12.1 s, last 7 days)").
- Questions about the past run one at a time: "I'm already reading back through the chat for someone else. Ask me again in a minute." That doesn't use up one of your questions.
- The chat AI knows `billy search` and suggests it for questions about longer ago than a week; a question about the past whose log doesn't have the answer suggests it too.

**Changed**

- The per-player AI limits (20 chats per 10 minutes, 10 questions about the past per hour) are kept in the database, so a restart or an update no longer resets them.
- Every AI call is recorded with the player it was for and how long it took (two new columns in the AI call table, and a new table for the per-player limits).
- A call cut off by a restart shows as "cut off by a restart" in `billy ai` and `billy status`.
- When systemd stops or restarts Billy (a deploy, `systemctl restart billy`, a reboot), he now shuts down cleanly: AI calls still running are cancelled and booked, so their cost isn't missing from the budget. An answer or an edit the stop cut off is put right after the restart: an update is done again, an answer Discord already had is taken up, with its ⏰ reminders, and a send list cut off between its two parts is finished (the rest posted, its send plan and ⏰ saved, and a teammate's ⏰ from meanwhile counted, also when the question is corrected before Billy gets to it).
- Questions about the past read age-restricted channels only when asked in one, like the search.
- `tools/ai_eval.py` stops when the breaker pauses the AI, and counts the checks that hit the deadline.
- Auto-deploy waits while Billy is answering any message or edit, with the AI or without ("Billy is answering a message (since …)"); before, it waited only while the AI read one.

**Fixed**

- Questions about the past asked in a channel that some people can see but not scroll back in (a news channel, say) read that channel's last 7 days and posted the answer there, for everyone. Live on `main` since the questions about the past. Now a channel is read only when everyone who can see the channel you asked in can also read its history, the asking channel too. Members who have left the server no longer count when Billy works that out.
- A player whose name reads "Billy (this bot)" with invisible characters (`Bi<U+200B>lly`, with a zero-width space after `Bi`), lookalike letters from other alphabets, small capitals (`ʙɪʟʟʏ`), vertical bars or the currency signs fancy-text generators use (`฿łⱠⱠɎ`) showed in the history log without the "(a player, not the bot)" marker, so the AI could take their lines for Billy's answers. Live on `main` since the questions about the past. Billy now reads names with Unicode's own list of lookalike characters, plus his own picks (since the fourth review also box-drawing lines and corners, the broken bar, the dollar sign, and a vertical line mark on a space, which shows as a line).
- When Discord failed to update Billy's answer after a player edited the question (a server error, a timeout), the answer kept the old send time for good. The next edit then posted a second answer, and the teammates' ⏰ reminders stayed on the old send times. Live on `main`. Now the update is done again by the next edit, or when Billy next logs in to Discord (a restart, an update, or a lost connection that Discord doesn't resume; for a question up to two days old).
- Questions about the past read the chat of a voice channel that only some people here may join, and so only they may read (Discord's rule), and could quote it to everyone. Asked in such a chat, they also left out channels that everyone who may join it can see, as if everyone who can see the voice channel read the answer there. Both live on `main` since the questions about the past. Now a voice or stage channel's chat counts only when everyone here may join it, and in such a chat only those who may join count.
- When Billy was stopped or restarted at the very moment he posted or updated an answer (a fraction of a second), the answer could be forgotten: a teammate's ⏰ on it did nothing, the next correction posted a second answer and left the reminders on the old send time, or a reminder that had been corrected away still fired. Live on `main`. Now Billy records each message as soon as Discord has it, saves an edit's reminders before he updates his answer, and after the restart takes his reply in the channel as the answer.
- A correction made a few seconds after asking, while the AI was still checking the first version, was never answered: Billy's answer, its send plan and the ⏰ reminders stayed on the old send time. Live on `main` since the AI (before it, only in the split second Billy's answer was being posted). Now the correction is applied as soon as the first answer is out.
- An edit that moved no send (a typo fixed after a ⏰ reminder had gone out) pinged that reminder again and told teammates their reminders had moved. Live on `main`. Now the plan and its reminders stay as they are, and the answer says "⏰ Reminders unchanged."
- A question asked while Billy was away, about a landing that had passed shortly before, could be answered for the next day ("in 22 h 20 min", with ⏰) when his late answer came over an hour after that landing. Live on `main` since the catch-up. Now an answer worked out late places the time as it was when you asked.
- An edit cut off by a restart while the AI read it was lost for good on a question older than 30 minutes (a chat question, or a timing question whose send had passed; on this branch also a search): the answer kept answering the old question. Live on `main`. Now it is done again after the restart, for questions up to two days old.
- A send list long enough for two messages whose second part Discord refused (twice, a server error, say) never showed its last rows, and nothing said so; their ⏰ reminders still came. Live on `main`. Now those rows are posted the next time Billy logs in to Discord (for a question up to two days old) or the question is edited.
- The other review findings fixed before the merge are in the fix log; players never saw them.

**Still open now**

- With travel of 23 h or more written as H:MM:SS (`travel 30:00:00`), the send shows as already passed and no ⏰ is offered (rare on 3x; the bold send clock is right). A travel time with days in it (`1d 2h 30m`) gets an ask.
- Billy still can't add or take off seconds, add up times or build levels, convert between server speeds, or plan a time more than 23 hours away. Since hunt round 5 he asks for the exact times in all of these cases instead of leaving the extra out.
- Hunt round 5 traded a few answers for asks. Row numbers written as `1:`, `1 -`, `1 3:06:08`, `No. 1` or `A 12` ask (write `1)`, `1.`, `#1` or `v1`), and so do an emoticon like `8)` right after a time, `tomorrow` or `in 2 days` in a remark (`see you tomorrow`, unless the time is tomorrow anyway), `tt 3:06:08 for them` (is it HIS travel time?), two-digit decimal hours (`2.25h`), a misspelled hours word after H:MM (`3:06 hod`) and a troop time and a build time in one message. As on main, a keyword glued to a time with two-digit hours (`tt13:06:08`, `bt12:00:00`) asks which time it is: put a space after the keyword.
- `billy land 19:04:59 tt 3:06:08, troops back in 1:00:00` (no "his" or "my") is read as a follow-home on HIS troops, as before, and `land 19:04:59 tt 2:14:33 back in 20 min` gets the follow-home ask for three times. With `my troops` or `my def` Billy asks whose troops they are.
- List labels stay short: `my off vill` shows as `off`, `Village 2` as `2`, `New Village` as `New`, `from 12|34` as `12`, and a village called `Follow` as `#1`. A remark after a row's time is left out of the label when it is in brackets or starts with a word like `in`, `at` or `for` (`(20 cats)`, `in the same second`); other words stay in it (`B07 2:10:15 same second` shows as `B07 same second`, `Bob 3:06:08 - 2 nukes` as `Bob 2 nukes`). The times are right.
- `billy land 19:04:59 (in 2h 10m) travel 1h 5m` still answers 17:59:59, also when 19:04:59 is not 2 h 10 min away: a countdown in brackets right after the landing is taken as saying the same thing.
- When Discord takes more than 15 s to confirm a reminder message, Billy sends it again, so it can show up twice.
- Asking for a reminder in the same message as the timing question doesn't work: with a lead (`remind me 5 min before`) Billy says so and asks you to react ⏰ to his answer or reply `billy remind me 5 min before` instead.
- For op threads, Billy's role needs "Send Messages in Threads"; without it his answers and reminders there fail.
- The catch-up reads back at most 30 minutes (500 messages per channel). After a longer outage, older questions aren't answered: ask again.
- An update restarts Billy: for about 10 to 20 seconds he doesn't answer, and answers to questions from that gap come late (marked as late).
- If an automatic deploy fails and its rollback fails too, Billy is down and can't say so. Only the optional `DEPLOY_WEBHOOK_URL` (and `HEALTHCHECK_URL`) tell anyone.
- The AI has been live since 2026-12-04 and the group finds it a big improvement, but it hasn't been measured yet: `tools/ai_eval.py` hasn't been run, and the tests use stand-ins. Try `python3 tools/ai_eval.py` first: it says what a run would cost and sends nothing without `--yes`.
- With the AI on, a timing answer waits for it: at most 45 s, or 10 s when the send is due within 5 minutes; then Billy answers from his rules alone and says so. How long the checks usually take shows in `billy ai` once some have run. `billy ai off` before an op avoids the wait altogether. The 45 s and 10 s are guesses, to be tuned from those numbers.
- Questions about the past and `billy search` only use channels that everyone who can see the asking channel can also see and scroll back in (the asking channel too), and age-restricted channels only when asked in one. Billy can't list the members, so he works it out from the permissions, and anything unsure counts as no: a channel can be left out that everyone could in fact see. Ask in the channel it is about. A channel some who can see it can't scroll back in (a news channel, say) is never quoted, not even when asked in it. A voice or stage channel's chat is read only by those who may join it (Discord's documentation; not tried against Discord), so only they count there. The footer of a question about the past says how many channels were left out; a search says nothing about hidden channels, on purpose.
- Private threads are never read, and archived threads only up to 50 per channel. Reading goes back at most 7 days and stops at 1,500 messages in one channel, 4,000 messages (350,000 characters) in all, or after 60 s; the footer then says "(older ones didn't fit)", or "couldn't read #x" for a channel it got nothing from. For longer ago, use `billy search`.
- An AI reply with a time that isn't in the chat is never posted, even when the time is right (for example `19:04` from the chat written as `19:04:00`): chat falls back to the small talk, a question about the past gets "I couldn't answer that safely".
- Whether a chat message is a question about the past is the AI's call. One it misses gets a normal chat answer, which only sees the last 30 minutes of the channel. Those 30 minutes are given to the AI without checking whether everyone there may scroll back in the channel (they saw those messages come in, unless they arrived later).
- `billy search` hasn't been tried on the server yet: how far back Discord's search reaches, how fast it answers, and whether naming a channel also searches its threads (JDA's documentation, written against the live API, says it does, and Discord's help says the app's search does) are not known. `billy search stats` and the log line of every search are there to find out (the log counts the hits "from a channel not asked for": any at all means Discord counts a channel's threads as its own). If it does, more than 75 hits in private threads Billy was added to, among a search's newest 150, can still push a hit off the reply (they are never shown), and `billy search stats` counts those threads' messages with their channel's. Hits in those threads also make Billy read more pages (at most 6), so the reply can come later. Discord matches whole words only, and age-restricted channels are handled as Discord's documentation describes (not tried against Discord).
- A search names the channels everyone here may see with their threads and forum posts, the newest 100 archived ones of each channel included (at most 500 in all: channels first, the most recently active first). If naming a channel doesn't also search its threads, an older archived thread is found only with `in:` and a mention of it (`<#` and its id `>`). An `in:` name is one word, so a thread whose name has spaces needs a mention too (type `#` and pick it from Discord's list), and a name finds an archived thread only among the newest 100 of its channel. Listing the archived threads takes a request per channel on every search without `in:` (4 at a time, at most 5 s), which isn't needed if naming a channel also searches its threads.
- `from:` with a typed name only finds members Billy has seen lately (he can't list the members): pick the name from Discord's list (`from:@Name`), and `from:me` always works.
- A search reply is one message: very long hits can push the last ones out ("+2 more that didn't fit").
- Billy reads names with Unicode's list of lookalike characters (version 13.0.0) plus his own picks, so a name that reads "Billy" or "this bot" is marked whatever its letters. Letters that only look alike in some fonts, or characters added to Unicode after that list, could still let a very determined player make a name look like his; a real name that reads like his (`Hillbilly`) is marked as a player too. The link of a search hit always opens the real message under its real author.
- When Discord fails to update Billy's answer after an edit, the answer shows the old text until the question is edited again or Billy logs in to Discord again (a restart, an update, or a lost connection that Discord doesn't resume; for a question up to two days old); his reminders already follow the new times. A reminder's or a command's confirmation isn't redone (that would set the reminder twice): it shows the old text until the next edit, but the new reminder is set. When Discord fails to post the later part of a send list, its last rows show only then too (their ⏰ reminders work meanwhile), without a note that they are late, and twice if Discord had posted them after all; other long answers that lose a part stay as they are.
- When Billy is stopped (an update, a restart) at the very moment he posts or updates an answer, the answer is put right after the restart, with a few flaws: the second part of a long answer can show up twice, or never (a first answer's, if Discord didn't have it yet; if it did, a later edit leaves that part as it was; a send list is finished after the restart, so its second part shows up twice if Discord had it); an update redone after the restart says "⏰ Reminders unchanged." and teammates aren't told that their ⏰ reminders moved (they did, before the stop); and his own ⏰ under the answer can be missing if the stop comes just as he adds it (reacting ⏰ still works).

Fix log: [51 entries](docs/FIXLOG.md#s).

## Merged into `main` on 2026-12-04 (pull request #4)

Merge commit `4b68857`. Two parts: parser hunt round 5 (fixes for confidently wrong times that were live on `main`),
and the optional AI. Auto-deploy installed it the same night, with the API key already in /opt/billy/.env, so the
AI has been on since then (`billy ai off` switches it off for everyone; see Setup below).

### Parser hunt round 5: a number next to a time is no longer dropped (2026-12-04)

Commits: `5b89b36`, `549d68f` (its review fixes), `3997c12` (the extra review fixes, see "Extra review" below), and these notes in `1a0de79` and the commit after `3997c12`. The docs check of the AI stretch found that `travel 2h30:` lost its minutes. That started a fifth parser hunt, aimed at what the earlier rounds hadn't tried: travel times written with units, numbers and text right next to a time, offsets, countdowns, corrections, other days and time zones. About 3,500 messages gave 42 groups of confirmed misreads. All of them were live on `main`, and all were confidently wrong send, landing or start times. `5b89b36` fixed the 42, with the right answer or with an ask. Three reviewers then attacked that fix: 21 forms it had missed, 12 needless asks or new mistakes, and 13 fresh finds, among them a pattern that could freeze Billy. All 46 were reproduced and fixed in `549d68f`. The rule behind most of it: a number touching a time that isn't part of it makes Billy ask instead of being left out. On the 1,962 older hunt-corpus messages the score is unchanged (1,803 correct; two expectations were changed to an ask on purpose), and the corpus now has 2,550 messages.

**Added**

- Travel times that got an ask before: `an hour and a half`, `half an hour and 5 min`, `2 and a half hours`, `a quarter of an hour`, `three quarters of an hour`, `tt:2h30`, `7 minuter 29 sekunder`.
- `billy 15:58:51 add 3:06:08` gives the landing time (19:04:59), like `15:58:51 + 3:06:08`.

**Changed**

Billy now asks, with a hint how to write it, instead of answering when a message has something he can't work out exactly:

- A number touching a time that isn't part of it: `travel 2 hours and 30`, `(tt 2h 30)`, `land 1 9:04:59`, `travel 2h30m 3 nukes`, `tt 3:06:08 8)`. Billy says "I can't read `2 hours and 30` exactly. Write it as H:MM:SS". A count after a whole time still answers (`2h30m with 3 waves`, `tt 3:06:08 - 3 nukes`, `15 fields`).
- A mistyped clock or an hours marker after H:MM: `3:06;08`, `3:06 08`, `3:06:08.5`, `3.5:06:08`, `3:06 hs`, `3:06 (hours)`, `3:06u` ("Is `3:06 hs` hours and minutes, or minutes and seconds?").
- An unknown word or typo in a travel time (`2 hiurs 30 min`, `2u 30m`, `1hand 5m`), a number word after the hours (`an hour thirty`, `2h fifteen`), and a duration in words next to a travel time (`i need an hour`).
- Fractions and days in a travel time (`1/2 h`, `1d 2h 30m`), and two-digit decimal hours, with both readings: "Is `2.30h` `2:30:00` or `2:18:00`?". `2.5h`, `2,5h` and `1.75h` are still read.
- Vague, ranged or impossible amounts: `2h30ish`, `2 hours and a few minutes`, `3:06:08 or so`, `2 or 3 hours`, `less than an hour`, `1h+`, `1h 90m`, `2h 60m`, `1.5h 30m`.
- Unit times that could be one time or several: `tts 1h, 45m, 30m`, `2h & 45m & 30m`, `my two vills: 2h, 45m`, `1h 30m and 10m`, `1h an 5m`, `3:06 3:06:08` ("Is `1h, 45m` one travel/build time or several?"). `tts 3h 2h 1h` and `tt 2h 30m, 1h 5m` are still lists.
- Offsets in words or signs: `+ a sec`, `+ 1`, `a sec b4`, `±1`, `+ en sekund`, `(sec later)`, `spaced by a second`, `with 1 sec gap` ("I can't add or take off seconds yet").
- Sums and multipliers: `3:06:08 + 0:00:01`, `& 0:00:01`, `bt 1:05:03 + 1:12:40`, `x2`, `times 2`, `/3`, `x1.5` ("I don't add, take off or multiply times"). Several build levels (`bt 2x 1:05:03`, `2 levels ... each`): "Is that more than one level?". Speed notes (`on 1x, server is 3x`, `2x faster`, `without TS`, `w/o boots`): Billy asks for the travel time your own rally point shows. `x3 server`, `wave 1/4` and `wall lvl 20` still answer.
- Countdowns: `lands 2:14:33 from now`, `02:14:33 hrs to go`, `eta 2h 10m`, `attack 2h 10m out`, `he sent 2h 10m ago`, a row `v2 in 45m`. A single-digit hour after `incoming`, `hits` or `lands` (`incoming 2:14:33`): "Is `2:14:33` the server time it lands (`02:14:33`), or a countdown?". `land 2:14:33` is still a clock.
- Corrections: `~~3:06:08~~ 3:06:10`, `*3:06:10`, `edit: 3:06:09`, `no wait`, `i mean`, `actually`, `nvm`, `should be`, `(3:06:09)`, `(3:06:09 w/ hero)`, `2h30m not 3h` ("I see a correction next to `3:06:09` ... Edit your message").
- Another day: dates, weekdays, `on the 5th`, `next day`, `in 2 days` ("I plan every time within the next 23 hours"). `tomorrow` and `yesterday` answer only when Billy places the time on that day anyway: in the evening, `tomorrow land 07:04:59` answers; in the morning, `land 19:04:59 tomorrow` gets "You said tomorrow, but I'd place `19:04:59` today".
- Another time zone next to a time: `CET`, `EST`, `GMT`, `UTC`, `19:04:59z`, `NY time`, `swedish time`, `my time` ("All my times are server time (London, https://time.is/London)"). `server time`, `ST` and `london` are fine, and `my time 3:06:08` is your travel time.
- A list row Billy can't read (`B 2;10;15`, also in a comma list) asks instead of being left out. `tt 3:06:08 for them` asks whether it is HIS travel time.
- Row numbers written as `1:`, `1 -`, `1 3:06:08`, `No. 1` or `A 12` ask. `1)`, `1.`, `#1` and `v1` work as before.
- A glued `bt1:20:00` gets the build headline "Start building at exactly:" (the time was right before, under the troop headline).

**Fixed**

All of these were live on `main`, each a confidently wrong time:

- Travel times with units were split into a send list or lost parts: `billy land 19:04:59 travel 2 hrs. 30 mins.` answered 17:04:59 and 18:34:59 instead of one send at 16:34:59, `travel 2h:30m` answered 17:04:59, `2:30h 15s` gave two rows (right: 16:34:44), and `_2:30 h_` in italics answered 19:02:29. In a follow-home, `my travel 7m:29s` gave 16:43:11 instead of 16:42:42.
- Hours in words were dropped: `takes me an hour 20 min` answered 18:44:59 (right: 17:44:59), `1 hour and a half` 18:04:59 (right: 17:34:59). A typo dropped them too: `2 hiurs 30 min` answered 18:34:59.
- A number next to a travel time was dropped: `travel 2 hours and 30` and `(tt 2h 30)` answered 17:04:59 (travel 2:00:00), `land 1 9:04:59` (a typo for 19:04:59) answered 05:58:51, and `tt 3|06:08` answered 18:58:51.
- Mistyped clocks were read as minutes and seconds, hours off: `travel 3:06;08`, `3:06 08`, `3:06 hs` and `3:06 (hours)` answered 19:01:53 instead of about 15:58:51, `3.5:06:08` answered 13:58:51, and `build time 1:00;00` started a minute before the finish.
- `travel 1/2 h` was read as 2 hours and `3/4 h` as 4 hours; `2.30h` was read as 2:18:00 without asking; `1d 2h 30m` dropped the day.
- Send lists: `tts 1h, 45m, 30m` merged the first two villages into 1:45:00 and lost one; `1h 30m and 10m` split one travel time into two rows; a row Billy couldn't read (`cap:2h30m`, `B 2;10;15`) was left out without a word while the rest answered.
- `billy **15:58:51** + **3:06:08**`, `(15:58:51) + (3:06:08)` and `15:58:51 + ~3:06:08` answered "send at 12:52:43", taking the send time as the landing. Right: "Troops land at exactly: 19:04:59", as for the plain `15:58:51 + 3:06:08`.
- Offsets, sums and speed notes were ignored: `land 19:04:59 + a sec` and `travel 3:06:08 + 1` answered as if they weren't there; `with 1 sec gap`, `+ 0:00:01` and `bt 1:05:03 + 1:12:40` added rows; `bt 2x 1:05:03` and `wall 2 levels, bt 1:05:03 each` started a whole level late (17:59:56 instead of 16:54:53); `tt 9:18:24 on 1x, server is 3x` answered 09:46:35 instead of 15:58:51.
- Vague amounts were read as exact: `2 hours and a few minutes` as 2:00:00, `2 or 3 hours` as 3:00:00, `1h 90m` as 2:30:00.
- Countdowns: at 10:00, `lands 2:14:33 from now` and `incoming 2:14:33` answered send 01:09:33 (a landing at 02:14:33 instead of 12:14:33); `nuke lands 19:04:59 (eta 2h 10m)` and `attack 2h 10m out` added the countdown as a send row; `v2 in 45m` was left out of the list.
- Corrections became a send list with the old time as a row: `~~3:06:08~~ 3:06:10`, `*3:06:10`, `actually 3:06:10`, `nvm 3:06:09`, `2h30m not 3h`. `correction: tt 3:06:10` even put the label "correction" on the old row.
- Other days and zones were planned as today in server time: `land tomorrow 19:04:59` at 10:00 answered today's 15:58:51 (the ⏰ a day early), and so did `on the 5th`, `5 dec` and `next day`; `sent at 10:00:00 tt 3:06:08 yesterday` answered a landing today; `land 20:04:59 CET` answered 16:58:51 and `land 14:04:59 EST` 10:58:51 (right: 15:58:51 for both).
- The review findings in the first fix (a glued `tt3:06:08` read as 0:06:08, a pattern that could freeze Billy for seconds, and needless asks such as `maybe 2 waves`, `- 3 nukes` and `my time 3:06:08`) are in the fix log; players never saw them.

**Extra review**

After the first version of these notes (`1a0de79`), three more reviewers attacked the round 5 fixes: one read the code changes (19 findings), one wrote messages without reading the code (10), and one tried the times in other settings: other troops, HIS times, reminders, quoted answers (10). All 39 were reproduced and fixed in `3997c12`, with the right answer or with an ask. 16 were confidently wrong times live on `main`, 2 were mistakes of the round 5 fixes, and 21 were needless asks or wording. On the 5,582 sweep messages nothing got worse; 5 answers changed, all for the better. The hunt corpus now has 2,714 messages.

Changed: Billy now asks where `main` gave a confidently wrong time.

- Someone else's times. `billy my scouts land 15:58:51, then I send def tt 3:06:08` (`main`: send 12:52:43, the scouts' landing used as the def's; listed as still open before) asks "Is `15:58:51` when your scouts land, or when the troops you send must land?". `his chiefs land 19:04:59, chiefs take 2:00:00` (`main`: 17:04:59, HIS travel time used as yours) asks "Is `2:00:00` HIS travel time?". `land 19:04:59 tt 3:06:08, my def comes back in 1:00:00` (`main`: a follow-home at 16:58:51) asks "Whose troops come back in `1:00:00`?", and so does `my return 2:14:33`. A list with villages called `Return` and `Stay` (`main`: a follow-home at 19:56:34) asks "Which of these is HIS return time and which is YOUR travel time?". A quoted Billy answer with a new travel time (`> Troops needs to be sent at exactly: 15:58:51` then `and with tt 2:10:15?`; `main`: a landing at 18:09:06) gets "That looks like one of my answers. Give me the landing time and your travel time again".
- `billy 19:04:59 send 500 def tt 3:06:08` (`main`: "Troops land at exactly: 22:11:07") asks "Is `19:04:59` when you send, or when it must land?". With `land` in front it answers (below).
- A remark's duration, a reminder lead or a gap (`main`: one more send row each, such as 18:59:59 "get online"). `need 5 min to get online`, `i'm online for 2h` and `how long is 2:10:15 in minutes?` get "What is `5 min`? I only need the landing time and YOUR travel time(s) (H:MM:SS)". `remind me 0:05:00 before` gets "I can't set a reminder in the same message as the times. Ask me the times first, then react ⏰ to my answer or reply `billy remind me 5 min before`", and so does `remind me 5 min before` (which got the seconds ask before). `0:01:00 apart` and `every 1:00:00` get "I can't add or take off seconds yet".
- Offsets, multipliers and dates the round 5 fixes missed (`main` answered 15:58:51 as if they weren't there): `land 19:04:59 - 1 earlier`, `+ 1 tick` and `+ 1 secound` get "I can't add or take off seconds yet"; `tt 03:06:08 x2`, `times 2` and `divided by 3` get "I don't add, take off or multiply times"; `op 05/12` and `op sat:` get "I plan every time within the next 23 hours, so I can't place `05/12`".
- List rows. A row with a misspelled unit (`C03 90 minuts`, `1 houre`; `main` left the row out) asks "I can't read `C03 90 minuts`: is there a time in it?". A corrected row (`no wait B07 2:10:15`, or `B07 2:10:15 no wait B07 2:10:16` on one line; `main` kept the old row too) asks "I see a correction next to `2:10:16`, and I can't tell which rows count". A nuke and a building in one message (`my tt 3:06:08, wall bt 1:00:00`; `main` worded the nuke's send as a build time) asks "Is `1:00:00` a build time? I can't mix troops and buildings in one answer: ask me the troops and the building in two messages". `v2:30h` asks where the name ends.

Fixed:

- `billy land 19:04:59 v2:45m` answered 19:02:14 on `main` (the 2 dropped and 45 read as seconds): now 18:19:59 (v2, 45 min). `land 19:04:59, A12:45m, B07:30m` gives A12 18:19:59 and B07 18:34:59 (`main`: 18:52:14 "A" and 18:57:29 "B").
- `B07 2:10:15 in the same second` was labelled "same" and `A12 3:06:08 (20 cats)` "A12 20 cats": now `B07` and `A12`.
- Never live (mistakes of the round 5 fixes): `tt2:30h` answered 13:04:59 the day before (30 hours); now 16:34:59, as on `main`. `finish 19:04:59 bt1:20h` answered a troop send at 23:04:59 the day before; now "Start building at exactly: 17:44:59". Some 1,800-character messages took up to 88 ms (up to 70 ms on `main`); now under 40 ms.
- Needless asks from the round 5 fixes, now answered: `land 19:04:59 (nuke + chiefs), tt 3:06:08`, `def+hero`, `3x speed` and Travian's copied coordinates (with their hidden direction marks and `−` minus) give 15:58:51; `4 waves` next to `2h and 30m`, `travel 2h 30m, 4 waves` and `2 hrs. 30 mins pls` give 16:34:59 (`main` split the last one into a wrong two-row list, 17:04:59 and 18:34:59); `my travel 7:29 hf` in the follow-home gives 16:42:42; `palace finish 19:04:59, bt 1:20:00, 1 level` starts at 17:44:59; `tts 1. 3:06:08 2. 2:10:15`, the rows `DT_1`/`DT_2` and the villages `West`/`East` give their lists.
- Phrasings `main` asked about too, now answered: `nuke 19:04:59, chiefs 19:04:59, tt 2:14:33` (the same second twice), `Land - 19:04:59 Travel - 2:14:33`, `wave lands 19:04:59 send time for 2:14:33?`, `land 19:04:59 tt 2:14:33 send 300 praets` and `defend 19:04:59 tt 2:14:33` give 16:50:26; `if i send 15:58:51 with tt 3:06:08 when it lands` lands at 19:04:59; `land 19:04:59 send 500 def tt 3:06:08` gives 15:58:51; `chief train lands 19:04:59, I have def at 3:06:08 and 2:14:33 and 0:33:33` gives the list 15:58:51, 16:50:26, 18:31:26; glued unit times are read (`tt2h30m` and `travel2h30` 16:34:59, `tt3h6m8s` 15:58:51, `bt2h30m` start building at 16:34:59).
- Wording: a village called `ww` no longer turns a send list into build wording ("everything finishes at", "build time"); `tt 3:06:08 or 3:06:10 with hero` gets "I see `3:06:08 or 3:06:10`, and I can't tell which time counts" (was "Is `3:06:08 or 3` exact?"); `land 19:04:59 tt ?` gets "I need the travel time too".

Kept on purpose: misspelled hours words after H:MM (`3:06 hod`) still ask; list labels stay short, and words after a row's time without `in`, `at` or brackets stay in the label (see below); `tt 2:14:33 back in 20 min` still gets the follow-home ask; `troops back in 1:00:00` with no owner is still a follow-home; `bt12:00:00` asks like `tt13:06:08`.

**Still open now**

- With travel of 23 h or more written as H:MM:SS (`travel 30:00:00`), the send shows as already passed and no ⏰ is offered (rare on 3x; the bold send clock is right). A travel time with days in it (`1d 2h 30m`) gets an ask.
- Billy still can't add or take off seconds, add up times or build levels, convert between server speeds, or plan a time more than 23 hours away. Since hunt round 5 he asks for the exact times in all of these cases instead of leaving the extra out.
- Hunt round 5 traded a few answers for asks. Row numbers written as `1:`, `1 -`, `1 3:06:08`, `No. 1` or `A 12` ask (write `1)`, `1.`, `#1` or `v1`), and so do an emoticon like `8)` right after a time, `tomorrow` or `in 2 days` in a remark (`see you tomorrow`, unless the time is tomorrow anyway), `tt 3:06:08 for them` (is it HIS travel time?), two-digit decimal hours (`2.25h`), a misspelled hours word after H:MM (`3:06 hod`) and a troop time and a build time in one message. As on main, a keyword glued to a time with two-digit hours (`tt13:06:08`, `bt12:00:00`) asks which time it is: put a space after the keyword.
- `billy land 19:04:59 tt 3:06:08, troops back in 1:00:00` (no "his" or "my") is read as a follow-home on HIS troops, as before, and `land 19:04:59 tt 2:14:33 back in 20 min` gets the follow-home ask for three times. With `my troops` or `my def` Billy asks whose troops they are.
- List labels stay short: `my off vill` shows as `off`, `Village 2` as `2`, `New Village` as `New`, `from 12|34` as `12`, and a village called `Follow` as `#1`. A remark after a row's time is left out of the label when it is in brackets or starts with a word like `in`, `at` or `for` (`(20 cats)`, `in the same second`); other words stay in it (`B07 2:10:15 same second` shows as `B07 same second`, `Bob 3:06:08 - 2 nukes` as `Bob 2 nukes`). The times are right.
- `billy land 19:04:59 (in 2h 10m) travel 1h 5m` still answers 17:59:59, also when 19:04:59 is not 2 h 10 min away: a countdown in brackets right after the landing is taken as saying the same thing.
- When Discord takes more than 15 s to confirm a reminder message, Billy sends it again, so it can show up twice.
- Asking for a reminder in the same message as the timing question doesn't work: with a lead (`remind me 5 min before`) Billy says so and asks you to react ⏰ to his answer or reply `billy remind me 5 min before` instead.
- For op threads, Billy's role needs "Send Messages in Threads"; without it his answers and reminders there fail.
- The catch-up reads back at most 30 minutes (500 messages per channel). After a longer outage, older questions aren't answered: ask again.
- An update restarts Billy: for about 10 to 20 seconds he doesn't answer, and answers to questions from that gap come late (marked as late).
- If an automatic deploy fails and its rollback fails too, Billy is down and can't say so. Only the optional `DEPLOY_WEBHOOK_URL` (and `HEALTHCHECK_URL`) tell anyone.
- The AI has been live since 2026-12-04 and the group finds it a big improvement, but it hasn't been measured yet: `tools/ai_eval.py` hasn't been run, and the tests use stand-ins. Try `python3 tools/ai_eval.py` first: it says what a run would cost and sends nothing without `--yes`.
- With the AI on, a timing answer waits for it. How long that usually takes hasn't been measured yet; if the API hangs, it is up to 2 minutes with Sonnet reading first (and up to 4 more when Opus is asked for a second opinion) before Billy answers. `billy ai off` before an op avoids that.
- Questions about the past only read channels that everyone in the asking channel can see. Billy can't list the members, so he works it out from the permissions, and anything unsure counts as no: a channel can be left out that everyone could in fact see. The footer says how many; ask in the channel it is about.
- Private threads are never read, and archived threads only up to 50 per channel. Reading goes back at most 7 days and stops at 1,500 messages in one channel, 4,000 messages (350,000 characters) in all, or after 60 s; the footer then says "(older ones didn't fit)", or "couldn't read #x" for a channel it got nothing from.
- An AI reply with a time that isn't in the chat is never posted, even when the time is right (for example `19:04` from the chat written as `19:04:00`): chat falls back to the small talk, a question about the past gets "I couldn't answer that safely".
- Whether a chat message is a question about the past is the AI's call. One it misses gets a normal chat answer, which only sees the last 30 minutes.

Fix log: [26 entries](docs/FIXLOG.md#h5).

### Optional AI: a second reader for timing messages, chat, and questions about the past (2026-12-04)

Commits: `2305675` (round 1), `8d34941` (its review fixes), `893f6af` (round 2), `dd5900c` (its review fixes), and `ef5e4bd` with this section. It was built in two rounds: first the AI check of timing messages, the rescue of asks and AI chat, then the three models and questions about the past. After each round, reviewers tried to break it (round 1: 14 findings, two of them reported twice; round 2: 10 findings, all reproduced), and all of them were fixed before the merge. The tests use stand-ins for the AI: nothing has been tried against the real Anthropic API yet.

The rule behind all of it: the AI never works out a time. In a timing message it only says which time is which (landing, send, travel). Billy's own exact maths computes every time, as before, his rules cross-check the AI, and when they disagree Billy asks.

**Added**

- Optional AI, on the group's own Anthropic API key. Without a key, switched off, over budget, or when a call fails, Billy answers exactly as he did without it.
- A second reader for timing messages. When Billy's rules are sure, an AI model reads the message too and says which time is which.
  - It agrees, or gives no usable answer: Billy posts his rules' answer, as before.
  - It reads it differently, or isn't sure: a different model reads it on its own. If that one agrees with the rules (or gives no usable answer), the rules' answer stands.
  - Still no agreement: Billy asks "🤔 I can read this two ways:", with each reading in words, using only your own times (nothing computed, nothing bold, no ⏰), and how to write it clearly. Edit your message and he answers.
  - An answer that waited for the AI is worked out again the moment it's posted, so the countdown and ⏰ are right even when the AI took a minute.
- Some of Billy's asks can now be answered. When the rules ask only which time is which ("Is `19:04:59` when you send, or when it must land?"), two different models read the message, each on its own. Billy answers only when both give every time the same role, the landing or send time looks like a clock and no travel time does, and his rules, reading the message again with those roles, find nothing else to ask. The names in a list always come from the rules, never from a model. The answer ends with "-# 🤖 My rules weren't sure, so I had two AI models read it. They agree, but check the times above." Asks about something missing or unclear (no seconds, a countdown, HIS travel or send time, "a second after") never go to the AI.
- AI chat. A message with no times and no command (`billy how do I scout safely?`) gets an AI answer in Billy's style instead of the canned small talk. It sees the channel's last 10 messages from the last 30 minutes. It never works out send times (it gives you the Billy command instead) and never pings. A reply that looks like one of Billy's timing answers, or has a time with seconds that isn't in the chat, is never posted: the old small talk answers instead. Each player gets 20 AI chat calls per 10 minutes (a question handed to Opus uses two), then the old small talk.
- Questions about the past: `billy what did we decide yesterday?`, `billy recap this week`. The AI decides how far back the question needs (at most 7 days), Billy reads the channels, and the AI answers from that log alone, saying who said it, where and when.
  - Billy reads text channels, voice-channel chats, threads and forum posts (also public ones archived in that time, up to 50 per channel), never private threads. Only channels that both Billy and you can read, and that everyone who can see the channel you asked in can see too, so nothing said in a channel reaches people who can't see it.
  - The footer says what was read: "-# 📜 Read 212 messages in 4 channels since Tue 14:02 • Opus 5.5", plus "(older ones didn't fit)", "couldn't read #x" or "left out 2 channels not everyone here can see" when that happened.
  - Limits: 10 questions per player per hour; at most 1,500 messages per channel and 4,000 messages (350,000 characters) in all, the newest kept; reading stops after 60 s and uses what it has. The answer and its footer fit in one message.
  - Asked in a DM, Billy says he can only read the server's channels when asked there. When he finds no messages, he says so without asking the AI. When the answer would cost more than the budget left, he says what it would cost. When reading fails, he says why; never small talk.
- Three models: Haiku 5.5 (fastest and cheapest), Sonnet 5.5 (the everyday default) and Opus 5.5 (the strongest, slower, costs more).
  - Timing messages: the default (or the model you named) reads first, and the second opinion is Opus (Sonnet when Opus read first).
  - Chat: the default answers and hands hard questions (strategy, multi-step reasoning, long explanations) to Opus. Questions about the past: Opus, or the model you named.
  - `billy ai model` shows the default and the choices. `billy ai model opus` changes it for everyone (in a server channel; this also works before there is a key).
  - For one message, start it with the model's name: `billy opus plan our hammer`, `billy haiku: hi`. `billy think hard ...` means Opus. In chat, a model named this way answers itself (no handing over). Only the first word counts, so a village called Opus later in the message is just a name.
- `billy ai`: on, off or paused, the three models and what each is for, and this month's and today's cost and calls, split by model. `billy ai off` switches it off for everyone (rules only, and the old small talk), `billy ai on` back on.
- `billy status` has an AI line, for example "🤖 AI: on • Sonnet 5.5 (default), Opus 5.5 for hard ones and history • this month $1.20 of $100 • today 14 calls". It also says not set up, off or paused (always with the default model), and warns when the last call failed in the last hour.
- A budget: $20 a day and $100 a month by default (days and months in UTC; `BILLY_AI_DAILY_USD` and `BILLY_AI_MONTHLY_USD` change it). Every call is recorded with its model, tokens and cost (kept 90 days). Calls running at the same moment count at their most expensive until their real cost is in, so they can't all slip past the limit. When the budget is used up, the AI pauses until the next day or month, and Billy uses his rules.
- "Billy is typing..." while the AI reads.
- `tools/ai_eval.py` (for the owner; it costs money): runs hunt-corpus timing messages through the real AI and shows what changes against the rules alone, and what it cost. Without `--yes` it only says what a run would cost. `--max-usd` caps the spend (default $5), `--model` picks the first reader (default sonnet).

**Changed**

- A message that starts with `haiku`, `sonnet`, `opus` or `think hard` has that word taken off before Billy reads it, also without AI: `billy opus land 19:04:59, travel 3:06:08` gets the usual answer. In a send list where the word could also be the first village (`billy Opus 0:31:37 Suedi 0:23:05 nuke lands 23:50:01`), Billy asks which it is instead of answering.
- With the AI on, edits of timing and chat messages are read with the AI too. After a restart, the catch-up first applies edits (rules only) and syncs ⏰, then lets the held reminders go, and only then answers the missed questions, with the AI.
- Auto-deploy also waits while Billy is waiting for the AI on a message ("Billy is answering a message (since …)"). A note older than 10 minutes doesn't hold it up.
- The deploy and the tests on GitHub also check that the AI library (`anthropic`) imports, so a broken install isn't deployed. It is in requirements.txt, so the next deploy installs it.
- The database gets a table of AI calls and their cost (migration 5), and three new settings: the AI switch, the default model, and the note that Billy is waiting for the AI.
- Help: an AI line replaces the old "Also: ... chat" line, and a few lines are shorter, so help still fits in one message.

**Fixed**

- A travel time with units followed by a comma or full stop lost its minutes: `billy land 19:04:59, travel 2h58, thanks` answered send 17:04:59 ("Travel: 2:00:00") instead of 16:06:59. `travel 2h 58` and `travel 2h58.5` did the same. This confidently wrong send time was live on `main`, since hunt round 4 taught Billy `2h30`. Now the minutes are read, and a number after the hours that can't be read exactly (`2h 58`, `2h58.5`) gets an ask instead of being dropped.
- More numbers right after a travel time with units were dropped, also live on `main`: `travel 2h30:` (a colon after the minutes) and `2h 30:`, `2h:30`, `2h.30`, `2h/30` were read as 2:00:00, `45m30` and `45 min 30` as 0:45:00, `30m5` as 0:30:00, `1h5m30` as 1:05:00. Now `2h30:` is read as 2:30:00, and the others get an ask for H:MM:SS. A number that is the next time or has its own unit (`2h30/1h45`, `2nd vill`) is left alone.
- The review findings fixed before the merge (a rescued send list could move a send time to another village, the AI could answer asks about a countdown or HIS times, a question about the past could show a channel to people who can't see it, and more) are in the fix log; players never saw them.

**Setup** (to switch the AI on)

- Done on 2026-12-04: the key is in /opt/billy/.env. After the deploy, check with `billy status` and `billy ai`.
- Create an API key in the Claude Console.
- On the VPS, put `ANTHROPIC_API_KEY=...` in /opt/billy/.env yourself (root-only, like the Discord token). Never paste the key in a chat.
- Restart Billy (`systemctl restart billy`), or let the next deploy restart him.
- Check with `billy status` and `billy ai`. If they say the key is set but the AI library failed to load: `/opt/billy/venv/bin/pip install -r /opt/billy/app/requirements.txt`, then restart.
- Optional, in the same file: `BILLY_AI_DAILY_USD=20` and `BILLY_AI_MONTHLY_USD=100` (dollars; these are the defaults).
- The costs in `billy ai` are Billy's own sums from the token counts and the list prices in billy/ai.py. The Claude Console shows the real bill.

**Known limitations at this point**

- With travel of 23 h or more, the send shows as already passed and no ⏰ is offered (rare on 3x; the bold send clock is right).
- `billy my scouts land 15:58:51, then I send def tt 3:06:08` still answers send 12:52:43 with the rules (a confidently wrong timing answer; an unlikely phrasing, confirmed in hunt rounds 2 to 4). The AI check may catch it; not tried yet.
- When Discord takes more than 15 s to confirm a reminder message, Billy sends it again, so it can show up twice.
- Asking for a reminder in the same message as the timing question doesn't work. Click ⏰ or reply to the answer instead.
- For op threads, Billy's role needs "Send Messages in Threads"; without it his answers and reminders there fail.
- The catch-up reads back at most 30 minutes (500 messages per channel). After a longer outage, older questions aren't answered: ask again.
- An update restarts Billy: for about 10 to 20 seconds he doesn't answer, and answers to questions from that gap come late (marked as late).
- If an automatic deploy fails and its rollback fails too, Billy is down and can't say so. Only the optional `DEPLOY_WEBHOOK_URL` (and `HEALTHCHECK_URL`) tell anyone.
- The AI has not been tried against the real API yet: there is no key on the server, and the tests use stand-ins. Try `python3 tools/ai_eval.py` first: it says what a run would cost and sends nothing without `--yes`.
- With the AI on, a timing answer waits for it. How long that usually takes isn't known yet (nothing has run against the real API); if the API hangs, it is up to 2 minutes with Sonnet reading first (and up to 4 more when Opus is asked for a second opinion) before Billy answers. `billy ai off` before an op avoids that.
- Questions about the past only read channels that everyone in the asking channel can see. Billy can't list the members, so he works it out from the permissions, and anything unsure counts as no: a channel can be left out that everyone could in fact see. The footer says how many; ask in the channel it is about.
- Private threads are never read, and archived threads only up to 50 per channel. Reading goes back at most 7 days and stops at 1,500 messages in one channel, 4,000 messages (350,000 characters) in all, or after 60 s; the footer then says "(older ones didn't fit)", or "couldn't read #x" for a channel it got nothing from.
- An AI reply with a time that isn't in the chat is never posted, even when the time is right (for example `19:04` from the chat written as `19:04:00`): chat falls back to the small talk, a question about the past gets "I couldn't answer that safely".
- Whether a chat message is a question about the past is the AI's call. One it misses gets a normal chat answer, which only sees the last 30 minutes.

Fix log: [23 entries](docs/FIXLOG.md#ai).

## Merged into `main` on 2026-12-04 (pull request #3)

Merge commit `e20298c`. The fix was deployed by hand from its branch on 2026-12-03 (`4d05be5`), before the merge.

### Fix: the first deploy by hand of auto-deploy failed (2026-12-03)

Commit: `4d05be5`.

**Fixed**

- A deploy by hand stopped with "find: Failed to restore initial working directory: /root: Permission denied" and
  rolled back (Billy kept running the previous version). The pre-deploy snapshot runs as the billy user, and over
  SSH the deploy starts in /root, which that user can't enter. `server-deploy.sh` and `backup.sh` now run from `/`.
  The deploy test now starts deploys from such a folder too. Fix log: [A-31](docs/FIXLOG.md#a).

## Merged into `main` on 2026-12-03 (pull request #2)

Merge commit `8af7482`. Auto-deploy is installed by one deploy by hand from `main` (`git pull`, then
`bash deploy/deploy.sh`), which also prints the deploy key to add on GitHub. From then on the VPS deploys every
merge into `main` by itself.

### Auto-deploy, restart catch-up and tests on GitHub (2026-12-03)

Commits: `cba89a1`, `cbead00`, auto-deploy `44655d6` to `c7fe232` (merged in `0f7cfbc`), restart catch-up `cab3163` to `1cef333` (merged in `e692660`), `3efe8d2`, and `6fe2a21` with this section. Each part was built, then two reviewers tried to break it (32 findings, 30 reproduced), and all of them were fixed before the merge. An update still restarts Billy, for about 10 to 20 seconds, but nothing is lost any more: questions, edits and ⏰ from that gap are handled once he is back.

**Added**

- Auto-deploy. Every minute the VPS asks GitHub for the newest commit on `main`, with a read-only deploy key, so GitHub gets no access to the server. A new commit is first tested on the server (the full test suite, as the billy user, in a venv of its own), then deployed at a quiet moment: no reminder due in the next 10 minutes and nobody talking to Billy in the last 3. It is the same deploy as `deploy.sh`: database snapshot, login check, rollback, and the snapshot restored if needed. A commit that fails its tests or doesn't start is never tried again; the next merge is. Pause it with `touch /opt/billy/autodeploy/pause`, resume with `rm` of that file.
- `billy updates here`: Billy says in that channel when he has been updated ("🚀 I've been updated to `abc1234`: …", with the commits), or that an update was skipped (its tests failed, or the code doesn't load) or didn't start (so he went back). No pings. `billy updates off` stops it, `billy updates` says where they go.
- If an automatic deploy fails and even the rollback fails, Billy is down and can't say so: an optional Discord webhook (`DEPLOY_WEBHOOK_URL=` in /opt/billy/.env) is told instead.
- `billy status` has an auto-deploy line: up to date, waiting for a quiet moment, installing, failed, paused, can't reach GitHub, or the deploy key to add (shown there, ready to copy). It warns when auto-deploy has stopped checking. A "↩️ Last (re)start" line says what the last catch-up did.
- Catch-up after every (re)start (a deploy, a crash, a lost connection). Billy reads the channels from shortly before he was last connected, at most 30 minutes back, and:
  - answers the questions he missed, with "(You asked at 14:02:11 while I was restarting.)" under an answer that is more than a minute late;
  - applies edits made meanwhile, also to older questions that still have a send or a reminder to come;
  - syncs ⏰: a ⏰ added while he was away sets reminders, and a ⏰ removed cancels the reminders it made, never the ones asked for by reply (both notes say "while I was restarting").
  - Nothing is answered twice.
- A late `remind me in 20 min` counts from when it was posted (or edited), and a late clock reminder keeps the day that was meant. A time that passed while Billy was away pings right away and says so.
- Reminders that came due while Billy was away wait for the catch-up (at most 60 s), so an edit or a ⏰ removal from the gap is applied first.
- Tests on GitHub (`.github/workflows/tests.yml`). Every push runs, on Python 3.12 like the VPS:
  - the tests, with the hunt corpus;
  - pyflakes;
  - the import check;
  - shellcheck;
  - the deploy test.

  A pull request shows the result.

**Changed**

- `deploy.sh` sends only a small bootstrap. The server side is now `deploy/server-deploy.sh`, used by deploys by hand and by auto-deploy alike.
  - Only one deploy runs at a time (a lock). The upload is checked before the deploy waits for the lock.
  - Exit codes say what happened: 0 deployed, 1 rolled back, 2 rollback failed, 3 refused, 4 not deployed (nothing touched).
- Auto-deploy doesn't override a deploy by hand: the commit that was on `main` before it isn't deployed over it, only the next one. A deploy by hand that fails doesn't hold `main` back.
- A reminder more than 10 minutes overdue (Billy was down) no longer blocks deploys, so a broken Billy can't block his own fix.
- An unexpected failure after Billy was stopped (for example a full disk while taking the snapshot) restarts the old code or rolls back, instead of leaving him down.
- The database gets a small settings table (migration 4): the updates channel, the last deploy announced, and Billy's "last connected" mark.

**Fixed**

- Questions asked while Billy was restarting were never answered, and edits made then were not applied.
- ⏰ reactions added or removed while Billy was offline were ignored.
- The review findings fixed before the merge (a deploy cut off halfway, the ⏰ sync and live edits racing the catch-up, and more) are in the fix log; players never saw them.

**Known limitations at this point**

- With travel of 23 h or more, the send shows as already passed and no ⏰ is offered (rare on 3x; the bold send clock is right).
- `billy my scouts land 15:58:51, then I send def tt 3:06:08` still answers send 12:52:43 (the only known confidently wrong timing answer; an unlikely phrasing, confirmed in hunt rounds 2 to 4).
- When Discord takes more than 15 s to confirm a reminder message, Billy sends it again, so it can show up twice.
- Asking for a reminder in the same message as the timing question doesn't work. Click ⏰ or reply to the answer instead.
- For op threads, Billy's role needs "Send Messages in Threads"; without it his answers and reminders there fail.
- The catch-up reads back at most 30 minutes (500 messages per channel). After a longer outage, older questions aren't answered: ask again.
- An update restarts Billy: for about 10 to 20 seconds he doesn't answer, and answers to questions from that gap come late (marked as late).
- If an automatic deploy fails and its rollback fails too, Billy is down and can't say so. Only the optional `DEPLOY_WEBHOOK_URL` (and `HEALTHCHECK_URL`) tell anyone.

Fix log: [31 entries](docs/FIXLOG.md#a).

## Merged into `main` on 2026-12-03 (pull request #1)

Everything after the first version. The VPS runs it from the next deploy from `main`.

### Follow-up fixes and the change logs (2026-12-02)

Commits: `dbc245a`. Writing this changelog and the fix log meant re-checking every known limitation against the code. Three were small enough to fix straight away.

**Added**

- This changelog (CHANGELOG.md) and the fix log (docs/FIXLOG.md), which explains every confirmed bug fixed so far: what players saw, why, what Billy does now, and the test that keeps it fixed.

**Fixed**

- Glued filler words (`billy send at approxapproxapprox... x 19:04:59 3:06:08`) could freeze Billy: about 22 repeats took a second, about 30 would take minutes. Now 290 repeats take 12 ms.
- Removing your ⏰ also cancelled the reminders you had asked for a teammate by reply (`billy remind @Bo 5 min before`), and Bo wasn't told. Now only your own reminders are cancelled, and Billy says which teammate reminders stay.
- A teammate named in a send list who reacted ⏰ was also pinged for the author's villages (the rows without a mention). Now they get only their own rows.

**Known limitations at this point**

- With travel of 23 h or more, the send shows as already passed and no ⏰ is offered (rare on 3x; the bold send clock is right).
- `billy my scouts land 15:58:51, then I send def tt 3:06:08` still answers send 12:52:43 (the only known confidently wrong timing answer; an unlikely phrasing, confirmed in hunt rounds 2 to 4).
- ⏰ reactions added or removed while Billy is offline (for example during a deploy) are not picked up afterwards. Remove the ⏰ and add it again once Billy is back.
- When Discord takes more than 15 s to confirm a reminder message, Billy sends it again, so it can show up twice.
- Asking for a reminder in the same message as the timing question doesn't work. Click ⏰ or reply to the answer instead.
- For op threads, Billy's role needs "Send Messages in Threads"; without it his answers and reminders there fail.

Fix log: [3 entries](docs/FIXLOG.md#f).

### Review fixes (2026-12-02)

Commits: `5a27165`. A second review of the reliability batch looked at four areas: the Discord side, the time maths, deploys and regressions. It confirmed 38 problems, and this commit fixes all of them except one (travel times of 23 h or more). The other known limitations below turned up while the fixes were checked. Most of the fixes matter during an op. ⏰ reminders now belong to each player, and they survive edits and other players removing their ⏰. Edits work after a restart. Reminder delivery copes with a slow or failing Discord. A deploy that rolls back also undoes any database change.

**Added**

- Everyone who reacts ⏰ or replies `billy remind me 5 min before` gets their own full set of send reminders. Removing your ⏰ cancels only the reminders you asked for.
- When someone edits the question behind a send plan, everyone's plan reminders (from ⏰ and from replies) move to the new times. If their reminders changed, the players who asked (other than the editor) get a new message that pings them. If the edit leaves nothing to send, Billy removes its ⏰ and tells them.
- Reminders keep each row's name ("nuke", "A12", or "#1" for a row without a name). Sends in the same second say their order, e.g. "send nuke at 12:30:00 (1st of 2 in this second)".
- More ways to ask for reminders when replying to a send list: `billy remind me 5 min b4`, `billy set a reminder 5 min before`, `billy remind me 5 min before each send pls`, `billy remind me one minute before`.
- `billy status` says "reconnecting to Discord" while the connection is down.

**Changed**

- Two people reminded of the same send at the same moment get one line that pings both.
- Reminder confirmations and `billy reminders` say "(5 min before **19:04:59**)" instead of "(send at …)". Build plans say "before the start" or "each start".
- A reminder for a time that passed less than an hour ago asks "did you mean tomorrow?" (or today, just after midnight). This now also covers "tonight", "2 min before X" and "10 min after X".
- "sent at X" in the past tense means the last X, so the landing countdown is right for troops sent many hours ago.
- The "I need the landing time" question suggests a command built from your travel or build time. Follow-home questions get the follow-home form.
- Replying `billy remind them` or `billy remind all` to a send list asks who to remind.
- Answers in DMs no longer offer ⏰, because reminders can't work there.
- If you already have reminders on an answer, reacting ⏰ says so and keeps your lead time.

**Fixed**

- Removing your ⏰ could cancel a mentioned teammate's reminder for their own send.
- Editing a send question silently cancelled everyone's ⏰ reminders and reply reminders.
- Replying "remind @Bo 5 min before" could cancel your own reminders.
- A follow-home question asked after his hit gave a countdown a day too long, and a ⏰ reminder would have fired a day late. The bold send time was right.
- "remind me 10 min after 23:55:00" asked just after midnight was set 24 h late.
- Edits were ignored after any restart, deploy or Discord re-login. An edit made while Billy was still answering gave two answers.
- Reminders for @mention rows lost their troop and village words, so "nuke" and "chiefs" became two identical pings.
- Reminder delivery: a slow Discord could hold a reminder for minutes, a failing second message re-sent the first one, and reminders overdue after an outage got only one try.
- "Something went wrong" when a question arrived while the Discord connection was closing or reopening.
- Clock-change nights: Billy asked "doesn't exist / happens twice" when it didn't need to, and on those Sundays reminders for 01:xx could not be set all day.
- `billy help me` and `billy ping :)` work again.
- Clicking Billy's ⏰ after an edit had removed the plan did nothing.

**Removed**

- The "already set by someone else" skip when a second player reacts ⏰. Each player now gets their own set.
- The "Ask me again after 02:00 that night" advice in clock-change questions. For reminders, Billy now suggests a time from now instead, like `in 2h 30m`.

**Server, deploy and health**

- Each deploy stops Billy and saves the database to /opt/billy/backups/predeploy-<time>-<rev>.db (the newest 10 are kept), then copies exactly that file to backups/ on the PC. `bash deploy/fetch-backup.sh` fetches the newest backup of either kind.
- If a deploy rolls back after the new code changed the database, it puts the saved copy back. If even the old version doesn't start, the deploy says "ROLLBACK FAILED TOO" instead of "Rolled back".
- A deploy refuses to run while a reminder is due within 5 minutes. `FORCE=1 bash deploy/deploy.sh` deploys anyway.
- The server side of a deploy keeps going if the SSH connection drops. It shows progress while it waits and logs to /opt/billy/deploy.log.
- The login check reads the whole log, so it can no longer miss "Logged in as" and roll back a working Billy.
- The nightly backup script lives in /opt/billy/bin, outside the app folder, so a rollback can't break it.
- `bash deploy/test-deploy.sh` tests the server side of deploy.sh without a server. Run it after changing deploy.sh.
- The healthchecks.io heartbeat only pings while Billy is really connected to Discord.
- `billy status` no longer pauses Billy for up to 2 s to check the clock sync. That check now runs in the background.
- A reminder send gives up after 15 s and is retried. A long Discord rate limit no longer holds a reminder back.
- Database migration 3 adds plan subscriptions, saved answers and retry bookkeeping. Once a day Billy deletes answers older than 30 days and plans older than 8 days with nothing left to remind.
- The tests use a frozen clock, so deploys work at night. Before, they failed between about 23:30 and 01:00 London time.

**Known limitations at this point**

- With travel of 23 h or more, Billy still places the landing within the next 23 h. The send then shows as already passed and no ⏰ is offered. For example, `billy land 20:00:00 travel 30:00:00` asked at 15:46 says "that was 25 h 46 min ago". This is rare on a 3x server, and the bold send clock is still right.
- Removing your ⏰ also cancels the reminders you set for a teammate by reply (e.g. `billy remind @Bo 5 min before`), and the teammate is not pinged about it. (Fixed in dbc245a.)
- When a mentioned player reacts ⏰ on a send list, they also get reminders for the rows without a mention (the author's villages). (Fixed in dbc245a.)
- When Discord takes more than 15 s to confirm a reminder message, Billy sends it again. If the first one did get through, that reminder shows up twice.
- ⏰ reactions added or removed while Billy is offline (for example during a deploy) are not picked up afterwards. Remove the ⏰ and add it again once Billy is back.
- If Billy can't post its answer at all (for example in a thread while its role lacks "Send Messages in Threads"), a reminder in that message is still set but nobody sees a confirmation. It is announced as failed in another channel when it comes due.

Fix log: [33 entries](docs/FIXLOG.md#r2).

### Reliability batch and send-time reminders (2026-12-02)

Commits: `1d86ea3`. This commit acted on a four-area review of Billy (ops, timing, security, product). It fixed most of the confirmed bugs: lost reminders, send times an hour off on clock-change nights, chiefs listed before the nuke, a message that could freeze Billy, and accidental pings. It also added ⏰ send-time reminders, countdowns, answers that follow your edits, health checks, safer deploys and daily database backups.

**Added**

- ⏰ send-time reminders: Billy puts a ⏰ on every answer with a send still to come (send time, send list, build start, follow-home). Click it and he reminds you 2 min before each send, with the exact send second. Remove your ⏰ to cancel your reminders.
- When you click ⏰ on a list, rows labelled with an @mention remind that player instead of you: `billy land 23:50:01 Suedi 0:31:37, @Kvis 0:20:00`.
- Reply to Billy's answer with `billy remind me 5 min before` (also `30 sec before`, `1h before`) to pick a different lead time.
- Answers say how long until the send (`⏳ in 12 min 34 s`) or that it has passed (`⚠️ that was 1 min 9 s ago`). Send lists show when the first send is and how many rows have already passed.
- Edit your `billy` message and Billy edits his answer (`✏️ Updated for your edit`). Reminders made from the old version are cancelled.
- `billy remind me 2 min before 23:58:51 to send def` remembers the send time. The confirmation shows 23:58:51, and the reminder shows a countdown to it when it goes off.
- `billy remind @Kvis and me ...` includes you. Confirmations name everyone who will be pinged.
- `billy reminders` also lists reminders that could not be delivered in the last 24 h.
- `billy status`: version, uptime, pending and failed reminders, server time, whether the server clock is synced and whether the VPS needs a reboot.
- Send lists warn when rows share a second: send those top to bottom.

**Changed**

- Two rows from the same village keep their troop words (`nuke A12`, `chiefs A12`) instead of both showing `A12`.
- Billy's answers, lists and confirmations never ping anyone (mentions still show as names). Only a reminder going off, or the notice that it failed, pings, and only the people it is for (never roles or @everyone).
- `billy remind me 02:58:00` sent less than an hour after 02:58 asks "Did you mean tomorrow?" instead of quietly setting it for tomorrow.
- Reminders due at the same moment in one channel arrive as one message. A reminder 2 s or more late says how late.
- Reminder commands in DMs say they only work in the server's channels. `billy time` and timing questions still work in DMs.
- `billy cancel 3` says what it cancelled, for whom, and who set it.
- The two most common questions show the command with your own time and a gap to fill (`billy land 19:04:59 travel H:MM:SS`). The "can't add or take off seconds" question no longer suggests a nearby made-up time (`land 19:05:00`).
- Messages over 1,800 characters, and reminder text over 1,500, get a "too long" answer instead of being read.
- New help text: the ⏰ reminders, reminders before a send time, @mentions in lists, `billy status`, and a corrected tip (a travel time written `03:06:08` needs `travel` in front).

**Fixed**

- Send, landing and follow-home times that crossed the London clock change (last Sunday of March and October) were an hour off. Billy now counts real time and says when the change falls in between.
- A send list with the nuke and the chiefs in the same second listed the chiefs first (rows in the same second were sorted A to Z). Now they keep the order you wrote them.
- A reminder that failed to post (Discord hiccup, network blip, missing permission) was lost without a word. Now Billy retries it until 10 minutes after it was due (a missing permission fails at once), then posts it in another channel with its pings. A database error can no longer make him repost a reminder every second.
- `billy remind me 2 min before 03:00:30` sent at 02:59 was set for the next day. Billy now pings right away and says why.
- A reminder with about 20 durations in a row (`1 min 1 min 1 min ...`) froze Billy for seconds; longer ones for hours.
- `billy ping me in 20 min ...` answered "Pong!" and set nothing. `billy reminder list` answered "When?".
- `billy remind us ...` pinged only the person who asked. Now Billy asks you to @mention the people (also for `all`, `everyone`, `team`).
- `billy reminders` pinged everyone who had a reminder, and @mentions inside reminder text pinged people straight away.
- @mentions in a send list turned into `#1`, `#2`.
- `billy remind me to send def, eta 19:04:59` set the reminder for the landing time. Now Billy asks for the send time.
- A reminder longer than about 1,900 characters could never be delivered.
- `billy land 19:04:59 my travel 3:06:08 his travel 2:00:00` asked whether 3:06:08 was HIS travel time, instead of 2:00:00.

**Removed**

- The unused per-server clock-offset table in the database. Billy always uses London time.

**Server, deploy and health**

- Billy tells systemd every 20 s that he is alive. If he freezes for 60 s, systemd restarts him.
- Optional dead-man's switch: put `HEALTHCHECK_URL=https://hc-ping.com/<uuid>` in /opt/billy/.env. Billy pings it every 60 s while he is connected and his reminder loop runs, so healthchecks.io can alert a Discord channel when he stops.
- `bash deploy/deploy.sh` runs the tests first, installs and checks the new code before switching to it, and waits up to 45 s for Billy to log in. If he doesn't, it rolls back to the previous version by itself and says so. `billy status` shows the deployed version.
- The deploy's test run includes the hunt corpus (1,962 phrasings from the parser hunts): if any case gets worse, nothing is deployed.
- Daily database backup at 12:17 on the VPS clock (Berlin time, so 11:17 server time), 14 days kept in /opt/billy/backups. Each deploy also makes one and copies the newest to `backups/` on the PC; `bash deploy/fetch-backup.sh` does it on demand.
- The database upgrades itself when Billy starts (versioned schema), so a new feature doesn't break the reminders already stored.
- Logs are in London time, and every delivered reminder gets a log line saying how late it was.
- The database and backups are readable only by Billy, and the service runs in a tighter systemd sandbox.

**Known limitations at this point**

- Billy assumes the game server follows London summer time (time.is/London). That was only checked in December, when London time equals UTC. Compare the in-game clock with time.is/London once in summer.
- A message with "approx" glued together many times (`approxapproxapprox...`) still slows the timing parser, doubling with each repeat. Only deliberately odd text does this, and the watchdog restarts Billy after 60 s frozen. (Fixed in dbc245a.)
- Edits only updated answers Billy still had in memory. After a restart or reconnect, editing an older question got no new answer (fixed in 5a27165).
- ⏰ with several players: if a list row was labelled @Kvis and someone else clicked ⏰ first, Kvis's own ⏰ skipped that row ("already set by someone else"). When the first person removed their ⏰, Kvis's reminder for his own send was cancelled too. A reply `billy remind @Kvis 5 min before` also replaced your own ⏰ reminders (both fixed in 5a27165).
- A follow-home asked more than an hour after his hit was placed a day late: the send clock was right, but it said "⏳ in 25 h" and a ⏰ reminder would go off 24 h late. A past-tense `sent at 02:00:00` from more than 12 h ago got a countdown a day off (fixed in 5a27165).
- Reminder day choice still had gaps: after midnight, `billy remind me 10 min after 23:55:00` was set 24 h late, and on the clock-change Sundays any reminder for a 01:xx time (even `tomorrow 01:30:00`) got a clock-change question (fixed in 5a27165).
- A reminder that came due while Billy was down for more than 10 minutes got only one delivery try before it counted as failed. When many reminders due together had to be split over two messages, a failure on the second made Billy post the first again (fixed in 5a27165).
- A typed `billy remind me 2 min before 15:58:51 ...` goes off with a live countdown to 15:58:51 but doesn't print 15:58:51 itself. Only ⏰ reminders print the exact send second. Still open.
- Asking for a reminder in the same message as the timing question doesn't work: `billy land 19:04:59 travel 3:06:08, remind me 1 min before` gets the "can't add or take off seconds" question, and `... and remind me` sets nothing. Click ⏰ or reply to the answer instead. Still open.
- With a travel time of 23 hours or more, the send can show as already passed and no ⏰ is offered. Rare on 3x.
- Billy still accepts a reminder in a channel or thread where he can't post. It fails when it comes due and is reported in another channel. For op threads, give Billy's role "Send Messages in Threads". Still open.
- `billy wake up` still answers "Who should I remind?", and an impossible time like `19:64:59` gets "not a valid time of day" with no example. Still open.
- Messages sent during the few seconds of a restart or deploy are never answered (Discord doesn't replay them). Ask again.
- The SSH key for the VPS still has no passphrase. To-do for the admin: `ssh-keygen -p`, then use ssh-agent for deploys.
- There is no CI on GitHub. The tests run locally and inside deploy.sh only.

Fix log: [29 entries](docs/FIXLOG.md#r1).

### Parser hunt round 4 (2026-12-02)

Commits: `6fabb60`. Hunt round 4 was the last parser hunt. It used a fresh blind sample of 200 messages (0 wrong send times) and attacks on the round-3 rules, plus a re-run of the round-3 corpus and 90,000 random messages (0 crashes). It gave 40 confirmed misreads: 8 from natural messages (mostly send lists) and 32 from the attacks. 35 are fixed in 6fabb60, either with the right answer or with an ask. 5 are still open. Older hunt messages: 1,808 of 1,905 correct (1,803 after round 3).

**Added**

- Reminders can be set days ahead: `billy remind me in 2 days to check`.
- More buildings for build-start answers: sawmill, brickyard, clay pit, iron mine/foundry, grain mill, bakery, woodcutter, cropland, fields, horse drinking trough, hero's mansion.

**Changed**

- Billy asks for the exact landing second when the landing is "before/after/between" someone else's time (`billy def must land before the chiefs 19:05:00 tt 3:06:08`), or when an offset has no unit or is written as a delay (`minus 1`, `plus 1`, `hit +1`, `1 sec delay`, `next second`).
- `billy my troops get home 18:30:00, tt 0:40:00` now asks whose troops they are. Only HIS troops getting home counts as the landing.
- A countdown in brackets after the landing (`(2:14:33 away)`) or a stray `10 min` next to H:MM:SS travel times now gets an ask instead of an extra send row.
- Reminders with a weekday (`billy remind me monday at 08:00`) or `day after tomorrow` now ask you to write `tomorrow at 08:00` or `in 2 days`.
- If only the first row of a send list would get a label, no row gets one (#1, #2, ...).
- A building that "must be done before the attack X" gets a build-start answer and finishes at X, because buildings resolve before troops.

**Fixed**

- Follow-home: `billy 16:41:06 hit, 9:05 return, 7:29 my travel` and `billy 16:41:06 9:05 7:29 follow pls` now give the follow-home send (16:42:42). Before, they gave a send list landing at his hit.
- Follow-home no longer swaps his return and your travel with `when his troops get home` or `7:29 from A12, 9:05`.
- `4 more follow` inside a normal send list no longer turns it into a follow-home answer.
- Send times written as `sent the last wave 15:58:51`, `15:58:51 chiefs go` or `i sent them 17:30:45` now give the landing time. Before, the first two were read as the landing.
- Travel times with units: `billy lands 20:00:00 tt 2h30` gave 18:00:00 (the 30 was dropped), `tt 2 hours and 10 min` gave two rows and `tt 2,5h` got an ask. All three now read as one travel time.
- `billy need landing at 19:04:59 tt 3:06:08` and `need def landing for 19:04:59` now give the send time (15:58:51). Before, they gave a landing time (22:11:07), as if 19:04:59 were the send.
- List labels: numbered rows (`01. 0:30:00 // 02. 0:45:00`) no longer shift down a row. `from 3 vills`, `tts:` and `i have def in 3 villages:` no longer become row labels. `from my cap` gives "cap".
- Build answers: `build 2:00:00`, `takes 2:00:00 to build`, `wall must be done before the attack ...` and `sawmill finishes ...` now say "Start building at exactly:" instead of "Troops needs to be sent".
- These now get an answer instead of an ask: `tt: north 1:00:00, ...` and `travels: Lund 0:22:10, ...` headers, `needs 03:12:45 to get there`, `def for kvis 18:22:41`, and coordinates like `(-12|34)` after the landing time.
- `billy remind me 5 min before i have to send my def at 15:58:51` and `billy remind me 15:58:51-5min` used to go off at 15:58:51. They now go off 5 minutes before.

**Known limitations at this point**

- 5 of the 40 confirmed round-4 findings are not fixed by 6fabb60. Checked again on the current code, they still behave the same: (1) `my scouts land 15:58:51, then I send def tt 3:06:08` still says send at 12:52:43 (low realism, but a wrong time; the same message was also confirmed in rounds 2 and 3); (2) `billy remind me 5 min before 15:58:51 and again at 15:58:51` sets only the 15:53:51 reminder, and the second time stays in the reminder text; (3) `billy set a reminder for 15:58:51 to send def` asks because it 'looks like a landing time'; (4) `billy remind me in 2:30h to send` asks whether 2:30 means hours:minutes or minutes:seconds; (5) `billy land between his attack and the chiefs at 19:04:59, my travel 3:06:08` asks whether 19:04:59 is a send or a landing. Each is counted in the closest theme and named there as still open.
- Several findings were fixed by making Billy ask instead of answer: "minus 1", "land before the chiefs 19:05:00", "my troops get home 18:30:00", a countdown in brackets, a stray "brb 10 min", and weekdays in reminders. Billy still cannot add or remove seconds, and still cannot set a reminder for a weekday.
- `tt for A12 and B5 is 3:06:08 and 2:00:00` now shows #1/#2 instead of a wrong label. Billy still does not match the names to the times in that form.
- Hunting stopped after this round. The rule parser will always have a long tail of crafted phrasings it gets wrong.

Fix log: [12 entries](docs/FIXLOG.md#h4).

### Parser hunt round 3 (2026-12-02)

Commits: `d06ef56`. Third parser hunt. It had three parts: a blind sample of 152 natural messages written against the round-2 code (135 right, 15 asks), attacks on the round-2 rules, and a sweep over about 2,400 earlier hunt messages. The sweep caught two round-2 regressions. `billy 16:41:06 9:05 7:29 follow` had worked before round 2. `billy enemy eta - 19:04:59, my tt 3:06:08` had got an ask before round 2, then a wrong landing time. The hunt confirmed 79 misreads and this commit fixed 70 of them. Reminders were rebuilt on one way of reading durations. The sweep went from 1,709 to 1,803 correct out of 1,905.

**Added**

- Travel times written with units: `billy hit 16:16:16 travel 2h 10m 5s`, `billy landing 10:30:00 tt 90 min`, `billy sent 14:14:14 tt 2h 15m`.
- More landing words: "incomming", "inc", "target", "lnds". An attack word right before a time also marks the landing: `billy his attack 19:04:59, send def same second, tt 3:06:08`.
- Form-style messages: `billy Sent: 15:58:51 Travel: 3:06:08` and `billy sent: 18:00:00 / tt: 0:33:33 / when land` give the landing time. Billy asked before.
- Hitting his troops when they get home: `billy his troops get home 18:30:00, my tt 0:40:00` gives the send time 17:50:00. "when they get home" and "when they come back" mean follow-home.
- `billy def must be there when the nuke hits 19:04:59, tt 3:06:08` and `billy 19:04:59 tt 3:06:08 send at?` give the send time 15:58:51. Billy asked before.
- `billy remindme`, `billy set reminder`, `billy set a reminder` and `billy kindly remind me` start a reminder.

**Changed**

- Billy asks when a time looks like a countdown ("incoming in 1:23:45 h", "Arrival in 2:14:33 hrs.", "timer says 2:14:33") instead of using it.
- Billy asks when a landing comes with an offset ("1 sec behind", "(+1)", "1 hour before the nuke"). Before, it ignored the offset without saying so.
- Times written with dots (12.34.56) get "write `12:34:56`, not `12.34.56`". Before, they got small talk or the row was left out without a word.
- A short time without seconds next to full times ("online from 18:00") makes Billy ask what it is. Before, it was read as 18 minutes and added as a row.
- Billy asks for "send def on 19:04:59", "15:58:51 i go", "server time now 15:58:51", "3:06:08 is his travel, mine is 1:00:00" and "when it lands 15:58:51" instead of guessing.
- Billy asks when a send time is the enemy's: `billy enemy sent 15:58:51 tt 3:06:08, my tt 1:00:00` gets "Is `15:58:51` HIS send time?".
- A follow-home with two village-labelled times and no his/my (`billy follow the 19:04:59 attack: A12 3:06:08, B07 2:10:15`) asks which time is his return.
- Billy gives a build answer only when the times are about a building. "bt" or "build time" always means a build.

**Fixed**

- Two round-2 regressions: `billy 16:41:06 9:05 7:29 follow` works again. `billy enemy eta - 19:04:59, my tt 3:06:08` gives send 15:58:51. Round 2 had turned that one from an ask into a wrong landing time, 22:11:07.
- Many ways of saying "I sent at" were read as a landing time, so Billy gave a send time 3 h too early. Example: `billy def from A12 Left at 15:58:51, tt 3:06:08` gave 12:52:43; the right answer is lands 19:04:59.
- Landing times were read as send times, so Billy gave a landing time 3 h too late. `billy eta of 19:04:59 my tt 3:06:08` and `billy nuke 19:04:59 send def tt 3:06:08` gave lands 22:11:07 instead of send 15:58:51. The same happened with "need arrival", "when to hit" and "landing time for the nuke is".
- His send time was used as yours: `billy his attack is on its way 19:04:59 my tt 3:06:08` answered "Troops land at exactly: 22:11:07". Billy now asks.
- Follow-home: his return and your travel no longer get swapped. "my troops just got home", "follow-up chiefs" and a village called "Way Home" no longer start a follow-home.
- Countdowns and offsets were used as plain times. Example: `billy incoming in 1:23:45 h my def 0:45:12 away` gave send 00:38:33.
- "tt 2:30h" was read as 2 min 30 s. A village whose time was written as "1h 20m" or "3.06.08" was left out without a word.
- List labels: labels shifted by one row (village A12 got B07's time). Coordinates 12|-34 and 12|34 both showed as "12 34". Junk labels showed up ("asap", "2 vills A12"), and the "Off" label was lost.
- "he is upgrading wall, hit him 19:04:59" got a build answer. "start the palace at what time if it must finish 20:20:00?" got a troop answer.
- "remind me X before 15:58:51" went off at 15:58:51 itself when written as "a minute before", "2 min prior to", "5 min b4", "before my send at 15:58:51" or "at 15:58:51 minus 2 min". "1h 30m before" went off only 30 min early.
- Reminders took the wrong time from the message. "at 15:58:51 ... it lands in 3:06:08" was set for 3:06:08 from now. "in an hour and 10 min" and "in 1h 30" both fired after 1 h.
- Reminders on the wrong day: `billy remind me tomorrow at 08:30:00 ...` sent at 08:00 went off today at 08:30. "10 min after 07:55:00" sent at 08:00 went off 24 h late.

**Known limitations at this point**

- 9 of the 79 confirmed round-3 findings were not fully fixed by d06ef56. Round 4 (6fabb60) fixed 4 of them. `billy res done 20:20:00 takes 1:30:00` still got the troop headline here. `billy nuke 05:00:00 tt: 01 4:12:33, 02 3:01:10` and `billy def for kvis 18:22:41 tt 1:47:09` both still asked here. In `billy lands 16:00:00, i have def in 3 villages: ...` the label changed from "have 3 villages" to "def 3" here and was only cleaned up in round 4.
- Still open, and Billy asks (safe): `billy land between his attack and the chiefs at 19:04:59, my travel 3:06:08`, `billy def needed 19:04:59 tt 3:06:08`, `billy if i send 15:58:51 tt 3:06:08 when it lands`, and `billy if i send now with 1:00:00 travel when does it land` (Billy cannot use "now" as the send time).
- Still open and still WRONG: `billy my scouts land 15:58:51, then I send def tt 3:06:08` answers send 12:52:43, because Billy takes the scouts' landing as your landing. The right answer is that your def lands 19:04:59, or an ask. The hunt rated this phrasing unlikely (realism 2), but the answer is confidently wrong. It was confirmed in rounds 2, 3 and 4.
- This commit added two reminder bugs, and the reliability batch (1d86ea3) fixed both. (1) `billy remind me 2 min before 03:00:30` sent at 02:59 was set for 02:58:30 the next day, 24 h late. Before this commit it said "That moment has already passed". Since 1d86ea3 it pings right away. (2) The new duration pattern could freeze Billy. A reminder with 24 durations (12 times "1h 2m") took about 28 s to read, and longer ones took more. Before this commit, and since 1d86ea3, it is instant.
- Near misses that were still wrong at this commit, both fixed in round 4: `billy he hits 16:41:06 9:05 7:29 when his troops get home` still swapped the times (16:39:30 instead of 16:42:42), because the "his" in "his troops" counted as the owner of 7:29. `billy remind me 15:58:51-5min to send` was still set for 15:58:51.
- `billy lands 20:20:20, 0:30:00 from cap, 1h 20m from 02` got the right answer at d06ef56. From round 4 onwards Billy asks for "1h 20m" as H:MM:SS instead (safe, but an ask).

Fix log: [14 entries](docs/FIXLOG.md#h3).

### Parser hunt round 2 (2026-12-02)

Commits: `5f20514`, `e1776fb`. Round 2 of the parser hunt: about 1,600 test phrasings were run against the hardened parser and 79 misreads were confirmed (26 rated critical). Commit 5f20514 fixes most of them. Billy now asks about seconds offsets and countdowns, and he reads follow-home ownership, landing-time questions, send-list labels and more reminder wordings. The commit also brought two regressions, fixed in round 3. e1776fb adds the round-2 notes to CLAUDE.md.

**Added**

- Reminders before or after a clock time: `billy remind me 5 min before 15:58:51 to send def` pings at 15:53:51, and `2 min after 15:58:51` pings at 16:00:51.
- More ways to set a reminder: `billy ping me at 15:58:51 ...`, `alert me`, `notify me`, `could u remind me in 10 min`, `in an hour and a half`, `in 5m30s`.
- Follow-home understands `ret` for his return, and "his"/"mine" decide which time is which: `billy follow home: he hits 16:41:06, his travel 9:05, mine 7:29`.
- Send lists with one row per line work in more layouts: `3:06:08 - A12`, `- 3:06:08 A12`, `A12:2:10:15`.
- More ways to give a send time or ask for the landing: `billy landing time for 15:58:51 tt 3:06:08`, `give me the landing time`, `lands when?`, `15:58:51 + tt 3:06:08`, `15:58:51 attack sent`, `upgrade palace at 20:06:10, bt 0:13:50`.
- Everyday words no longer make Billy ask: reinf, enemy, arr, `attack comes`, `under attack`, `first wave`, `can u calc`, troop names, and form layouts like `Landing: 19:04:59 Travel: 3:06:08`. Walls and other buildings now get the "Start building at" headline.

**Changed**

- A seconds offset (`one sec after`, `19:04:59+1s`, `+1`, `1 sek after`, `1 sec early`) now makes Billy ask for the exact second. Before, he answered without the offset.
- A countdown next to your travel time (`in 2:14:33`, `2:14:33 left`) now makes Billy ask you to leave it out. Before, he treated it as one more village.
- Follow-home now starts only on `follow home` / `follow him` / `follow back`, a message that starts with `follow`, or a time labelled as his return. "before the chiefs follow" and "im going home now" no longer switch it on.
- Text that looks like a time but isn't one (e.g. `12:2:10`) now makes Billy ask. Before, he dropped that row without saying so.
- `billy remind me in 1h 30` now asks "30 what?". Before, he set the reminder for 1 hour.

**Fixed**

- You gave your send time and wanted the landing, but Billy answered "send at 12:52:43" instead of "lands 19:04:59" (`15:58:51 + tt 3:06:08`, `landing time for 15:58:51 tt 3:06:08`, a phone message with `Sent 15:58:51` on its own line).
- Landing times read as send times: `his eta is 19:04:59, my tt 3:06:08`, `19:04:59 when the nuke lands` and `send def against the attack at 19:04:59` got "Troops land at 22:11:07" instead of "send at 15:58:51".
- Follow-home send time wrong because his return and your travel were swapped (16:39:30 instead of 16:42:42).
- Send-list village names shifted one row down, a row like `A12:2:10:15` dropped without a word, and junk labels such as "when do they", "-" and "ret".
- Reminders at the wrong time: `5 min before 15:58:51` fired at 15:58:51, `an hour and a half` fired after 1 hour, and `in 10 min ... lands in 3:06:08` fired after 3 h 6 min.

**Known limitations at this point**

- Not fixed (1 critical): `my scouts land 15:58:51, then I send def tt 3:06:08` still gives "send at 12:52:43". The right answer is lands 19:04:59, or an ask. It was still wrong after this commit and is still wrong today. It is counted in the "Send time read as the landing time" theme.
- Not fixed (minor): `billy Kalle 13:37:00 tt 3:33:33` still asks whether 13:37:00 is the send or the landing time, both after this commit and today. It is counted in the "everyday words" theme.
- Partly fixed: `land 19:04:59 for A12 and B5, tt 3:06:08 and 2:00:00` no longer puts B5 on A12's row, but the rows show as #1/#2 instead of A12/B5 (still today).
- Seconds offsets and countdowns get an ask, not an answer. Billy can't add or take off seconds yet.
- `attack 19:04:59, tt 3:06:08, need def there when it lands` used to give a wrong landing time (22:11:07). After this commit Billy asks. The correct send time (15:58:51) only comes in round 3 (d06ef56).
- Two regressions came in with this commit and were fixed in round 3 (d06ef56). A bare trailing "follow" (`16:41:06 9:05 7:29 follow`) became a send list (16:32:01 / 16:33:37) instead of the follow-home send at 16:42:42. `enemy eta - 19:04:59, my tt 3:06:08` answered "Troops land at 22:11:07" instead of send at 15:58:51; before this commit it asked.
- "ping me" became a reminder only when the message had a clock time. `billy ping me in 20 min` still answered "Pong!" and set nothing until the reliability batch (1d86ea3).

Fix log: [15 entries](docs/FIXLOG.md#h2).

### Parser hunt round 1 (2026-12-01)

Commits: `4ad94b4`, `0f280d4`. Hunt round 1: four agents tried about 1,000 phrasings and found 140 messages Billy misread. 73 of them were rated critical, mostly confidently wrong send times. This commit made Billy ask when he is unsure instead of guessing, and taught him many new phrasings. Afterwards 120 of the 140 got the right answer, 19 got a question and 1 still got a confident answer where Billy should ask. It also added a tool that runs messages through Billy without Discord.

**Added**

- More ways to give a send time, answered with the landing: `billy def left 15:58:51 tt 3:06:08`, `went out`, `I clicked at`, `departure`, `15:58:51 was my send`, `billy 15:58:51 + 3:06:08`.
- Landing questions without "does/will": `billy 15:58:51 tt 3:06:08 eta?`, `arrival?`, `when lands?`, `billy palace 20:06:10 build time 0:13:50, when done`.
- A keyword written after a time now stays with that time instead of going to the next one: `billy 3:06:08 is the travel, 19:04:59 is the landing`, `0:13:50 build time, 20:20:00 finish`, `9:05 back`, `7:29 away`.
- List labels can come after the times, one per line or in brackets (`3:06:08 A12`, `3:06:08 (A12)`). Single letters like A, B, C work as village names.
- A colon right next to a time is fine: `billy land:19:04:59 tt:3:06:08`, `billy land 19:04:59: A12 3:06:08, B07 2:10:15`.
- More follow-home phrasings: `billy he lands 16:41:06, his way home takes 9:05, mine takes 7:29`, `he needs 9:05 to get back`.
- Send-time questions in more words: `billy send def for 19:04:59 tt 3:06:08`, `send time? 19:04:59 ...`, `when to leave to land 19:04:59 ...`, `when to start? 20:20:00 build time 1:30:00`.
- Reminders accept polite starts (`billy please remind me in 20 min to send`, `pls remind me ...`) and `billy remind me at 15:58:51: send def`.
- For the admin: `python3 tools/probe.py "billy land 19:04:59 tt 3:06:08"` shows what Billy would answer, without Discord (`--file msgs.txt --json` for many messages).

**Changed**

- Billy asks instead of guessing. A time with no keyword is only taken as the landing or send time when it looks like a clock and he understands every other word in the message. He also asks when the words before and after a time say different things.
- Billy asks when a landing or send time has no seconds (`land 19:05`), uses am/pm (`7:04:59 pm`) or has an offset (`1s after 19:04:59`). A countdown (`hit in 1:23:45`) counts as a travel time, so he asks for the real landing time.
- Any unlabelled time left over that looks like a clock (two-digit hours) now gets a question. Before, only times from 10:00:00 up did.
- Billy also asks when the landing looks like a travel time and the travel time looks like a clock (the two look swapped).
- Follow-home needs a real follow word now ("follow", "return", "back home", "way home", "get back"). "Back Door", "home vill", "follow-up chiefs" and "I'll be back" no longer start one.
- Follow-home asks when you give his home-arrival clock (`back home 16:50:11`) instead of his return travel time. Billy also asks when his travel time turns up in a send list.
- `billy help ...` and `billy ping ...` with times in them now get a timing answer, not the help text or Pong.
- `billy remind me in 1:30 ...` asks whether you mean 1 h 30 min or 1 min 30 s. A landing or travel time in a reminder is never used as the reminder time.

**Fixed**

- Send times given in other words ("def left", "went out", "I clicked at", "+") were read as landing times. `billy def left 15:58:51 tt 3:06:08` gave "sent at 12:52:43"; right: lands 19:04:59.
- `eta?`, `arrival?` and `when done` got a send or start time instead of the landing or finish time.
- Landing times next to send words (`send def at the 19:04:59 hit`, `when to leave to land 19:04:59`) were read as send times. Billy gave a landing time (22:11:07) instead of the send time (15:58:51).
- `need def 19:04:59 3:06:08` and `3:06:08 is the travel, 19:04:59 is the landing` swapped the landing and travel times (send time shown on the day before).
- A colon after a time (`land 19:04:59: A12 ...`, `sent at 15:58:51: A12 ...`) made Billy skip it and use a travel time in its place.
- Village names with "home", "back", "Hit" or "at A12" in them, and building names in troop messages ("his resi"), turned answers into follow-home or build answers, or swapped the times.
- Follow-home messages without "follow" (`he lands 16:41:06, his way home takes 9:05, mine takes 7:29`) got a send list instead of the follow-home send time (16:42:42).
- List labels written after the travel times slid one row down, so each village was shown with another village's send time.
- Am/pm, "1s after", countdowns and times without seconds were quietly misread instead of asked about.
- Big send lists (about 35 villages or more, depending on the names) got no answer at all. The reply was over Discord's 2,000-character limit and the error only showed in the log.
- `remind me to send def landing 19:04:59` set the reminder at the landing time. `remind me in 1:30` set it for 01:30 server time. `please remind me ...` set nothing.

**Known limitations at this point**

- `billy sent def for the 15:58:51 hit, tt 3:06:08` should get a question, because it is unclear what is wanted. Since this commit Billy reads 15:58:51 as the hit and answers with a send time of 12:52:43 (before, he answered a landing of 19:04:59). That is still true today; the corpus marks it as "answers when it should ask".
- `billy land 19:04:59, Land of Milk 3:06:08` still asks "more than one landing time", before and after this commit, and still today. The corpus accepts a question for this message.
- 11 findings were fixed with a question where a full answer was possible: `billy 9:58:51 lands in 3:06:08`, `billy running def to 19:04:59 3:06:08`, `billy rams running 19:04:59, A12 3:06:08`, the two position-guessed lists (`billy A12 03:06:08 B07 02:10:15 -> 09:04:59`, `billy travel 3:06:08 2:10:15 9:04:59`), `billy we meet at 20:00, land 19:04:59 tt 3:06:08` (Billy asks for seconds on the meeting time), `billy land 7:04:59 pm tt 3:06:08`, `billy land 1s after 19:04:59 tt 3:06:08`, `billy his tt 3:06:08, he lands 19:04:59, my tt 1:00:00` (right: 18:04:59), `billy he hits 16:41:06, back home 16:50:11, my travel 7:29` (right: 16:42:42) and "<@123456> sent me the attack: 19:04:59, my tt 3:06:08". All but the last still ask today; the last got the right send time (15:58:51) in hunt round 3 (d06ef56).
- `billy land 19:04:59, def from home 3:06:08 and from A12 2:10:00` got the right times here, but the second row was labelled "#2" instead of A12 until hunt round 2 (5f20514).

Fix log: [15 entries](docs/FIXLOG.md#h1).

### Forward timing (2026-12-01)

Commits: `dc27472`. Billy can now work forwards. Give him the time you send (or start building) and he tells you when it lands (or finishes). Before this, a send time you gave was read as the landing time, and Billy answered with a send time one travel time too early. When he can't tell which one you mean, he asks.

**Added**

- Landing times: give your send time and travel time and Billy says when the troops land. `billy sent at 15:58:51, travel 3:06:08` gives "🛬 Troops land at exactly: 19:04:59".
- Build finish times: `billy start building at 20:06:10, build time 0:13:50` gives "🛬 Building finishes at exactly: 20:20:00".
- Landing lists: one send time and several villages, e.g. `billy sent 23:30:00 Suedi 0:31:37, NotPooh 0:23:05`. Rows are sorted by landing and get "(the next day)" after midnight.
- Asking "when does it land?" makes the time you give the send time: `billy 15:58:51 3:06:08 when does it land?` gives the landing.
- `billy help` has a new "🛬 Landing time" section.

**Changed**

- Landing answers start with "🛬 Troops land at exactly:" (buildings: "🛬 Building finishes at exactly:") and show "Sent:" / "Started:". They can't be mistaken for a send time.
- `billy send at 19:04:59 travel 3:06:08` now means you send at 19:04:59, and Billy gives the landing (22:11:07). Before, he read 19:04:59 as the landing and gave a send time (15:58:51). To get a send time, write `billy land 19:04:59 tt 3:06:08`.
- Billy asks when he can't tell send from landing. A bare `billy send 19:04:59 3:06:08` gets "Is `19:04:59` when you send, or when it must land?". The same goes for present-tense `send def to A12 at 15:58:51` and for `start 20:06:10` with a building. Before, all of these were quietly read as the landing/finish time.
- Billy also asks when a message has both a send time and a landing time, more than one send time, or "when does it land?" next to a landing time. His questions about buildings now say "finish time or build time" instead of "landing time or travel time".
- A follow-home with "he sent at 16:41:06" now gets a question asking for his hit time, his return time and your travel time. Billy no longer treats that time as when he hits.

**Fixed**

- A send time you gave was read as the landing time. `billy I send at 15:58:51, travel 3:06:08, when does it land?` got "Troops needs to be sent at exactly: 12:52:43". The right answer is: lands 19:04:59.
- A build start time was read as the finish time. `billy start building at 20:06:10, build time 0:13:50` got "Start building at exactly: 19:52:20". The right answer is: finishes 20:20:00.

**Known limitations at this point**

- Many other ways of saying you already sent were still read as the landing time and got a wrong send time. Examples: `billy def left 15:58:51 tt 3:06:08` (got "Troops needs to be sent at exactly: 12:52:43" instead of lands 19:04:59), `billy troops went out 16:12:40, travel 2:05:19`, `billy departure 15:58:51 travel 3:06:08` and `billy 15:58:51 tt 3:06:08 eta?`. The adversarial hunt in the next commit (4ad94b4, parser hardening) found these, and that commit fixed them.
- This commit also broke some questions that ASK for a send time. Billy read the landing time in them as your send time and gave a wrong landing time. `billy when to leave to land 19:04:59 tt 3:06:08` and `billy send def on the 19:04:59 attack, tt 3:06:08` got "🛬 Troops land at exactly: 22:11:07" (right: send at 15:58:51). `billy when to start building to finish 20:20:00, build time 1:30:00` got "🛬 Building finishes at exactly: 21:50:00" (right: start at 18:50:00). The version before this commit answered all three correctly. 4ad94b4 fixed them; `billy when to hit 19:04:59 tt 3:06:08` was only fixed in hunt round 3 (d06ef56).
- A colon right after the send time hid it: `billy sent at 15:58:51: A12 3:06:08, B03 2:10:00` got "🛬 Troops land at exactly: 05:16:08 • Sent: 3:06:08", with a travel time taken as the send time. The previous version asked a question instead. Fixed in 4ad94b4.
- Some clear send-time questions now got a question back instead of an answer: `billy send def for 19:04:59 tt 3:06:08` and `billy send time? 19:04:59 tt 3:06:08` got "Is `19:04:59` when you send, or when it must land?". The previous version answered them correctly (send 15:58:51). 4ad94b4 fixed these two.
- A follow-home can't start from a send time. Billy asks for his hit time, his return time and your travel time.
- At this commit, landing times were plain clock maths. They didn't account for the London clock-change night. The reliability batch (1d86ea3) later moved all answers onto the real day.

Fix log: [3 entries](docs/FIXLOG.md#fw).

## First version (2026-12-01)

Commits: `686f9dd`, `9b33833`, `851f7fa`, `2fb23cc`, `79f76f0`, `3a83f0d`, `7a3768f`. The first version of Billy went live on the VPS on 2026-12-01. It works out exact send, build-start and follow-home times from free-text messages, does small talk, and sets reminders, all in Travian server time (London time).

**Added**

- Billy answers any message that starts with `billy` (any case). `billy ping` checks he is up. `billy` or `billy help` shows a guide with examples.
- Send times from plain text: `billy def must land 19:04:59, travel time 3:06:08` gives "Troops needs to be sent at exactly: **15:58:51**" with the landing and travel listed under it. `billy 19:04:59 3:06:08` works too, in either order.
- Send lists: one landing time, several villages. `billy land 23:50:01 Suedi 0:31:37, NotPooh 0:23:05, A12 0:20:00` gives one send time per village, earliest first, with the village names.
- Build start: `billy palace must finish 20:20:00, build time 0:13:50` says to start building at 20:06:10.
- Follow-home: `billy follow home: he hits 16:41:06, return 9:05, my travel 7:29` says his troops are home at 16:50:11 and you send at 16:42:42.
- A send that falls before midnight is marked "(the day before)". Travel times over 24 hours work (`billy land 12:00:00, takes 25:00:01` gives 10:59:59 the day before).
- Every send and start time is worked out two ways and checked forwards. If the checks disagree, or anything else breaks, Billy shows an error instead of a time. With `land` in front, a bad time is refused: `billy land 19:60:00 travel 3:06:08` gets "`19:60:00` is not a valid time of day", and a landing time without seconds gets "I need the landing (or finish) time, as HH:MM:SS".
- When a time could be a landing or a travel time (`billy 19:04:59 12:30:00`), Billy asks you to put `travel` or `land` in front of it. He does not guess.
- Small talk for messages without times: greetings, thanks, jokes, coin flip, dice, a magic 8-ball for yes/no questions (`billy should I attack?`) and more. Billy uses your Discord name.
- Reminders: `billy remind me in 20 minutes to send an attack` (also `1h 30m`, `90 seconds`, `half an hour`, `1.5 hours`), or at a server time: `billy remind me 13:30 to send next attack` (seconds optional). Up to 7 days ahead.
- Remind teammates: `billy remind @Kvis in 10 min to send chiefs`. `billy reminders` lists what is pending, `billy cancel 3` removes reminder #3.
- `billy time` shows the current server time. Reminders are saved, so a restart does not lose them. A reminder that came due while Billy was offline is posted when he is back, with a "late by" note.

**Changed**

- Server time is always London time (the same as https://time.is/London), summer time included, so clock-time reminders work with no setup. `billy server time is 19:12:05`, which set the clock by hand for a few minutes on 2026-12-01, now just says Billy always uses London time and shows the current server time.

**Fixed**

- Clock-time reminders no longer depend on a server clock set by hand. That clock would have been 1 hour wrong after the summer time change.
- `billy remind me 13:30 to send next attack` (no "at") now works. Billy used to ask "When?".

**Server, deploy and health**

- Billy went live on the VPS on 2026-12-01 as Billy#9778 in DREAM TEAM.
- Billy runs as the systemd service `billy` under its own `billy` user. He starts at boot, restarts 5 s after he stops, and can only write to /opt/billy/data. Logs: `journalctl -u billy -f`. Status: `systemctl status billy`.
- The bot token is read from /opt/billy/.env (DISCORD_TOKEN, root-only). Without it Billy will not start.
- `bash deploy/deploy.sh` (Git Bash on the PC) uploads the committed code, installs the Python packages, installs the service and restarts Billy. It refuses to run with uncommitted changes, keeps the previous version in /opt/billy/app.old, and does not start Billy if the token is missing.
- Reminders are kept in a SQLite database at /opt/billy/data/billy.db. It has no backup yet.

**Known limitations at this point**

- A message that gives a SEND time is read as a landing time. `billy I send at 15:58:51, travel 3:06:08` answered "Troops needs to be sent at exactly: 12:52:43" when the troops actually land at 19:04:59. Fixed in the next version (dc27472).
- The free-text reading is rule-based, and some wording gets a confident wrong time. Most of the 140 misreads the first hunt found were already in this version. Example: `billy def left 15:58:51 tt 3:06:08` gives send 12:52:43 because it takes 15:58:51 as the landing (fixed in 4ad94b4). The rest were fixed over the later hunt rounds.
- Without `land` in front, a landing time with no seconds, or an impossible one, is taken as a travel time. `billy 19:04 3:06:08` answered "Troops needs to be sent at exactly: 02:47:04" (landing 3:06:08, travel 19 min 4 s), and `billy 24:00:00 3:06:08` answered 03:06:08 the day before. Fixed later (4ad94b4): Billy asks.
- In a send list, rows that leave in the same second are sorted by name, not kept in your order. `billy land 19:05:00 nuke 1:00:00, chiefs 1:00:00` listed the chiefs before the nuke. Fixed later (1d86ea3).
- `billy remind me 5 min before 15:58:51 to send def` sets the reminder AT 15:58:51, with the text "5 min before to send def". Fixed later (5f20514).
- If posting a reminder fails (Discord trouble, a missing channel permission), the reminder is still marked done. It is lost, with no retry and no notice in Discord. Fixed later (1d86ea3).
- Billy's confirmations and the `billy reminders` list ping the mentioned players right away, not only when the reminder is due. `billy remind us ...` reminds only the person who asked, and `billy ping me in 20 min` just answers Pong. Fixed later (1d86ea3).
- A clock-time reminder for a time that has already passed today moves to tomorrow without asking. `billy remind me 07:30 ...` sent at 08:00 pings tomorrow at 07:30. Later (1d86ea3) Billy asks when the time passed less than an hour ago.
- Send times are plain clock maths, so a travel time that spans a London clock change comes out 1 hour off (two nights a year). `billy land 02:30:00 travel 2:00:00` for Sunday 28 March 2027 gives 00:30:00, but the right send is 23:30:00 the day before. Fixed later (1d86ea3).
- Billy ignores edited messages and answers only the original text. Fixed later (1d86ea3).
- There is no database backup and no health check yet, and deploys do not run the tests or roll back. Fixed later (1d86ea3).
- Billy only sees channels where his member or role is allowed to View Channel and Send Messages. At first every DREAM TEAM channel shut him out, so he has to be added to each channel or category.

Fix log: [2 entries](docs/FIXLOG.md#m).
