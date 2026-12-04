#!/usr/bin/env python3
"""Undervisited Radar: rank the next Roblox breakout.

Reads one JSON snapshot of Roblox game records and writes a ranked list
of the eligible games (total visits under 25,000) most likely to pass
100,000 visits within the 30 days after the snapshot.

Two independent forecasts are combined by rank average:

  A. Trend projection. The daily series is cleaned of one-day spikes,
     then a robust (Theil-Sen) log slope over the days since release is
     turned into a 30-day multiplier through an empirical table fitted
     on the kit's public practice snapshots. A quality factor built from
     the favorites rate and the average session length stretches the
     multiplier when the game is growing, because staying power is what
     lets growth persist.

  B. Momentum projection. The current level is the median of the last
     five days (with a last-day spike discounted), the daily growth is
     the median log day-to-day ratio of the last week, capped, and the
     next 30 days are projected with that growth decaying slightly each
     day and a persistence factor from favorites and session length.

The list length adapts to the kind of week, read off the platform drift
of the eligible games (last week vs the week before): viral weeks get
up to 10 picks, normal weeks 8, quiet weeks 5. When the strongest
forecast in the whole snapshot still falls short of 100,000 visits and
the established games are drifting down, the answer is an empty list:
in a week where nothing breaks out, any pick scores zero.

The program is deterministic (pure arithmetic, ties broken by game id),
uses only the Python standard library, and makes no network calls.
"""

import json
import math
import os
import statistics
import sys

MAX_VISITS = 25000
BREAKOUT_VISITS = 100000
FORECAST_DAYS = 30
MAX_PICKS = 10

# Empirical 30-day multiplier: future visits per day, as a multiple of the
# current daily level, for a given robust log growth rate (Theil-Sen slope).
# Fitted on the twelve public practice snapshots shipped with the kit:
# flat games hold their level (~1.0), decliners fade (~0.4), and steady
# growers of +0.15/day or more roughly double to quintuple it.
MULTIPLIER_POINTS = [
    (-0.30, 0.40),
    (-0.15, 0.35),
    (-0.10, 0.40),
    (-0.05, 0.62),
    (0.00, 0.99),
    (0.05, 1.10),
    (0.10, 1.61),
    (0.15, 2.01),
    (0.20, 4.92),
    (0.25, 3.55),
    (0.30, 5.86),
    (0.40, 6.79),
]


def multiplier(slope):
    """Piecewise-linear interpolation over MULTIPLIER_POINTS."""
    if slope <= MULTIPLIER_POINTS[0][0]:
        return MULTIPLIER_POINTS[0][1]
    for (x0, y0), (x1, y1) in zip(MULTIPLIER_POINTS, MULTIPLIER_POINTS[1:]):
        if x0 <= slope <= x1:
            return y0 + (y1 - y0) * (slope - x0) / (x1 - x0)
    return MULTIPLIER_POINTS[-1][1]


def despike(days):
    """Replace one-day spikes with the median of their neighbours.

    A spike is a day more than three times the median of the two days on
    either side (and more than twice the series median). Spikes fade
    within days in the data, so they say nothing about staying power;
    leaving them in would inflate both the level and the growth estimate.
    """
    n = len(days)
    if n == 0:
        return []
    positive = [v for v in days if v > 0]
    series_median = statistics.median(positive) if positive else 0
    out = list(days)
    for i in range(n):
        neighbours = [days[j] for j in range(max(0, i - 2), min(n, i + 3)) if j != i]
        if not neighbours:
            continue
        near = statistics.median(neighbours)
        if days[i] > 3 * max(near, 1) and days[i] > 2 * max(series_median, 1):
            out[i] = near
    return out


def theil_sen_slope(values):
    """Median pairwise slope of log(value + 1); robust to noisy days."""
    n = len(values)
    if n < 2:
        return 0.0
    logs = [math.log(v + 1) for v in values]
    slopes = []
    for i in range(n):
        for j in range(i + 1, n):
            slopes.append((logs[j] - logs[i]) / (j - i))
    return statistics.median(slopes) if slopes else 0.0


def quality_factor(fav_rate, session_min, growth):
    """Staying-power factor from favorites rate and session length.

    Both are centred on typical values (5% favorites, 13 minutes) and
    clipped to [0.5, 1.5]. The factor only bites while the game is
    actually growing: for a flat or fading game, quality cannot rescue it.
    """
    q = 0.6 + 6.0 * fav_rate + 0.02 * (session_min - 13.0)
    q = max(0.5, min(1.5, q))
    weight = min(1.0, max(0.0, growth / 0.15))
    return 1.0 + (q - 1.0) * weight


def forecast_trend(game):
    """Model A: predicted total visits 30 days after the snapshot."""
    days = game["daily_visits"]
    first = next((i for i, v in enumerate(days) if v > 0), len(days))
    series = despike(days[first:]) if first < len(days) else [0]
    n = len(series)
    level = statistics.median(series[-5:]) if n else 0
    raw_slope = theil_sen_slope(series)
    # With fewer than four days of history the slope itself is not a
    # usable growth estimate, so the multiplier treats the game as flat;
    # the raw slope still scales the quality factor, since a brand-new
    # launch at a high level with strong favorites is the profile that
    # explodes from almost no history.
    slope = raw_slope if n >= 4 else 0.0
    fav_rate = game["favorites"] / game["visits"] if game["visits"] else 0.0
    mult = multiplier(slope)
    q = quality_factor(fav_rate, game["avg_session_min"], raw_slope)
    return game["visits"] + FORECAST_DAYS * level * mult * q


def forecast_momentum(game):
    """Model B: projected 30-day visits as a multiple of what is needed.

    Level is the median of the last five raw days, with a last-day spike
    discounted back toward the previous days. Growth is the median
    day-to-day log ratio of the last week, capped at +12% a day, and it
    decays by 2% a day into the future.
    """
    days = game["daily_visits"]
    n = len(days)
    tail = sorted(days[-5:])
    level = tail[len(tail) // 2] if tail else 0
    if n >= 6:
        prev_median = statistics.median(days[-6:-1])
        if days[-1] > 3 * max(prev_median, 1):
            level = max(prev_median, level * 0.5)
    ratios = []
    for i in range(max(1, n - 7), n):
        if days[i - 1] > 0 and days[i] > 0:
            ratios.append(math.log(days[i] / days[i - 1]))
    growth = statistics.median(ratios) if ratios else 0.0
    growth = max(-0.05, min(0.12, growth))
    fav_rate = game["favorites"] / game["visits"] if game["visits"] else 0.0
    persist = (1.0 + 6.0 * (fav_rate - 0.05)) * (
        1.0 + 1.0 * (game["avg_session_min"] - 13.0) / 10.0
    )
    persist = max(0.5, min(1.6, persist))
    total = 0.0
    current = float(level)
    rate = growth * persist
    for _ in range(FORECAST_DAYS):
        current *= 1.0 + rate
        total += current
        rate *= 0.98
    needed = BREAKOUT_VISITS - game["visits"]
    return total / max(needed, 1)


def platform_ratio(games):
    """Last week over the week before, summed over the given games."""
    recent = sum(sum(g["daily_visits"][-7:]) for g in games)
    earlier = sum(sum(g["daily_visits"][:7]) for g in games)
    return recent / max(earlier, 1)


def rank(snapshot):
    """Return the ranked list of game ids for one snapshot."""
    games = snapshot["games"]
    eligible = [g for g in games if g["visits"] < MAX_VISITS]
    if not eligible:
        return []

    scored_a = sorted(
        ((forecast_trend(g), g["id"]) for g in eligible),
        key=lambda item: (-item[0], item[1]),
    )
    scored_b = sorted(
        ((forecast_momentum(g), g["id"]) for g in eligible),
        key=lambda item: (-item[0], item[1]),
    )
    rank_a = {gid: i for i, (_, gid) in enumerate(scored_a)}
    rank_b = {gid: i for i, (_, gid) in enumerate(scored_b)}
    ordered = sorted(
        (g["id"] for g in eligible),
        key=lambda gid: (0.5 * rank_a[gid] + 0.5 * rank_b[gid], gid),
    )

    # Nothing-breakout gate: the strongest forecast in the snapshot still
    # falls short of the breakout line while the established games drift
    # down, so the week has no breakout and any pick would score zero.
    # With no established games in the snapshot there is no platform
    # drift to read, so the gate does not fire.
    best_forecast = scored_a[0][0]
    established = [g for g in games if g["visits"] >= MAX_VISITS]
    if (
        established
        and best_forecast < BREAKOUT_VISITS
        and platform_ratio(established) < 1.0
    ):
        return []

    # List length follows the kind of week, read off the eligible games'
    # own drift: viral weeks carry many breakouts, quiet weeks few.
    drift = platform_ratio(eligible)
    if drift >= 2.4:
        limit = 10
    elif drift >= 1.9:
        limit = 8
    else:
        limit = 5
    return ordered[: min(limit, MAX_PICKS)]


def find_case_files(input_dir):
    """The single .in file mounted under the input directory, if any."""
    if not input_dir or not os.path.isdir(input_dir):
        return None
    names = sorted(f for f in os.listdir(input_dir) if f.endswith(".in"))
    if not names:
        return None
    name = names[0]
    stem = name[: -len(".in")]
    return os.path.join(input_dir, name), stem


def main(argv):
    input_dir = os.environ.get("MAKEFUN_INPUT_DIR", "/input")
    output_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    found = find_case_files(input_dir)
    if found is not None:
        in_path, stem = found
        with open(in_path, "r", encoding="utf-8") as handle:
            snapshot = json.load(handle)
        picks = rank(snapshot)
        os.makedirs(output_dir, exist_ok=True)
        out_path = os.path.join(output_dir, stem + ".out")
        with open(out_path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"ranked": picks}, separators=(",", ":")) + "\n")
    else:
        snapshot = json.load(sys.stdin)
        picks = rank(snapshot)
        sys.stdout.write(json.dumps({"ranked": picks}, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
