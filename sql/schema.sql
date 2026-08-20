-- Time-series schema for a century of earthquakes on TimescaleDB.
--
-- Everything a hand-rolled "big Postgres" setup needs custom tooling for --
-- partition creation/retirement, aggregate refresh pipelines, storage decay
-- -- is declared here in four short blocks: a hypertable, two continuous
-- aggregates with refresh policies, and a compression policy.

CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE IF NOT EXISTS quakes (
    event_time  TIMESTAMPTZ      NOT NULL,
    event_id    TEXT,
    magnitude   DOUBLE PRECISION NOT NULL,
    depth_km    DOUBLE PRECISION,
    lat         DOUBLE PRECISION NOT NULL,
    lon         DOUBLE PRECISION NOT NULL,
    region      TEXT             NOT NULL
);

-- Hypertable: automatic time partitioning ("chunks"), no cron jobs, no
-- inheritance triggers, no manual partition boundary maintenance.
SELECT create_hypertable('quakes', 'event_time',
                         chunk_time_interval => INTERVAL '365 days',
                         if_not_exists => TRUE);

CREATE INDEX IF NOT EXISTS quakes_region_time_idx
    ON quakes (region, event_time DESC);
CREATE INDEX IF NOT EXISTS quakes_mag_idx
    ON quakes (magnitude);

-- Continuous aggregate #1: hourly activity per region (the dashboard's
-- drill-down view). Incrementally maintained by the refresh policy below;
-- queries against it skip the raw table entirely.
CREATE MATERIALIZED VIEW IF NOT EXISTS quakes_hourly
WITH (timescaledb.continuous) AS
SELECT time_bucket('1 hour', event_time) AS bucket,
       region,
       count(*)        AS n_events,
       avg(magnitude)  AS avg_mag,
       max(magnitude)  AS max_mag
FROM quakes
GROUP BY bucket, region
WITH NO DATA;

-- Continuous aggregate #2: yearly rollup for the century-long timeline.
CREATE MATERIALIZED VIEW IF NOT EXISTS quakes_yearly
WITH (timescaledb.continuous) AS
SELECT time_bucket('365 days', event_time) AS bucket,
       count(*)        AS n_events,
       avg(magnitude)  AS avg_mag,
       max(magnitude)  AS max_mag
FROM quakes
GROUP BY bucket
WITH NO DATA;

-- Keep both aggregates fresh automatically as new rows land.
SELECT add_continuous_aggregate_policy('quakes_hourly',
    start_offset      => INTERVAL '7 days',
    end_offset        => INTERVAL '1 hour',
    schedule_interval => INTERVAL '1 hour',
    if_not_exists     => TRUE);

SELECT add_continuous_aggregate_policy('quakes_yearly',
    start_offset      => INTERVAL '1095 days',
    end_offset        => INTERVAL '1 day',
    schedule_interval => INTERVAL '1 day',
    if_not_exists     => TRUE);

-- Columnar-compress chunks older than a year: order by time within segments
-- keyed by region, which is exactly how the dashboard reads them.
ALTER TABLE quakes SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'region',
    timescaledb.compress_orderby   = 'event_time DESC'
);

SELECT add_compression_policy('quakes', INTERVAL '365 days',
                              if_not_exists => TRUE);
