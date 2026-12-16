# TimescaleDB earthquake dashboard

Explore a century of earthquake data on an interactive 3D globe. The dashboard uses [TimescaleDB](https://github.com/timescale/timescaledb) hypertables, continuous aggregates and compression to serve time-range queries from PostgreSQL.

## The problem it demonstrates

Plain Postgres handles time-series ingest fine — until tables reach hundreds
of millions of rows and every dashboard query rescans history. The DIY fixes
(manual partitions, triggers to route inserts, cron jobs to build aggregate
tables, scripts to retire old partitions) work but become a permanent
engineering tax. TimescaleDB folds that whole layer into the database:

| DIY layer | Replaced by |
| --- | --- |
| Partition creation/retirement tooling | Hypertable chunks (`create_hypertable`) |
| Cron-refreshed aggregate tables | Continuous aggregates + refresh policies |
| Storage decay scripts | Native columnar compression policies |

Everything lives in one short [`sql/schema.sql`](sql/schema.sql); the
dashboard's API never touches the raw table for rollups, and `bench.py`
shows the difference directly.

## Code map

| File | Responsibility |
| --- | --- |
| [`docker-compose.yml`](docker-compose.yml) | One-container TimescaleDB (Postgres 16) with a named volume and healthcheck. |
| [`sql/schema.sql`](sql/schema.sql) | The whole storage story: `quakes` hypertable, hourly + yearly continuous aggregates, refresh policies, compression policy. |
| [`seed.py`](seed.py) | Data loader: real USGS events (M4+, 1900→today, fetched per-year) or an offline synthetic generator; COPYs into Postgres or writes a CSV. |
| [`app.py`](app.py) | Flask JSON API (`/api/summary`, `/api/timeline`, `/api/regions`, `/api/quakes`) reading the aggregates; also a zero-database demo mode (`APP_DEMO=1`) that serves the same API from a CSV. |
| [`static/index.html`](static/index.html) | Single-file dashboard: Three.js globe with drag/zoom, year-range + magnitude sliders, yearly-activity sparkline, busiest-regions table. |
| [`bench.py`](bench.py) | Best-of-N timings of the two dashboard rollups against the raw hypertable vs the continuous aggregates. |

## Architecture

![TimescaleDB earthquake dashboard · Architecture and data flow](docs/architecture.svg)

## Run it

```bash
docker compose up -d                      # TimescaleDB on :5432
pip install -r requirements.txt

# schema, then data (pick one source)
docker exec -i quakes-db psql -U postgres -d quakes < sql/schema.sql
python seed.py --usgs                     # real events, needs network (~min)
python seed.py --synthetic 500000        # offline, instant

python app.py                             # http://127.0.0.1:8000
python bench.py                           # raw table vs continuous aggregates
```

`DATABASE_URL` overrides the default
`postgresql://postgres:quake@localhost:5432/quakes`.

### No Docker? Demo mode

The UI and API run entirely from a CSV — handy for a quick look:

```bash
python seed.py --synthetic 50000 --csv-out data/sample.csv
APP_DEMO=1 python app.py
```

## Notes

- Managed TimescaleDB (e.g. [Tiger Cloud](https://www.tigerdata.com), whose
  [CLI](https://cli.tigerdata.com) can provision instances straight from a
  coding agent via MCP) drops the Docker step; point `DATABASE_URL` at the
  service and everything else is identical.
- Earthquake data: [USGS FDSN event API](https://earthquake.usgs.gov/fdsnws/event/1/).
- The synthetic generator follows a Gutenberg–Richter magnitude law along a
  few coarse fault belts, so demo data looks plausibly seismic.
