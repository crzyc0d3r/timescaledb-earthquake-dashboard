"""Seed the quakes hypertable (or a CSV) with a century of earthquakes.

Two sources:

  --usgs         Real events, magnitude >= 4.0, 1900..today, fetched from the
                 USGS FDSN event API in yearly chunks (their per-request cap
                 is 20k rows; M4+ stays under it for every year).
  --synthetic N  Offline generator: N events clustered along a few synthetic
                 fault belts with Gutenberg-Richter magnitudes. No network.

Destination is the DATABASE_URL Postgres (COPY, batched) by default, or a
CSV with --csv-out (which is also what the dashboard's demo mode reads).

Usage:
  python seed.py --synthetic 50000 --csv-out data/sample.csv
  python seed.py --synthetic 200000
  python seed.py --usgs --start-year 1900
"""

from __future__ import annotations

import argparse
import csv
import io
import math
import os
import random
import sys
import time
from datetime import datetime, timedelta, timezone

DB_URL = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:quake@localhost:5432/quakes")
USGS = "https://earthquake.usgs.gov/fdsnws/event/1/query"

COLS = ["event_time", "event_id", "magnitude", "depth_km", "lat", "lon", "region"]

# Coarse tectonic belts (lon, lat, spread_deg, weight) for synthetic data.
BELTS = [
    (140.0, 36.0, 12.0, 0.22),   # Japan / Kuril
    (122.0, 12.0, 10.0, 0.14),   # Philippines / Indonesia
    (-72.0, -30.0, 10.0, 0.16),  # Andes
    (-122.0, 38.0, 8.0, 0.12),   # California / Cascadia
    (28.0, 38.0, 8.0, 0.10),     # Anatolia / Aegean
    (86.0, 28.0, 8.0, 0.10),     # Himalaya
    (-178.0, 52.0, 9.0, 0.10),   # Aleutians
    (46.0, 38.0, 6.0, 0.06),     # Zagros
]


def region_of(lat: float, lon: float) -> str:
    """Coarse, deterministic 30-degree grid cell name, e.g. 'N30E120'."""
    la = int(math.floor(lat / 30.0) * 30)
    lo = int(math.floor(lon / 30.0) * 30)
    return f"{'N' if la >= 0 else 'S'}{abs(la)}{'E' if lo >= 0 else 'W'}{abs(lo)}"


def synthetic_rows(n: int, seed: int = 42, start_year: int = 1900):
    rng = random.Random(seed)
    t0 = datetime(start_year, 1, 1, tzinfo=timezone.utc)
    span = (datetime.now(timezone.utc) - t0).total_seconds()
    weights = [b[3] for b in BELTS]
    for i in range(n):
        lon_c, lat_c, spread, _ = rng.choices(BELTS, weights=weights)[0]
        lat = max(-89.9, min(89.9, rng.gauss(lat_c, spread)))
        lon = ((rng.gauss(lon_c, spread) + 180) % 360) - 180
        # Gutenberg-Richter: exponential tail above magnitude 4.
        mag = min(9.4, 4.0 + rng.expovariate(math.log(10)))
        depth = abs(rng.gauss(35, 60))
        ts = t0 + timedelta(seconds=rng.random() * span)
        yield [ts.isoformat(), f"syn{i:08d}", round(mag, 2), round(depth, 1),
               round(lat, 4), round(lon, 4), region_of(lat, lon)]


def usgs_rows(start_year: int):
    import requests  # imported lazily so offline use needs no extra deps

    this_year = datetime.now(timezone.utc).year
    for year in range(start_year, this_year + 1):
        params = {
            "format": "csv", "minmagnitude": "4.0",
            "starttime": f"{year}-01-01", "endtime": f"{year + 1}-01-01",
            "orderby": "time-asc",
        }
        for attempt in range(3):
            try:
                r = requests.get(USGS, params=params, timeout=120)
                r.raise_for_status()
                break
            except Exception as e:  # noqa: BLE001 - retry then surface
                if attempt == 2:
                    raise
                print(f"  {year}: retrying ({e})", file=sys.stderr)
                time.sleep(5)
        reader = csv.DictReader(io.StringIO(r.text))
        n = 0
        for row in reader:
            try:
                lat, lon = float(row["latitude"]), float(row["longitude"])
                mag = float(row["mag"])
            except (ValueError, KeyError):
                continue
            depth = float(row["depth"]) if row.get("depth") else None
            yield [row["time"], row.get("id", ""), mag, depth,
                   lat, lon, region_of(lat, lon)]
            n += 1
        print(f"  {year}: {n} events")
        time.sleep(0.5)  # be polite to the public API


def write_csv(rows, path: str) -> int:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    n = 0
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLS)
        for row in rows:
            w.writerow(row)
            n += 1
    return n


def copy_into_db(rows) -> int:
    import psycopg2  # lazy: CSV mode must work without the driver

    conn = psycopg2.connect(DB_URL)
    conn.autocommit = False
    cur = conn.cursor()
    total, buf = 0, io.StringIO()

    def flush():
        nonlocal buf, total
        if not buf.tell():
            return
        buf.seek(0)
        cur.copy_expert(
            f"COPY quakes ({', '.join(COLS)}) FROM STDIN WITH (FORMAT csv)", buf)
        conn.commit()
        buf = io.StringIO()

    w = csv.writer(buf)
    for row in rows:
        w.writerow(["" if v is None else v for v in row])
        total += 1
        if total % 50000 == 0:
            flush()
            w = csv.writer(buf)
            print(f"  copied {total} rows ...")
    flush()
    # Backfill both continuous aggregates over all history once.
    conn.autocommit = True
    for cagg in ("quakes_hourly", "quakes_yearly"):
        cur.execute(f"CALL refresh_continuous_aggregate('{cagg}', NULL, NULL)")
    cur.close()
    conn.close()
    return total


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--usgs", action="store_true", help="fetch real USGS events")
    src.add_argument("--synthetic", type=int, metavar="N", help="generate N events")
    ap.add_argument("--start-year", type=int, default=1900)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--csv-out", help="write CSV here instead of Postgres")
    args = ap.parse_args()

    rows = (usgs_rows(args.start_year) if args.usgs
            else synthetic_rows(args.synthetic, args.seed, args.start_year))
    if args.csv_out:
        n = write_csv(rows, args.csv_out)
        print(f"wrote {n} events -> {args.csv_out}")
    else:
        n = copy_into_db(rows)
        print(f"copied {n} events into {DB_URL.rsplit('@', 1)[-1]} "
              f"and refreshed continuous aggregates")


if __name__ == "__main__":
    main()
