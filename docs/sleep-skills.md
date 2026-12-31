# The skills in the sleep

Once a day, the first sleep looks what the being has among its skills that the repository of skills (`AlterMundi/Skills`) does
not have, and the other way round. The comparison uses no model. If something differs, the being gets one question, apart from the
harvest's, and decides skill by skill: it takes what serves it and keeps what is personal. Nothing is brought or uploaded by itself.

It is step 5 of the [daily cycle](roadmap-daily-cycle.md). `scripts/sleep_skills.py` does it; the comparison, the decisions and
the installation are the ones of the repository of skills (its `scripts/skills_update.py` and `docs/skill-updates.md`).

## In the sleep

1. After the checks of the sleep (STOP, its wake, the human's return) and before it collects anything, the repository is fetched
   and compared with what is installed. All of it, also reading what was done since the last time, has three minutes in all, and
   what it started ends with it. It runs once in a day (from 06:00 UTC to 06:00 UTC), whatever comes of it, also if the sleep is
   resumed.
2. After the writing, if something waits for a decision, the question goes to [the sleep's own
   conversation](sueno.md#the-sleeps-own-conversation). The sleep does not wait for the answer. No differences, no question: no
   model runs. Without that conversation nothing is asked, and it is said.
3. What is not decided waits for the next day's question.

Whatever goes wrong here is said in the report of that sleep, and the sleep goes on. "The repository could not be seen" is not
said as "nothing to decide".

The checkout has to be of that repository, or nothing is run. The fetch writes one ref of its own in it (`refs/dmk/sleep-skills`);
its branches and files stay as they are. `skills_update.py` is taken from one reviewed commit (`INSTALLER` in `sleep_skills.py`),
whatever the compared one has, and left in the `state_dir` for the orders: a newer installer comes with a change here.

## What the being decides

The being does it itself, in that conversation, with the installer of the repository of skills. The question gives each order whole,
and for each skill the two contents that were compared:

- **bring**: install the one of the repository;
- **keep** or **not-for-me**: stay with its own;
- **upload**: its own is to be shared, and the being opens the pull request as it always does. Until there is one, the next day
  shows it again;
- **undo**: go back from one installation, named by its transaction, and from no other.

An order is only for those two contents. If one changed since, the installer refuses it and touches nothing, and the next day shows
the new difference. Nothing here installs, uploads, goes back or repeats an order: if the being does not know how one ended it
looks in the installer's `log`, which says it.

`sleep_skills.py show --config sueno.json --day DAY` gives that day's comparison whole, with the files that differ.

## The report

`skills-report.md`, in the `state_dir` of the watcher, is this step's own part of the report of the day, written by its close:
what was brought, left, undone and chosen to be shared, each with its reason, as the installer kept it; what was not decided; and
how many pull requests are open, told apart if they went up two nights in a row. `sleep_skills.py report --day` says the one of
any of the last 14 days: of each skill the installer keeps only the last decision that was not an installation. The report of each
sleep also says what was done since the comparison before. If the day closes without a sleep it says that nothing was compared,
and the next sleep finds the same differences.

## Configuration

In [`sueno.json`](sueno.md#configuration); without the block nothing of this runs:

    "skills": {"repository": "/abs/checkout/of/Skills"}

It asks in `conversation`, of the same file. `root` and `state` are only for skills that are not in `~/.agents/skills`, or
receipts that are not in `~/.local/state/altermundi-skill-updates`; `installer`, for another commit of the installer.

To go back, take the block out. What was decided stays with the installer.
