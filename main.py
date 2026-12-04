#!/usr/bin/env python3
"""Undervisited Radar: rank the Roblox games most likely to break out.

Reads one snapshot of game records and writes the eligible games
(under 25,000 total visits) most likely to pass 100,000 visits in the
30 days after the snapshot, likeliest first, at most ten of them.

Two forward looks, blended by rank:

* Trend look. Fit a robust Theil-Sen slope to the log of daily visits,
  then translate that slope into a 30-day level multiplier with an
  empirical table fitted on the kit's twelve practice weeks. The result
  is stretched by a quality factor built from the favorites share and
  the average session length, but only while the game is actually
  growing: quality cannot rescue a flat or fading game.
* Momentum look. Take the recent level (median of the last five days,
  with a last-day spike discounted) and the median day-to-day growth
  of the last week, compound it forward thirty days with a small daily
  decay, and express the total as a share of the visits still needed
  to reach 100,000.

The two looks are merged by average rank, trend counting a little
more. A week-level read then decides how many names to list and
whether to list any at all: when the platform's established games are
drifting down and even the best trend forecast falls short of the
breakout line, the week has no breakout and the answer is empty;
otherwise viral weeks list more names than quiet ones.

Standard library only, no network. Deterministic: pure arithmetic
with ties broken by game id.
"""

import json
import math
import os
import statistics
import sys

ELIGIBLE_MAX = 25000
BREAKOUT_LINE = 100000
FORECAST_DAYS = 30
MAX_PICKS = 10

# 30-day level multiplier for a given robust log slope. Each pair is a
# knot of the piecewise-linear curve fitted on the twelve practice
# weeks: flat games hold their level (~1.0), decliners fade (~0.35),
# and steady growers of +0.15/day or more roughly double to quintuple
# it. Slopes and multipliers are kept in two parallel lists.
TABLE_SLOPES = (-0.30, -0.15, -0.10, -0.05, 0.00, 0.05,
                0.10, 0.15, 0.20, 0.25, 0.30, 0.40)
TABLE_MULTS = (0.40, 0.35, 0.40, 0.62, 0.99, 1.10,
               1.61, 2.01, 4.92, 3.55, 5.86, 6.79)

TREND_SHARE = 0.6
VIRAL_CUT = 2.4
BUSY_CUT = 1.9


def cleaned(days):
    """Daily visits since release, with one-day spikes clipped.

    Leading zero days are before the release and carry no signal. A
    day is a spike when it tops three times the median of its
    neighbours and twice the series median; it is replaced by the
    neighbour median, since a spike fades within days and says nothing
    about staying power.
    """
    first = next((i for i, v in enumerate(days) if v > 0), len(days))
    series = list(days[first:])
    if not series:
        return [0]
    positive = [v for v in series if v > 0]
    overall = statistics.median(positive) if positive else 0
    fixed = list(series)
    for i, value in enumerate(series):
        near_days = [series[j] for j in range(max(0, i - 2),
                                              min(len(series), i + 3))
                     if j != i]
        if not near_days:
            continue
        near = statistics.median(near_days)
        if value > 3 * max(near, 1) and value > 2 * max(overall, 1):
            fixed[i] = near
    return fixed


def log_slope(series):
    """Median pairwise slope of log(value + 1): Theil-Sen, noise-proof."""
    n = len(series)
    if n < 2:
        return 0.0
    logs = [math.log(v + 1) for v in series]
    slopes = [(logs[j] - logs[i]) / (j - i)
              for i in range(n) for j in range(i + 1, n)]
    return statistics.median(slopes)


def multiplier_for(slope):
    """Piecewise-linear interpolation over the fitted slope table."""
    xs = TABLE_SLOPES
    ys = TABLE_MULTS
    if slope <= xs[0]:
        return ys[0]
    if slope >= xs[-1]:
        return ys[-1]
    for k in range(len(xs) - 1):
        if xs[k] <= slope <= xs[k + 1]:
            span = xs[k + 1] - xs[k]
            frac = (slope - xs[k]) / span
            return ys[k] + (ys[k + 1] - ys[k]) * frac
    return ys[-1]


def quality_boost(fav_share, minutes, slope):
    """Stretch from favorites share and session length, centred on the
    typical game (5% favorites, 13-minute sessions) and clipped to
    [0.5, 1.5]. It only bites while the game grows: the weight ramps
    from 0 at flat to 1 at +0.15/day log slope, the table's
    steady-grower knot.
    """
    q = 0.6 + 6.0 * fav_share + 0.02 * (minutes - 13.0)
    q = max(0.5, min(1.5, q))
    weight = min(1.0, max(0.0, slope / 0.15))
    return 1.0 + (q - 1.0) * weight


def trend_projection(game):
    """Trend look: predicted total visits 30 days after the snapshot."""
    series = cleaned(game["daily_visits"])
    n = len(series)
    level = statistics.median(series[-5:]) if n else 0
    raw = log_slope(series)
    # Under four days of history the slope is not a usable growth
    # estimate, so the multiplier treats the game as flat; the raw
    # slope still scales the quality factor, since a brand-new launch
    # at a high level with strong favorites is the profile that
    # explodes from almost no history.
    slope = raw if n >= 4 else 0.0
    fav_share = game["favorites"] / game["visits"] if game["visits"] else 0.0
    mult = multiplier_for(slope)
    boost = quality_boost(fav_share, game["avg_session_min"], raw)
    return game["visits"] + FORECAST_DAYS * level * mult * boost


def momentum_projection(game):
    """Momentum look: projected 30-day visits, as a share of the visits
    still needed to reach 100,000.

    The level is the median of the last five raw days, with a last-day
    spike discounted toward the previous days. Growth is the median
    day-to-day log ratio of the last week, capped at +12% a day, and it
    decays by 2% a day into the future, stretched by a persistence
    factor from favorites and session length.
    """
    days = game["daily_visits"]
    n = len(days)
    tail = sorted(days[-5:])
    level = tail[len(tail) // 2] if tail else 0
    if n >= 6:
        # A one-day spike on the final day is not a level: discount it
        # toward the previous days, since spikes fade within days and
        # say nothing about staying power. (The growth ratios below
        # still use the raw days; the median over the week is robust
        # to that single ratio, and discounting it too was tested and
        # did not help on the practice weeks.)
        previous = statistics.median(days[-6:-1])
        if days[-1] > 3 * max(previous, 1):
            level = max(previous, level * 0.5)
    ratios = [math.log(days[i] / days[i - 1])
              for i in range(max(1, n - 7), n)
              if days[i - 1] > 0 and days[i] > 0]
    growth = statistics.median(ratios) if ratios else 0.0
    growth = max(-0.05, min(0.12, growth))
    fav_share = game["favorites"] / game["visits"] if game["visits"] else 0.0
    persist = (1.0 + 6.0 * (fav_share - 0.05)) * (
        1.0 + (game["avg_session_min"] - 13.0) / 10.0
    )
    persist = max(0.5, min(1.6, persist))
    total = 0.0
    current = float(level)
    rate = growth * persist
    for _ in range(FORECAST_DAYS):
        current *= 1.0 + rate
        total += current
        rate *= 0.98
    return total / max(BREAKOUT_LINE - game["visits"], 1)


def drift_ratio(games):
    """Last week's daily visits over the week before, summed."""
    recent = sum(sum(g["daily_visits"][-7:]) for g in games)
    earlier = sum(sum(g["daily_visits"][:7]) for g in games)
    return recent / max(earlier, 1)


def rank_snapshot(snapshot):
    """Return the ranked list of game ids for one snapshot."""
    games = snapshot["games"]
    eligible = [g for g in games if g["visits"] < ELIGIBLE_MAX]
    if not eligible:
        return []

    by_trend = sorted(
        ((trend_projection(g), g["id"]) for g in eligible),
        key=lambda item: (-item[0], item[1]),
    )
    by_momentum = sorted(
        ((momentum_projection(g), g["id"]) for g in eligible),
        key=lambda item: (-item[0], item[1]),
    )
    pos_trend = {gid: i for i, (_, gid) in enumerate(by_trend)}
    pos_momentum = {gid: i for i, (_, gid) in enumerate(by_momentum)}
    ordered = sorted(
        (g["id"] for g in eligible),
        key=lambda gid: (
            TREND_SHARE * pos_trend[gid]
            + (1.0 - TREND_SHARE) * pos_momentum[gid],
            gid,
        ),
    )

    # Nothing-breakout gate: the strongest forecast still falls short
    # of the breakout line while the established games drift down, so
    # the week has no breakout. With no established games in the
    # snapshot there is no platform drift to read, so the gate does
    # not fire.
    established = [g for g in games if g["visits"] >= ELIGIBLE_MAX]
    if established and by_trend[0][0] < BREAKOUT_LINE \
            and drift_ratio(established) < 1.0:
        return []

    # List length follows the kind of week, read off the eligible
    # games' own drift: viral weeks carry many breakouts, quiet weeks
    # few.
    drift = drift_ratio(eligible)
    if drift >= VIRAL_CUT:
        limit = 10
    elif drift >= BUSY_CUT:
        limit = 8
    else:
        limit = 5
    return ordered[: min(limit, MAX_PICKS)]


def find_case(input_dir):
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
    found = find_case(input_dir)
    if found is not None:
        in_path, stem = found
        with open(in_path, "r", encoding="utf-8") as handle:
            snapshot = json.load(handle)
        picks = rank_snapshot(snapshot)
        os.makedirs(output_dir, exist_ok=True)
        out_path = os.path.join(output_dir, stem + ".out")
        with open(out_path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"ranked": picks}, separators=(",", ":")) + "\n")
    else:
        snapshot = json.load(sys.stdin)
        picks = rank_snapshot(snapshot)
        sys.stdout.write(json.dumps({"ranked": picks}, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
