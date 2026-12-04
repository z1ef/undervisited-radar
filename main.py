#!/usr/bin/env python3
"""Undervisited Radar: rank the Roblox games most likely to break out.

Reads one JSON snapshot of Roblox game records and writes a ranked list
of the eligible games (under 25,000 total visits) most likely to pass
100,000 visits within the 30 days after the snapshot, likeliest first.

How it decides, in outline:

* Each game's daily series is trimmed to the days since release and
  cleaned of one-day spikes, which fade within days and say nothing
  about staying power.
* Forecast 1 (trend): a robust Theil-Sen slope of log daily visits is
  mapped through an empirical table -- fitted on the kit's twelve public
  practice snapshots -- to a 30-day multiplier on the current level,
  stretched by a favorites/session quality factor while the game grows.
* Forecast 2 (momentum): the median of the last five days is projected
  forward 30 days at the median day-to-day growth of the last week,
  capped and decaying, again stretched by favorites and session length.
* The two forecasts are combined by rank average (trend weighted 0.6).
* How many picks to list depends on the kind of week, read off the
  platform drift of the eligible games (last week over the week
  before): viral weeks carry many breakouts, quiet weeks few.
* If the strongest forecast in the whole snapshot still falls short of
  100,000 while the established games drift down, the answer is empty:
  in a week where nothing breaks out, any pick scores zero.

Deterministic (pure arithmetic, ties broken by game id), standard
library only, no network access.
"""

import json
import math
import os
import statistics
import sys

ELIGIBLE_BELOW = 25000
BREAKOUT_AT = 100000
HORIZON = 30
MAX_LIST = 10

# Future daily visits, as a multiple of the current daily level, for a
# given robust log growth rate. Medians per 0.05-wide slope bucket over
# every eligible game in the kit's twelve practice snapshots: flat games
# hold their level (~1.0), decliners fade (~0.35-0.4), and steady
# growers of +0.15/day or more roughly double to quintuple it.
GROWTH_TABLE = [
    (-0.30, 0.40),
    (-0.15, 0.35),
    (-0.10, 0.40),
    (-0.05, 0.65),
    (0.00, 1.00),
    (0.05, 1.15),
    (0.10, 1.75),
    (0.15, 2.15),
    (0.20, 4.75),
    (0.25, 3.80),
    (0.30, 5.85),
    (0.40, 6.80),
]

TREND_WEIGHT = 0.6
VIRAL_DRIFT = 2.4
NORMAL_DRIFT = 1.8


def lookup_multiplier(slope):
    """Piecewise-linear interpolation over GROWTH_TABLE."""
    table = GROWTH_TABLE
    if slope <= table[0][0]:
        return table[0][1]
    if slope >= table[-1][0]:
        return table[-1][1]
    for (x0, y0), (x1, y1) in zip(table, table[1:]):
        if x0 <= slope <= x1:
            return y0 + (y1 - y0) * (slope - x0) / (x1 - x0)
    return table[-1][1]


def clean_days(days):
    """Keep only the days since release, with one-day spikes clipped.

    A day is a spike when it exceeds three times the median of its
    neighbours and twice the series median; it is replaced by the
    neighbour median.
    """
    start = next((i for i, v in enumerate(days) if v > 0), len(days))
    series = list(days[start:])
    if not series:
        return [0]
    positive = [v for v in series if v > 0]
    overall = statistics.median(positive) if positive else 0
    cleaned = list(series)
    for i, value in enumerate(series):
        neighbours = [series[j] for j in range(max(0, i - 2), min(len(series), i + 3))
                      if j != i]
        if not neighbours:
            continue
        near = statistics.median(neighbours)
        if value > 3 * max(near, 1) and value > 2 * max(overall, 1):
            cleaned[i] = near
    return cleaned


def theil_sen(series):
    """Median pairwise slope of log(value + 1)."""
    n = len(series)
    if n < 2:
        return 0.0
    logs = [math.log(v + 1) for v in series]
    slopes = [(logs[j] - logs[i]) / (j - i)
              for i in range(n) for j in range(i + 1, n)]
    return statistics.median(slopes)


def staying_power(fav_rate, session_min, growth):
    """Quality stretch from favorites rate and session length.

    Centred on typical values (5% favorites, 13-minute sessions) and
    clipped to [0.5, 1.5]. It only bites while the game is growing:
    quality cannot rescue a flat or fading game.
    """
    q = 0.6 + 6.0 * fav_rate + 0.02 * (session_min - 13.0)
    q = max(0.5, min(1.5, q))
    # Quality only stretches the forecast for games already growing:
    # the weight ramps from 0 at flat to 1 at +0.15/day log slope, the
    # growth table's steady-grower bucket.
    weight = min(1.0, max(0.0, growth / 0.15))
    return 1.0 + (q - 1.0) * weight


def trend_total(game):
    """Forecast 1: predicted total visits 30 days after the snapshot."""
    series = clean_days(game["daily_visits"])
    n = len(series)
    level = statistics.median(series[-5:]) if n else 0
    raw_slope = theil_sen(series)
    # Under four days of history the slope is not a usable growth
    # estimate, so the multiplier treats the game as flat; the raw slope
    # still scales the quality factor, since a brand-new launch at a high
    # level with strong favorites is the profile that explodes from
    # almost no history.
    slope = raw_slope if n >= 4 else 0.0
    fav_rate = game["favorites"] / game["visits"] if game["visits"] else 0.0
    mult = lookup_multiplier(slope)
    factor = staying_power(fav_rate, game["avg_session_min"], raw_slope)
    return game["visits"] + HORIZON * level * mult * factor


def momentum_ratio(game):
    """Forecast 2: projected 30-day visits, as a multiple of the visits
    still needed to reach 100,000.

    The level is the median of the last five raw days, with a last-day
    spike discounted toward the previous days. Growth is the median
    day-to-day log ratio of the last week, capped at +12% a day, and it
    decays by 2% a day into the future.
    """
    days = game["daily_visits"]
    n = len(days)
    tail = sorted(days[-5:])
    level = tail[len(tail) // 2] if tail else 0
    if n >= 6:
        previous = statistics.median(days[-6:-1])
        if days[-1] > 3 * max(previous, 1):
            level = max(previous, level * 0.5)
    ratios = [math.log(days[i] / days[i - 1])
              for i in range(max(1, n - 7), n)
              if days[i - 1] > 0 and days[i] > 0]
    growth = statistics.median(ratios) if ratios else 0.0
    growth = max(-0.05, min(0.12, growth))
    fav_rate = game["favorites"] / game["visits"] if game["visits"] else 0.0
    persist = (1.0 + 6.0 * (fav_rate - 0.05)) * (
        1.0 + (game["avg_session_min"] - 13.0) / 10.0
    )
    persist = max(0.5, min(1.6, persist))
    total = 0.0
    current = float(level)
    rate = growth * persist
    for _ in range(HORIZON):
        current *= 1.0 + rate
        total += current
        rate *= 0.98
    return total / max(BREAKOUT_AT - game["visits"], 1)


def week_drift(games):
    """Last week's daily visits over the week before, summed."""
    recent = sum(sum(g["daily_visits"][-7:]) for g in games)
    earlier = sum(sum(g["daily_visits"][:7]) for g in games)
    return recent / max(earlier, 1)


def rank_games(snapshot):
    """Return the ranked list of game ids for one snapshot."""
    games = snapshot["games"]
    eligible = [g for g in games if g["visits"] < ELIGIBLE_BELOW]
    if not eligible:
        return []

    by_trend = sorted(
        ((trend_total(g), g["id"]) for g in eligible),
        key=lambda item: (-item[0], item[1]),
    )
    by_momentum = sorted(
        ((momentum_ratio(g), g["id"]) for g in eligible),
        key=lambda item: (-item[0], item[1]),
    )
    pos_trend = {gid: i for i, (_, gid) in enumerate(by_trend)}
    pos_momentum = {gid: i for i, (_, gid) in enumerate(by_momentum)}
    ordered = sorted(
        (g["id"] for g in eligible),
        key=lambda gid: (
            TREND_WEIGHT * pos_trend[gid] + (1.0 - TREND_WEIGHT) * pos_momentum[gid],
            gid,
        ),
    )

    # Nothing-breakout gate: the strongest forecast still falls short of
    # the breakout line while the established games drift down, so the
    # week has no breakout. With no established games in the snapshot
    # there is no platform drift to read, so the gate does not fire.
    established = [g for g in games if g["visits"] >= ELIGIBLE_BELOW]
    if established and by_trend[0][0] < BREAKOUT_AT and week_drift(established) < 1.0:
        return []

    # List length follows the kind of week, read off the eligible
    # games' own drift: viral weeks carry many breakouts, quiet weeks few.
    drift = week_drift(eligible)
    if drift >= VIRAL_DRIFT:
        limit = 10
    elif drift >= NORMAL_DRIFT:
        limit = 8
    else:
        limit = 5
    return ordered[: min(limit, MAX_LIST)]


def case_files(input_dir):
    """The single .in file mounted under the input directory, if any."""
    if not input_dir or not os.path.isdir(input_dir):
        return None
    names = sorted(f for f in os.listdir(input_dir) if f.endswith(".in"))
    if not names:
        return None
    name = names[0]
    return os.path.join(input_dir, name), name[: -len(".in")]


def main(argv):
    input_dir = os.environ.get("MAKEFUN_INPUT_DIR", "/input")
    output_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    found = case_files(input_dir)
    if found is not None:
        in_path, stem = found
        with open(in_path, "r", encoding="utf-8") as handle:
            snapshot = json.load(handle)
        picks = rank_games(snapshot)
        os.makedirs(output_dir, exist_ok=True)
        out_path = os.path.join(output_dir, stem + ".out")
        with open(out_path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"ranked": picks}, separators=(",", ":")) + "\n")
    else:
        snapshot = json.load(sys.stdin)
        picks = rank_games(snapshot)
        sys.stdout.write(json.dumps({"ranked": picks}, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
