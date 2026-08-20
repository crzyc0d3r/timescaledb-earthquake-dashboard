"""Measure what the continuous aggregates actually buy you.

Runs the dashboard's two heaviest questions twice each --

  A. yearly event counts + avg magnitude over ALL history
  B. per-region totals inside a year window

-- once against the raw hypertable and once against the matching continuous
aggregate, and prints timings. On a seeded table the aggregate answers in
milliseconds regardless of row count, because it reads pre-computed buckets
instead of rescanning history.

Usage: python bench.py [--runs 3]
"""

from __future__ import annotations

import argparse
import os
import time

import psycopg2

DB_URL = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:quake@localhost:5432/quakes")

PAIRS = [
    ("A. century timeline",
     """SELECT date_trunc('year', event_time) AS y, count(*), avg(magnitude)
        FROM quakes GROUP BY y ORDER BY y""",
     """SELECT bucket, n_events, avg_mag
        FROM quakes_yearly ORDER BY bucket"""),
    ("B. regions in 1990-2010",
     """SELECT region, count(*) AS n
        FROM quakes
        WHERE event_time >= '1990-01-01' AND event_time < '2011-01-01'
        GROUP BY region ORDER BY n DESC LIMIT 12""",
     """SELECT region, sum(n_events)::bigint AS n
        FROM quakes_hourly
        WHERE bucket >= '1990-01-01' AND bucket < '2011-01-01'
        GROUP BY region ORDER BY n DESC LIMIT 12"""),
]


def timed(cur, sql: str, runs: int) -> float:
    best = float("inf")
    for _ in range(runs):
        t0 = time.perf_counter()
        cur.execute(sql)
        cur.fetchall()
        best = min(best, time.perf_counter() - t0)
    return best


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--runs", type=int, default=3, help="best-of-N timing")
    args = ap.parse_args()

    with psycopg2.connect(DB_URL) as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM quakes")
        n = cur.fetchone()[0]
        print(f"quakes rows: {n:,}\n")
        print(f"{'query':<28}{'raw table':>12}{'aggregate':>12}{'speedup':>10}")
        for name, raw_sql, cagg_sql in PAIRS:
            raw = timed(cur, raw_sql, args.runs)
            agg = timed(cur, cagg_sql, args.runs)
            print(f"{name:<28}{raw * 1000:>10.1f}ms{agg * 1000:>10.1f}ms"
                  f"{raw / max(agg, 1e-9):>9.1f}x")


if __name__ == "__main__":
    main()
