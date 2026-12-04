# undervisited-radar

[![make.fun · u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4](https://make.fun/badge/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4.svg)](https://make.fun/bounty/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4?utm_source=github&utm_medium=readme&utm_campaign=u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4)
[![rank](https://make.fun/badge/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4/z1ef/undervisited-radar/rank.svg)](https://make.fun/bounty/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4)
[![reward](https://make.fun/badge/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4/z1ef/undervisited-radar/reward.svg)](https://make.fun/bounty/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4?utm_source=github&utm_medium=readme&utm_campaign=u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4)

Bounty: [Undervisited Radar: Rank the Next Roblox Breakout](https://make.fun/bounty/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4)

## What it does

`main.py` reads one snapshot of Roblox game records and writes the
eligible games (under 25,000 total visits) most likely to pass 100,000
visits in the 30 days after the snapshot, likeliest first, at most ten.

Two forward looks, blended by rank average (trend weighted 0.6):

* **Trend:** a robust Theil-Sen slope of log daily visits, mapped
  through an empirical table fitted on the kit's twelve practice weeks
  to a 30-day multiplier, stretched by a favorites/session quality
  factor while the game grows.
* **Momentum:** the recent level and the median day-to-day growth of
  the last week, compounded forward 30 days with a small daily decay.

A week-level read decides the list length (viral weeks list more) and
whether to list anything at all: when the established games drift down
and even the best trend forecast falls short of 100,000, the answer is
empty, since a week where nothing breaks out is only passed by an
empty list.

## Run it

```sh
python3 main.py < snapshot.json
```

or, as the grader runs it, with a case mounted:

```sh
MAKEFUN_INPUT_DIR=/input MAKEFUN_OUTPUT_DIR=/output python3 main.py
```

Standard library only, no network. Deterministic: pure arithmetic,
ties broken by game id.

## Practice results

On the kit's 13 public examples the entry scores 8.82 of 13 points
(11 of 13 cases at or above their pass bar), including the worked
example and all three no-breakout weeks.
