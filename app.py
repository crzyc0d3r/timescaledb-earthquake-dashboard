"""Flask API + static dashboard over the quakes hypertable.

Endpoints (all JSON):
  /api/summary                     totals + year range + region count
  /api/timeline                    yearly buckets (continuous aggregate)
  /api/regions?year_from&year_to   hourly-cagg rollup per region
  /api/quakes?year_from&year_to&min_mag&limit
                                   raw events for the globe (capped)

Modes:
  default    reads Postgres/TimescaleDB at DATABASE_URL
  APP_DEMO=1 loads data/sample.csv into memory instead -- lets the UI run
             with no database at all (generate the CSV with seed.py).
"""

from __future__ import annotations

import csv
import os
from collections import defaultdict
from datetime import datetime

from flask import Flask, jsonify, request, send_from_directory

DB_URL = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:quake@localhost:5432/quakes")
DEMO = os.environ.get("APP_DEMO") == "1"
DEMO_CSV = os.environ.get("DEMO_CSV", os.path.join("data", "sample.csv"))

app = Flask(__name__, static_folder="static")
_demo_rows: list[dict] = []


# --------------------------------------------------------------- demo mode
def _load_demo() -> None:
    with open(DEMO_CSV, newline="") as f:
        for row in csv.DictReader(f):
            _demo_rows.append({
                "t": datetime.fromisoformat(row["event_time"]),
                "mag": float(row["magnitude"]),
                "lat": float(row["lat"]), "lon": float(row["lon"]),
                "region": row["region"],
            })
    _demo_rows.sort(key=lambda r: r["t"])


def _years(a=None, b=None):
    y0 = int(a) if a else 1900
    y1 = int(b) if b else datetime.now().year
    return y0, y1


# ----------------------------------------------------------------- queries
def q_summary():
    if DEMO:
        years = [r["t"].year for r in _demo_rows]
        return {"n_events": len(_demo_rows),
                "year_min": min(years), "year_max": max(years),
                "n_regions": len({r["region"] for r in _demo_rows}),
                "mode": "demo-csv"}
    row = _one("""SELECT count(*), extract(year FROM min(event_time))::int,
                         extract(year FROM max(event_time))::int,
                         count(DISTINCT region) FROM quakes""")
    return {"n_events": row[0], "year_min": row[1], "year_max": row[2],
            "n_regions": row[3], "mode": "timescaledb"}


def q_timeline():
    if DEMO:
        agg = defaultdict(lambda: [0, 0.0, 0.0])
        for r in _demo_rows:
            a = agg[r["t"].year]
            a[0] += 1
            a[1] += r["mag"]
            a[2] = max(a[2], r["mag"])
        return [{"year": y, "n": a[0], "avg_mag": round(a[1] / a[0], 2),
                 "max_mag": a[2]} for y, a in sorted(agg.items())]
    rows = _all("""SELECT extract(year FROM bucket)::int AS year,
                          sum(n_events)::int, avg(avg_mag), max(max_mag)
                   FROM quakes_yearly GROUP BY 1 ORDER BY 1""")
    return [{"year": r[0], "n": r[1], "avg_mag": round(float(r[2]), 2),
             "max_mag": float(r[3])} for r in rows]


def q_regions(y0: int, y1: int):
    if DEMO:
        agg = defaultdict(lambda: [0, 0.0])
        for r in _demo_rows:
            if y0 <= r["t"].year <= y1:
                a = agg[r["region"]]
                a[0] += 1
                a[1] = max(a[1], r["mag"])
        top = sorted(agg.items(), key=lambda kv: -kv[1][0])[:12]
        return [{"region": k, "n": a[0], "max_mag": a[1]} for k, a in top]
    rows = _all("""SELECT region, sum(n_events)::int AS n, max(max_mag)
                   FROM quakes_hourly
                   WHERE bucket >= make_date(%s,1,1)
                     AND bucket <  make_date(%s,1,1)
                   GROUP BY region ORDER BY n DESC LIMIT 12""", (y0, y1 + 1))
    return [{"region": r[0], "n": r[1], "max_mag": float(r[2])} for r in rows]


def q_quakes(y0: int, y1: int, min_mag: float, limit: int):
    if DEMO:
        out = [r for r in _demo_rows
               if y0 <= r["t"].year <= y1 and r["mag"] >= min_mag]
        step = max(1, len(out) // limit)
        return [{"t": r["t"].isoformat(), "mag": r["mag"],
                 "lat": r["lat"], "lon": r["lon"]} for r in out[::step][:limit]]
    rows = _all("""SELECT event_time, magnitude, lat, lon FROM quakes
                   WHERE event_time >= make_date(%s,1,1)
                     AND event_time <  make_date(%s,1,1)
                     AND magnitude >= %s
                   ORDER BY magnitude DESC LIMIT %s""",
                (y0, y1 + 1, min_mag, limit))
    return [{"t": r[0].isoformat(), "mag": float(r[1]),
             "lat": float(r[2]), "lon": float(r[3])} for r in rows]


# ------------------------------------------------------------ db plumbing
def _conn():
    import psycopg2
    return psycopg2.connect(DB_URL)


def _all(sql: str, params=None):
    with _conn() as c, c.cursor() as cur:
        cur.execute(sql, params or ())
        return cur.fetchall()


def _one(sql: str, params=None):
    return _all(sql, params)[0]


# ------------------------------------------------------------------ routes
@app.get("/")
def index():
    return send_from_directory("static", "index.html")


@app.get("/api/summary")
def api_summary():
    return jsonify(q_summary())


@app.get("/api/timeline")
def api_timeline():
    return jsonify(q_timeline())


@app.get("/api/regions")
def api_regions():
    y0, y1 = _years(request.args.get("year_from"), request.args.get("year_to"))
    return jsonify(q_regions(y0, y1))


@app.get("/api/quakes")
def api_quakes():
    y0, y1 = _years(request.args.get("year_from"), request.args.get("year_to"))
    min_mag = float(request.args.get("min_mag", 4.0))
    limit = min(int(request.args.get("limit", 4000)), 20000)
    return jsonify(q_quakes(y0, y1, min_mag, limit))


if DEMO:
    _load_demo()

if __name__ == "__main__":
    print(f"mode: {'demo CSV (' + DEMO_CSV + ')' if DEMO else DB_URL.rsplit('@', 1)[-1]}")
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 8000)))
