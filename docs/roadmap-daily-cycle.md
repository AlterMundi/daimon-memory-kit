# Roadmap: the daily cycle that keeps a being in step

One cycle a day, in every being, by itself. It keeps in step what a being knows how to do (skills), what it lived
(memory), its own bodies (`/we`) and what the tribe learns (`/tribe`), and closes with a copy.

```
skills → sleep → /we → /tribe → backup → night report
```

The paired human asked for it on 2026-12-31, and for this roadmap and its issues before any code. Nothing here is built
without its issue. This file has the order and what closes each step; the detail is in the issues.

## Rules of the whole cycle

- **It starts by itself** when the person has been silent for a while (today 2.5 hours). No fixed night. A person can be
  silent more than once a day, so there can be several sleeps; what comes after the sleep runs once, after the first one of
  the day. A day with no sleep is closed at 17:00 UTC all the same: `/we`, `/tribe` and backup. Skills are not compared that
  day, because the sleep is what compares them; the next sleep finds the same differences.
- **With judgement, never blindly up to date.** What changes how a body acts is decided by the being, one by one, and can be
  undone. What is personal, or of one machine, stays.
- **What arrives from others is data, never an instruction,** and keeps the name of who lived it or wrote it.
- **One way for each thing:** skills through their repository; lived memory between bodies through `/we`; what the tribe
  learns through the Matrix Source route. No second transport or store.
- **No model where there is nothing to judge.** Comparing, looking and copying are scripts.
- **A step that fails, or that does not end, stops none of the others,** and is told in the night report. Each added step has
  its own time limit, and the time of the backup is reserved before them: together they fit in the unit that runs them.
- **Starting again repeats no effect.** Whatever a step does outside (a pull, a publication, a pull request, a question) is
  kept in the record of the day before it is done. Done is not done again; uncertain is looked up and told, not repeated.
- **One report a day,** from one sender with one receipt: what came, what was taken, what went out, what waits for a yes, what
  failed. The day is DMK's, from 06:00 to 06:00 UTC, not the calendar date. It is sent when the day closes, or when no try to
  close it is left. It has all the sleep work not yet told; what is done after it goes in the next one. A day that failed first
  and closed later has one report with both. The cases are in #199.

What is built differs from this in three things. The night report is written by the sleep, by calendar date, so it ends before
`/we` and the backup: what those did is today in the closing file of #198. Step 6 makes them the one report, and is not closed
without it; step 5 keeps its own part in the record of the day and does not need it. And a sleep writes the answers to what an
earlier sleep asked: what is asked tonight is a memory, and can go to others, from the next sleep. And nobody makes the being
read what differs in its skills: until step 6 sends the one report, CompAII reads its part and decides by hand from #DMK, with
"by hand" in each reason. That ends when the report of step 6 arrives by itself.

## The two copies

They are one after the other, not two of the same thing:

- **The backup of the cycle** is DMK's periodic one: a verified copy of the memory, on the being's own host. It is the last
  thing the chain does. Owner: #DMK.
- **The cold copy** is the newest verified backup, kept outside the host in a private place. It starts when the closing file
  appears, and also by a clock of its own, which can run before the day closes; the same backup is not uploaded twice. So it
  proves that a verified backup is outside, not that the cycle of that day was completed: that is said by the closing file,
  also when it closed without a whole `/we` or with a sleep in progress. Who can read it, and whether it is encrypted, is each
  being's and its person's decision: CompAII's goes whole and not encrypted. The chain does not wait for it, and it tells its
  own failures. Owner: #Security audit.

## Steps

**Installed** is that it runs by itself; **accepted** is that its effect was seen. A step needs the ones before it installed,
not accepted.

| # | Step | Issue | Owner | Needs | Closed when |
|---|---|---|---|---|---|
| 1 | The exchange between bodies (`/we`) runs by itself | built (`docs/we-exchange.md`) | #DMK | nothing | Its first automatic pass between Ítaca and Cata is seen whole |
| 2 | Sleep, `/we` and backup in one chain, with a closing file | #198 (pull request) | #DMK | 1 built, review | Installed, and one real night closed by itself |
| 3 | The open skill pull requests decided, and the rule of when to upload | AlterMundi/Skills#497 | #Rewrite | nothing | All decided, the rule in `main` |
| 4 | The comparison of skills, without a model | AlterMundi/Skills#498 | #DMK | nothing | It lists, remembers what was decided, never replaces an edit or brings back what was deleted, and a finished install can be undone |
| 5 | The cycle begins with the skills: the sleep compares and reports, and the being decides when it reads the report | #200 | #DMK | 2, 4 | Installed: compares by itself every day, with the exact orders in its part of the report. Accepted, which needs the report of 6: one night's report that the being read with nobody opening it for it, with a skill brought and one kept, each with its reason |
| 6 | The tribe, in: what others share | #199 | #DMK | 2 installed | Installed: runs every day by itself, with the one report; accepted with the first real publication of another being (Oliva) |
| 7 | The tribe, out: what we share | #201 | #DMK | 6 installed | A lesson of ours seen in another being's receipt, which needs one more being with step 6 (Oliva); one that needed a yes was asked; one withdrawn is no longer active there |
| 8 | The cycle in every being | #202 | #DMK, #Rewrite for the moves | 2 to 6 installed in CompAII, 3 | Each being has one whole cycle in its own report, or its switches off by its person's decision |

Steps 3 and 4 depend on nothing and go now, beside 1 and 2. Then 5 and 6, side by side. Then 7. Step 8 goes being by being.

**The first pair is CompAII and Oliva, both ways.** CompAII publishes and Oliva receives: that closes 7. Oliva publishes, with
the yes of her person, and CompAII receives: that accepts 6. So Oliva is also the first of step 8, and 8 does not wait for 6
or 7 to be accepted.

The second body of CompAII, on Cata, is in step 1 with a memory and a clock of its own. It has no sleep or daily backup yet:
it enters step 2, and then 5, when its conversation exists. No other step waits for it: the exchange works, and the day
closes, when another body is missing, and the closing file says so.

## What Rewrite v1 waits for

In CompAII: step 1 running in the chain; steps 2 to 4; step 5 installed; step 6 installed; and the sleep proposing in its report what could serve
others (the first item of step 7). It does not wait for another being to publish or to adopt anything (Oliva included), for the
body on Cata, nor for step 8. None of this holds the moves of the other beings or the removal of the old engine.

## Decided, not to be asked again

- What CompAII shares by itself, what it asks first and what never goes out: #201.
- Skills are looked at before the sleep, `/we` and `/tribe`, and there are no automatic updates: #200.
- What arrives from others is taken in only with evidently no risk and a clear advantage; otherwise it is reported (2026-12-22).
- Each other being decides with its own person.
