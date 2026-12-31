# The skills in the sleep

Once a day, the first sleep looks what the being has among its skills that the repository of skills (`AlterMundi/Skills`) does
not have, and the other way round. The comparison uses no model. If something differs, the being gets one question, apart from the
harvest's, and decides skill by skill: it takes what serves it and keeps what is personal. Nothing is brought or uploaded by itself.

It is step 5 of the [daily cycle](roadmap-daily-cycle.md). `scripts/sleep_skills.py` does it; the comparison, the decisions and
the installation are the ones of the repository of skills (its `scripts/skills_update.py` and `docs/skill-updates.md`).

## In the sleep

1. After the checks of the sleep (STOP, its wake, the human's return) and before it collects anything, the repository is fetched
   and compared with what is installed. It has three minutes in all, and what it started ends with it. It runs once in a day
   (from 06:00 UTC to 06:00 UTC), whatever comes of it, also if the sleep is resumed.
2. After the writing, if something waits for a decision, the question goes to [the sleep's own
   conversation](sueno.md#the-sleeps-own-conversation). The sleep does not wait for the answer. No differences, no question: no
   model runs. Without that conversation nothing is asked, and it is said.
3. What is not decided waits for the next day's question.

Whatever goes wrong here is said in the report of that sleep, and the sleep goes on. "The repository could not be seen" is not
said as "nothing to decide".

The checkout has to be of that repository, or nothing is run. The fetch writes one ref of its own in it (`refs/dmk/sleep-skills`);
its branches and files stay as they are. `skills_update.py` is run from one reviewed commit (`INSTALLER` in `sleep_skills.py`),
whatever the compared one has: a newer installer comes with a change here.

## What the being decides

    sleep_skills.py show        --config sueno.json --day DAY                             what waits, with the files that differ
    sleep_skills.py bring       --config sueno.json --day DAY --skill NAME --reason WHY   install the one of the repository
    sleep_skills.py keep        --config sueno.json --day DAY --skill NAME --reason WHY   stay with its own
    sleep_skills.py not-for-me  --config sueno.json --day DAY --skill NAME --reason WHY
    sleep_skills.py upload      --config sueno.json --day DAY --skill NAME --reason WHY   a pull request with its own
    sleep_skills.py undo        --config sueno.json --skill NAME --reason WHY             go back from the last installation

- `DAY` is the one of the comparison, and the question gives the commands with it. A decision is for the two contents that that
  comparison showed. If what is here changed since, or the repository has another version by now, nothing is touched and it says
  which: the next day shows it again. What is uploaded is a copy checked against what was shown.
- Who installs is who guarantees it: the installer decides and installs in one step, under its own lock, only over those two
  contents, and `undo` takes back only the installation that it is told, never another that somebody made meanwhile.
- `undo` is of the installation that the skill has now.
- `upload` starts from the version that the being changed, so what the repository changed since then is joined and not taken
  back. If there is already an open pull request of its account for that skill, it is that one. What was never installed from the
  repository and is different there (`not_managed`) is joined by hand. The checks of the pull request may ask for more, as a
  version or the catalog: the being completes it.
- `upload` needs GitHub access. A being without it says so in the report; who uploads for it is step 8 of the daily cycle.
- Each effect is one intent, in the record before it is done with all that its call needs. One that was cut is the same intent
  and the same call again: the installer, or the pull request that is found, says that it was done.

## The report

`skills-report.md`, in the `state_dir` of the watcher, is this step's own part of the report of the day: what was brought,
uploaded and left, each with its reason; what failed; what waits; and how many pull requests are open, told apart if they went up
two nights in a row. `sleep_skills.py report --day` says the one of any of the last 14 days. If the day closes without a sleep it
says that nothing was compared, and the next sleep finds the same differences.

## Configuration

In [`sueno.json`](sueno.md#configuration); without the block nothing of this runs:

    "skills": {"repository": "/abs/checkout/of/Skills"}

It asks in `conversation`, of the same file. `root` and `state` are only for skills that are not in `~/.agents/skills`, or
receipts that are not in `~/.local/state/altermundi-skill-updates`; `installer`, for another commit of the installer.

To go back, take the block out. What was decided stays with the installer.
