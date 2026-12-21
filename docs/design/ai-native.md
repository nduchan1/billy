# Billy, next step: an AI front door with an exact core

*Proposal, 2026-12-05, written for nduchan1 ("you" below) after the AI went live. Based on main 4b68857: a map of the current code, a facts report (Discord API docs, Anthropic API docs), three independent designs (architecture, memory, capabilities) and two critic reviews (safety; cost, operations and simplicity). Nothing has been built yet. Wherever it says "today", it describes the code at 4b68857.*

---

## 1. The short answer

### Idea 1: let Billy look further back than a week

**Yes. The way to get there is search, not a bigger window.**

Here is why the limit is 7 days. Billy keeps no copy of the chat today. For each question it re-reads up to a week of every channel from Discord, then pastes the whole log into a single Opus prompt of up to about 100k tokens, which costs up to about $0.72 per question. Stretching that to months would grow cost and waiting time in step with the window. It still wouldn't answer "in March" or "round 3", because the model can only say "N hours back from now".

What I recommend instead:
- Billy **searches**. The AI gets tools such as "search messages for these words, from this author, between these dates" and "show me the 20 lines around this hit". It searches several times, reads only what it found, and cites the messages with jump links.
- The first source is **Discord's own guild message search**. Discord added it on 2026-03-19 and bots can use it. It reaches back years and needs no storage on our side ([Discord API docs, change-log.mdx and resources/message.mdx](https://github.com/discord/discord-api-docs)).
- A **local archive** (Billy keeps a copy of the chat in SQLite) is the second step. Build it only if Discord search proves too slow or too weak on our server, and only after the group agrees to it, because storing everyone's messages brings privacy duties.
- A months-back question should cost about $0.05–0.15 on Sonnet. That is less than today's one-week question on Opus.

### Idea 2: make Billy "AI native"

**Partly yes.** You're right that the rules are the front door today and the AI only fills small slots. Because a regex decides what kind of message something is:
- "and with 3:10:00?" as a reply to Billy can't work;
- reminders work only in the phrasings the grammar knows;
- history stops at a week, and Billy has no memory.

The part where an AI clearly beats rules is understanding what someone wants, holding a conversation, follow-ups, search and multi-step requests. That part should become AI-first.

**What I would NOT make AI-native: the hands.** The maths, the clock, the text of every send time, reminder delivery and permission checks all stay deterministic code. There are four reasons:
1. **Exact to the second is the whole point.** Models slip on digits and on base-60 arithmetic, and get the London clock change wrong. The rules have a 2,714-case test corpus with 4 known wrong answers, and their "ask, don't guess" behaviour took five hunt rounds to earn.
2. **Outages happen during ops.** If the API is down, or the budget is used up at 18:55 before a 19:04:59 landing, Billy must still give the send time. The rules answer in under 50 ms with no network.
3. **Pasted text can't be allowed to cause harm.** If tools can ping players or store things, every pasted message is a possible attack.
4. **Cost.** An agent costs 2–5× a single call, because the conversation is re-sent on every turn.

So the plan is: **the AI decides what to do and does the talking; code computes, renders every number and carries out every action.** If the AI fails, you get exactly today's Billy. I'd also leave the two proven timing paths (the check and the rescue) as single AI calls instead of folding them into an agent loop. That would add cost and delay and buy no extra safety.

---

## 2. How the new Billy works

```
"billy ..."  (or a reply to Billy that has a time, a "?" or "billy" in it)
   │
   ▼
router.prepare: the rules, < 50 ms, no network
   │
   ├─ command (ping, help, status, ai ..., cancel N, reminders,
   │  a reminder the grammar fully understands) ─────────────► answer now, no AI
   ├─ timing the rules are sure about ──► CHECK: 1 AI call (+ 2nd opinion) ─┐
   ├─ rules ask, "rescuable" ───────────► RESCUE: 2 different models ───────┤
   ├─ ask that must stay an ask (offsets, M:SS, missing landing...) ──► ask now
   └─ everything else ──► AGENT (Sonnet by default)                         │
         tools: search_messages, read_around, read_channel,                 │
                timing_card, revise_timing, list_reminders,                 │
                status, help, server_time                                   │
         final reply = plain text (filtered) + "cards"                      │
                                                                            ▼
                      cards are rendered by reply.compose at posting time
                      (the only code that ever writes a send time)

   any AI failure, timeout, budget pause or open breaker ──► today's rules-only answer
```

### The three lanes

- **The fast lane** is today's commands, unchanged. Settings such as `billy ai off`, the model choice and the updates channel stay out of the AI's reach, so an operator can always stop the AI without going through the AI.
- **The check and rescue lanes** are today's code, with two additions. **A deadline on the whole check:** today a timing answer can wait up to about 6 minutes in an API brownout, because a Sonnet extraction (up to 120 s) can be followed by an Opus second opinion (up to 240 s), and `router.finish` has no overall deadline. **A circuit breaker:** after 3 API failures in 2 minutes, skip the AI for 5 minutes.
- **The agent lane** is new. It handles chat, questions about the past, follow-ups and, later, actions in plain English. It is a loop on the Messages API. The model calls a tool, Billy runs it, and the model sees the result, for a few rounds. Every run has a limit on rounds, seconds and dollars. Hitting a limit means the fallback answers.

### Cards: how the agent gives a timing answer without writing a time

The agent never writes a send time. When it decides a timing answer is needed, it calls a tool and gets back a **card id**, such as `c1`, plus a description with no digits ("send list, 3 rows: nuke A, chiefs B, def C; first send in about 12 min").

The agent never chooses which time is the landing. The tool runs Billy's existing timing path on the message: the rules, the check and the second opinion. When Billy posts the reply, it renders each card with `reply.compose` at that moment, so countdowns are fresh. This is the same as `_fresh` today. The model can't copy a time it never saw.

Because `reply.compose` stays the only thing that renders timing answers, the corpus test (`test_corpus_never_gets_worse`) keeps guarding every path.

### What stays deterministic forever

- `timecalc`, `clock` and `reply.compose`: every send, landing and countdown digit. Each is computed twice and checked forwards.
- The tokenizer and `ai.to_request`: the only bridge from model output to a timing request.
- The rules parser (`understand`): the fast path, the cross-check and the fallback. Its asks about offsets, countdowns, HIS times, days and time zones can't be overridden.
- Reminder scheduling and delivery, plans and ⏰: they must fire during an outage.
- Permission filtering for history: a security boundary, never model judgement.
- Budget, caps, circuit breaker, catch-up, freeze guard, watchdog, deploy and rollback.

---

## 3. Long-term memory

### How a "months ago" question gets answered

> **Anna:** billy what did we decide about the WW push back in March?
>
> **Billy** (after ~30 s; the agent ran 3 searches and read around 2 hits):
> In March the plan was to push the WW from the north side with Erik's and Olle's hammers and to keep the cap defence home until the last week. Erik later changed it to wait for the second artefact.
> -# Sources: [12 Mar #ops](link) · [14 Mar #ops](link) · [2 Apr #general](link)
> -# Searched: all channels you and this channel can see; 2 channels left out.

Behind the scenes:
1. The chat step sees that this is a question about the past and hands it to the agent, which has today's date and the current round.
2. The agent turns "in March" into a date filter, `after=2026-03-01, before=2026-04-01`. These are dates for a search filter, never timing values.
3. It calls `search_messages(words=["WW","wonder","push"], after=…, before=…)`, reads the hits, then calls `read_around` on the two most relevant ones.
4. Billy keeps only links to messages that a tool actually returned in this run. Invented ids are dropped.
5. Billy adds a coverage line, so a "nothing found" answer is never stronger than the search behind it.

### Step H1: Discord search, with nothing stored

Facts from the Discord docs ([resources/message.mdx](https://github.com/discord/discord-api-docs)):
- `GET /guilds/{id}/messages/search` filters by words, author, channel and date (through message ids).
- It returns 25 hits per page.
- It needs Read Message History plus the Message Content intent. Billy already has both.
- While Discord is still indexing a server, it returns 202 with code 110000.
- discord.py 2.7 doesn't wrap it, so Billy calls it directly.

"Read around a hit" uses the normal channel history with `around=`, and "browse a day" uses `after=`/`before=`.

**Unknowns.** The rate limit for search isn't documented, and neither is the result quality on our server. A Discord docs issue suggests a bucket of about 5 requests. So the first step is a short measuring script that oet runs on the VPS. Searches then run one at a time, at most 6 per question, and are cached per question.

**A permissions catch (from the safety review).** Search runs as the bot, so it can return hits from a **private thread** that Billy was added to, for example because someone typed "billy" there. Checking only the thread's parent channel would leak it. Billy must look up each hit's channel type, drop private threads and unknown channels, and only then apply today's `_readable_by` and `_same_audience` rules. Those rules mean the hit must be readable by the asker, and by everyone who can see the channel where the answer is posted. Filtering happens inside the tool, so the model never sees a message it shouldn't.

### Step H2 (optional): a local archive

Build this only if H1 measures too slow, too weak, or too unreliable, and only if the group agrees (Decision 3). The lean version:

- **A separate file, `/opt/billy/data/archive.db`, not `billy.db`.** Deploy snapshots, the rollback restore and the copy to oet's PC stay small, and the chat archive never lands on a PC. A schema rollback of `billy.db` can't lose archived messages. Archive work runs on its own thread, so it can't freeze Billy or trip the watchdog.
- **What it holds:** one table of messages (text, author id and name at the time, channel, time, edit time, what it replied to, attachment names only), one full-text index, and a resumable backfill position per channel. Never DMs, never private threads.
- **How it stays current:** new messages, edits and deletes are mirrored as they happen. On every restart, the gap since the last stored message is filled. Every night the last 3 days are re-checked, to catch edits and deletes made while Billy was offline.
- **The backfill** walks each channel back to its start, slowly: about 2 requests a second, one channel at a time, paused within 10 minutes of any reminder. At the volume the design guesses for 6 players (100–300 messages a day, unmeasured), a year is 35k–110k messages and backfills in minutes. Years fit in well under 200 MB.

**Left out on purpose (cost review):** nightly AI summaries, AI-proposed "facts", a second index, a rolling full re-scan, embeddings and SQLCipher encryption. Each adds a background job to look after. Add one only if a measured need shows up.

### Privacy, consent and "forget"

The Developer Terms I could read are the 2022 version; the current text was unreachable from here and should be read before switching anything on. They ask for a privacy description, deletion on request, deletion when the data is no longer needed, and no sharing beyond service providers ([discord-api-docs, 2022 policy and terms](https://github.com/discord/discord-api-docs)). A search excerpt of the current policy says message content must not be used to train AI models. Anthropic says retained API data "is never used for model training without your express permission" (platform.claude.com, data-retention page).

Design rules:
- **Nothing is stored until `billy archive on`.** That command posts a short privacy note: what is kept, where, who can query it and how, that message text goes to Anthropic when a question needs it, and how to delete it.
- **`billy forget`** as a reply to your own message deletes that message from the archive. **`billy forget me`** deletes everything you wrote and stops archiving you.
- **Deleting a message on Discord deletes it from the archive.** If Billy was offline at the time, it is gone within 3 days for recent messages. The note states this lag honestly.
- **The note also says the file is not encrypted at rest.** It is readable only by the billy user (mode 600). SQLCipher would add a native dependency and key handling, and the same server already holds the Discord token, which can read every channel anyway.
- **Agent logs keep tool names, counts and costs, never message text.** That way `forget` doesn't miss a copy, and nothing private ends up in the PC backups.

With H1 only, none of this applies: Discord keeps the messages and handles deletions itself.

### Structured memory (later)

Intel per round, such as "Kvarnby has ~18k axes, seen 3 Dec", should start as an explicit, rules-parsed command, `billy remember <text>`. Billy stores the text word for word, linked to the message (edit it and the note changes; delete it and the note goes) and scoped to the current round (`billy round start ts5 x3`). Billy never stores facts on its own initiative, so a planted line in chat can't become "memory". **Remembered numbers never feed timecalc.** A noted travel time is shown as a hint ("last time you said 3:06:08 from village 2, read your rally point and retype it").

---

## 4. New capabilities, ranked

**1. Questions about the past, months or years back.** This is what you asked for (section 3).
> **Olle:** billy when did Kvarnby last get chiefed, and who did it?
> **Billy:** The last report I found is from 28 Nov: Erik posted the conquest report in #ops ("Kvarnby is ours, 4th chief"). Before that, Anna's attempt on 19 Nov failed on loyalty. -# Sources: …

**2. Follow-ups by replying to Billy.**
> **Anna** (replying to Billy's answer for "land 19:04:59 travel 2:58:10"): and with 3:10:00?
> **Billy:** Troops needs to be sent at exactly: **15:54:59** … -# 🤖 Same as above, travel changed 2:58:10 → 3:10:00.

Billy stores each answer's timing request (a new column, `answers.request_json`). The reply's time is one of Billy's own tokens, and code swaps it in. Code writes the "changed" line. If the answer had 3 rows and the reply doesn't name one, Billy asks which row. "Make it land 1 s later" stays an ask, as the hunts settled.

**3. Plain chat that knows Billy.** "billy what's my reminder list", "billy is the AI on?", "billy how do I set a reminder before each send?". The agent uses the status, help and reminder-list tools instead of guessing. Any clock it mentions is rendered by code at posting time.

**4. Reminders in plain English (after four weeks of the read-only agent).**
> **Erik:** billy land 19:04:59, 3:06:08 from cap, 2:58:10 from 2, remind me and @Olle 3 min before each send
> **Billy:** (the send list card) … ⏰ I'll remind you and Olle 3 min before each send. Olle is pinged by someone else's message, so react ✅ to confirm.

Code finds the reminder clause itself, and the plan reminders are created only when the reply is posted.

**5. Pasted incoming list into a cut plan.** You paste the rally-point incoming list and add "billy cut these". A deterministic parser for Travian's copy format groups the waves by landing second, in list order, and works out a same-second cut for each wave from the travel times players give. Blocked first on one check (section 5, rule 9): does the list's "at" clock equal time.is server time?

**6. Rounds and `billy remember` intel**, as in section 3.

**7. Op planner (much later).** A thread per op, a row per player, reminders on ✅, and status rows with `<t:…:R>` countdowns. It is the largest item. Billy must warn when two different players have to send in the same second and the order matters, because two humans can't order their clicks inside one second.

---

## 5. Safety rules that keep send times exact

1. **No model-written digit reaches a send time.** Timing values come only from Billy's own tokenizer, through `ai.to_request`'s checks. Every timing answer is a card that `reply.compose` renders at posting time.
2. **The rules' reading wins.** A card is built only from the rules' request (or, in rescue, the rules re-reading with the roles both models agreed on). If a second model agrees with the rules, Billy posts the rules' answer. Any other disagreement gives today's ask, with the readings in words and no computed times.
3. **Labels and ping targets come from the rules, not the model.** Otherwise a model could swap "nuke" and "chiefs", or ping @Bob at the nuke's second, and the cross-check would never notice, because it compares times, not labels.
4. **One timing attempt per run.** The agent can't call the timing tool again and again until a reading "agrees". Rescue stays today's two independent single calls.
5. **Values come only from the asker's own message, or the Billy answer it explicitly replies to.** Never from recent chat, someone else's message, an earlier exchange, memory or a stored travel time. If an earlier value seems to apply, Billy asks ("Same landing 19:04:59 as Erik's message? Reply to it or retype it.").
6. **Follow-ups are pinned to the original moment.** The stored request keeps its absolute landing moment (UTC), so a follow-up at 13:00 the next day can't move "01:04:59" to a different night. Billy refuses a follow-up if that moment has passed or the answer is too old. Edits update the stored request in the same transaction.
7. **Asks that must stay asks stay asks**, in follow-ups too: offsets ("+1s", "1 s later"), M:SS times, missing landings, HIS times, days, time zones.
8. **Text filters.** Outside cards, any time-like text (H:MM:SS, but also 15.58.51, 15h58m51s, pm, M:SS) is dropped unless it is a quote that code renders from a cited message, with date and author ("Erik, 3 Dec: 'land 19:04:59'"). Summaries never count as sources. "send at / send by / leave at + time" counts as an answer-shaped reply and is blocked.
9. **Nothing from a screenshot or a pasted incoming list becomes a landing second unchecked.** The in-game Arrival display is desynced (CLAUDE.md), and accounts can show another time zone. First verify with real examples. Screenshots only ever produce a text read-back for the player to paste back.
10. **Actions are applied as one set, and only when posting.** Reminders from the agent are recorded during the run and applied together with the answer. On a re-run, edit or restart, the whole set for that message is replaced in one transaction, never merged.
11. **Ping targets** are only the asker and people @mentioned in the asker's own words: not quoted (`>`) lines, not code blocks, not a reply ping. Anyone else needs the asker's ✅, which only the asker's own reaction counts, stored so it survives a restart, and void after an edit.
12. **History respects today's audience rule everywhere**, including any future summary or "catch me up": readable by the asker and by everyone who can see the answer channel. Private threads are never read.
13. **Every agent feature that changes state also has a rules command**, so a mid-op outage never strands a plan.

---

## 6. Cost

Prices per million tokens (platform.claude.com pricing page; they match `PRICES` in `billy/ai.py`): Haiku $0.10/$0.50, Sonnet $2/$10, Opus $4/$20. Cache reads are 0.05× on Sonnet and Opus. The Batch API is 50% off. A request with tools adds 286 tokens.

| Message type | Calls | Estimated cost |
|---|---|---|
| Commands, rules-only answers | 0 | $0 |
| Timing check (Sonnet) | 1 | ~$0.005–0.02 (+$0.02–0.05 on the rare second opinion) |
| Rescue | 2 | ~$0.02–0.05 |
| Chat via the agent (Sonnet, low effort) | 1–2 | ~$0.01–0.02 |
| Follow-up (Sonnet) | 2 | ~$0.02–0.04 |
| History via search (Sonnet, medium effort, ≤6 rounds) | 4–6 | ~$0.05–0.15 |
| The same on Opus ("think hard") | 4–6 | ~$0.15–0.35 |
| Today's 7-day dump on Opus, for comparison | 1 | up to ~$0.72 |

These are my estimates from token counts, not measurements. The first weeks of the new `agent_runs` log replace them with real numbers.

**A month for 6 active players:**
- A normal day: 40 checks, 5 rescues, 25 chats, 10 follow-ups and 4 history questions come to about **$1.65 a day**.
- An op-week day: 120 checks, 15 rescues, 40 chats, 40 follow-ups and 8 history questions come to about **$4.30 a day**.
- A month with two op weeks: about 14 × $4.30 + 16 × $1.65 ≈ **$85**.

**The cap that bites is the monthly one, not the daily one.** $100 a month is about $3.30 a day, and once it's used up every AI feature is off for the rest of the month, including the timing check.

What I'd change:
- **Keep $20/day.** Raise **monthly to $150** when the agent lane goes on (Decision 2).
- **Add lane budgets.** Timing checks and rescues get a protected $15 a month that chat and history can't touch. History runs one at a time per server.
- **Show a projected month-end figure** in `billy ai`.
- **Make history default to Sonnet, not Opus.** When a run nears 70% of its cap, Billy tells the model to answer from what it has found, instead of throwing away a half-paid run.
- **Add `user_id` to `ai_usage`**, and move the per-player limits from memory to the database. Today they reset on every auto-deploy.
- **Evals go on a separate API key with its own spend limit**, so a test run can't pause live Billy. A paid eval is a stratified ~150 cases, about $5, not the full 3,187 cases ($95–190).

---

## 7. Roadmap

Each phase ships alone, passes all of today's tests plus `test_corpus_never_gets_worse` (WRONG ≤ 4), pyflakes, shellcheck and `test-deploy.sh`, and adds CHANGELOG and FIXLOG entries. CI can't call the API, so new tests use scripted fake models.

| # | What | Effort | Needs from oet / you | How it's tested |
|---|---|---|---|---|
| **0** | Whole-check deadline (15 s; 5–8 s when the send is within 5 min) that posts the rules' answer with "-# AI check timed out". Global circuit breaker shown in `billy status`. Lane budgets and month-end projection. `user_id` in `ai_usage`, limits stored in the database. | S | Nothing. Auto-deploys. | Slow and failing fake models: deadline, breaker, budget pools. |
| **1** | Measure Discord search: a one-off script on the VPS for rate limit, 202 state, total hits and quality on 10 real questions. Also count the real message volume. | S | **oet** runs it (no VPS access for you). **You** write the 10 questions with known answers. | The script's report decides H2. |
| **2** | Agent lane, read-only: chat and history with `search_messages`, `read_around`, `read_channel`, `status`, `help`, `list_reminders`, `server_time`; cards; `agent_runs` table and `billy ai log`. Sonnet by default. The 168 h dump stays as the switch-off path (`billy ai agent off`). | L | Decision 2 (cap). | Scripted fake agent loops (round, time and cost caps, fallbacks, private-thread hit never reaches the model, filters); a ~50-question history eval on the separate key. |
| **3** | Follow-ups: replies to Billy that contain a time, a "?" or "billy"; `answers.request_json` with the absolute moment; `revise_timing` under rules 5–7. | M | Decision 1 (trigger change in CLAUDE.md). | Renderer equivalence: on all 2,714 corpus cases the card path prints byte-identical text to `route()`. Follow-up cases: which row, day boundary, stale answers. |
| **4** | Review 4 weeks of `agent_runs`: cost, fallback rate, latency, wrong-looking answers. Retune prompts. Re-decide the rest. | S | You read the summary. | — |
| **5** | Agent actions: plain-English reminders and arming plans, applied as one set at posting, ✅ for other players. | M | — | Restart-mid-run, edit and re-run tests in `test_bot.py`; injection cases (planted "remind @Erik" in a paste). |
| **6** | Lean local archive (only if phase 1 says so and Decision 3 is yes): `archive.db`, live mirror, backfill, gap fill, 3-day nightly re-check, privacy note, `billy forget`, `billy forget me`. | M | Decision 3, posting the privacy note, oet confirms disk and backups. | Fake-event archive tests (edit and delete races, resume after crash, the audience filter in every tool); `test-deploy.sh`: snapshot excludes it, rollback over a newer archive still starts. |
| **7** | Rounds and `billy remember`. Then the incoming-paste parser, once you've supplied real pastes checked against time.is. | M | Real pasted incoming lists with time.is screenshots. | Parser unit tests from the real samples. |

---

## 8. Decisions for you

1. **Should Billy also answer replies to his own messages, not only messages starting with "billy"?** This changes a CLAUDE.md decision. *Recommended: yes, but only replies containing a time, a "?" or "billy".* That ignores the "sent", "omw" and 👍 replies an op channel is full of, at no cost.
2. **Raise the monthly AI cap from $100 to $150 when the agent lane goes on?** *Recommended: yes, together with a protected $15 for timing checks. Keep $20/day.*
3. **Store a copy of the server's chat on the VPS (the archive)?** *Recommended: not yet. Use Discord search first (phase 1–2). Build the archive only if search measures too weak, and then only after the privacy note and the group's OK.*
4. **Encrypt the archive at rest?** *Recommended: no. Be honest in the note instead.* The Discord token on the same server already reads everything.
5. **Default model for history questions?** *Recommended: Sonnet. Opus when someone names it or says "think hard".*
6. **A separate API key, with its own spend limit, for evals?** *Recommended: yes, created in the same Claude Console.*
7. **History questions in DMs?** *Recommended: keep refusing them for now.*
8. **Can you collect real material:** 5–10 copied incoming lists with a time.is screenshot taken at the same moment, and rally-point travel examples? *Needed before the paste parser, and before any travel-from-coordinates work.*

---

## 9. Ideas left out, and why

- **The AI computing or stating send times.** Breaks the core value.
- **Folding check and rescue into the agent.** 2–3× the cost and delay for the same guarantee.
- **Values from recent chat, earlier exchanges, other players' messages or stored travel times.** A confident wrong send time from a value the asker didn't mean.
- **"Make it land 1 s later" computed by Billy.** Offsets stay asks, as the hunts settled.
- **Screenshots or pasted lists confirmed by one ✅ on the whole table.** Two models misread the same blurry digit together, and one tap mid-op is a rubber stamp. Vision is postponed until after the deterministic paste parser.
- **Nightly AI summaries, AI-proposed facts, embeddings, a second index, SQLCipher.** Over-built for ~100k messages a year. Revisit only if evals show a need.
- **Raising the 168-hour dump to months.** Cost and timeouts grow with the window, and a busy channel already shrinks the window for every channel.
- **Recurring and "ping him if he hasn't sent" reminders, missed-send alerts read from chat.** New clock-change logic outside the corpus, and "sent?" is not "sent".
- **The "fake or real" verdict from unit speed.** Artifacts, boots and TS make it wrong exactly when it matters.
- **map.sql travel from coordinates.** Only after an exact match against rally-point examples (CLAUDE.md). map.sql lookups such as "who owns 12|-34" can come later.
- **Web search.** $10 per 1,000 searches (pricing page); a rules primer first.
- **Daily brief, "catch me up".** They gather content from many channels into one, which needs per-source audience filtering first.
- **Managed Agents.** $0.08 per session-hour, and every tool call would come back to the VPS anyway.
- **Shadow mode, a per-step trace, `billy why`.** They double spend or put chat text into backups. Replay logged messages offline instead.
- **Anything in-game:** sending troops, logging in, scraping, browser extensions. Against Travian's rules.
- **Answering every message, DMs, or private threads.** Against the group's decisions.

---

## Open risks

- **Discord search is unmeasured.** Its rate limit isn't documented, and its relevance quality and indexing (the 202 state) on our server are unknown. Phase 1 exists for this, and the archive is the backup plan.
- **Current Discord Developer Terms.** I could only read the 2022 text. Read the current text before `billy archive on`.
- **The incoming list's "at" clock.** Unknown whether it equals server time (desync, account time-zone setting). The paste parser is blocked until real examples are checked.
- **Two players in the same second (op planner).** No software fix. Billy can only detect it and warn.
- **Archive deletion lag.** If an archive is built, a message deleted while Billy was offline stays searchable until the next nightly re-check (recent days) or, for old messages, possibly much longer, since the rolling full re-scan was cut. It also lives on in the weekly backups.
- **Cost estimates are mine, not measured.** The month figure could be off by 2×. Phase 0's projection and phase 4's review are the check.
- **Model-side injection.** The filters and the "data, not instructions" rule reduce it but can't prove it away. That's why no tool in phases 2–3 can change anything.
- **Edit and re-run cost.** Each edit of a history question re-runs the agent. It counts against the same per-player limits, but heavy editing still costs money.
