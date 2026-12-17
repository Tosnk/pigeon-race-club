"""Postgres storage: one append-only table of raw events.

We store what timers and people said, not what we concluded. Results are computed from
these rows on read (see app/results.py), so a late clock_check or ring_replaced fixes
past results automatically and nothing needs migrating when a rule changes.
"""
from __future__ import annotations

import json
import os
import time

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .events import EventAdapter, dedup_key

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id          BIGSERIAL PRIMARY KEY,
    dedup_key   TEXT NOT NULL UNIQUE,
    type        TEXT NOT NULL,
    race_id     TEXT,
    timer_id    TEXT,
    seq         BIGINT,
    payload     JSONB NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS events_race_idx  ON events (race_id, type);
CREATE INDEX IF NOT EXISTS events_timer_idx ON events (timer_id, seq);
CREATE INDEX IF NOT EXISTS events_type_idx  ON events (type);
"""


class Store:
    def __init__(self, dsn: str | None = None):
        dsn = dsn or os.environ.get(
            "DATABASE_URL", "postgresql://pigeons:pigeons@localhost:5432/pigeons")
        self.pool = ConnectionPool(dsn, min_size=1, max_size=10, open=False,
                                   kwargs={"row_factory": dict_row})

    def open(self, wait_s: float = 60):
        deadline = time.monotonic() + wait_s
        while True:
            try:
                self.pool.open(wait=True, timeout=5)
                with self.pool.connection() as c:
                    c.execute(SCHEMA)
                return
            except Exception:
                if time.monotonic() > deadline:
                    raise
                time.sleep(1)

    def close(self):
        self.pool.close()

    # ------------------------------------------------------------------ writes

    def add(self, ev) -> bool:
        """Store an event. Returns False if it is a duplicate (already stored)."""
        payload = ev.model_dump(mode="json")
        with self.pool.connection() as c:
            row = c.execute(
                """INSERT INTO events (dedup_key, type, race_id, timer_id, seq, payload)
                   VALUES (%s, %s, %s, %s, %s, %s)
                   ON CONFLICT (dedup_key) DO NOTHING RETURNING id""",
                (dedup_key(ev), ev.type, getattr(ev, "race_id", None),
                 getattr(ev, "timer_id", None), getattr(ev, "seq", None),
                 json.dumps(payload)),
            ).fetchone()
        return row is not None

    # ------------------------------------------------------------------- reads

    @staticmethod
    def _parse(rows):
        return [EventAdapter.validate_python(r["payload"]) for r in rows]

    def race(self, race_id: str):
        with self.pool.connection() as c:
            rows = c.execute(
                "SELECT payload FROM events WHERE type='race' AND race_id=%s "
                "ORDER BY id DESC LIMIT 1", (race_id,)).fetchall()
        return self._parse(rows)[0] if rows else None

    def timer_events_for_race(self, race_id: str):
        """All events of every timer that recorded an arrival for this race, in id order
        (first stored copy of a (timer, seq) comes first)."""
        with self.pool.connection() as c:
            rows = c.execute(
                """SELECT payload FROM events WHERE timer_id IN (
                       SELECT DISTINCT timer_id FROM events
                       WHERE type='arrival' AND race_id=%s)
                   ORDER BY id""", (race_id,)).fetchall()
        return self._parse(rows)

    def ring_events(self):
        with self.pool.connection() as c:
            rows = c.execute(
                "SELECT payload FROM events WHERE type='ring_replaced' ORDER BY id").fetchall()
        return self._parse(rows)

    def races(self):
        with self.pool.connection() as c:
            return c.execute(
                """SELECT DISTINCT ON (race_id) race_id,
                          payload->>'release_at' AS release_at,
                          jsonb_array_length(payload->'entries') AS entries
                   FROM events WHERE type='race' ORDER BY race_id, id DESC""").fetchall()

    def timers(self):
        with self.pool.connection() as c:
            return [r["timer_id"] for r in c.execute(
                "SELECT DISTINCT timer_id FROM events WHERE timer_id IS NOT NULL "
                "ORDER BY timer_id").fetchall()]

    def timer_events(self, timer_id: str):
        with self.pool.connection() as c:
            rows = c.execute("SELECT payload FROM events WHERE timer_id=%s ORDER BY id",
                             (timer_id,)).fetchall()
        return self._parse(rows)

    def counts(self):
        with self.pool.connection() as c:
            return {r["type"]: r["n"] for r in c.execute(
                "SELECT type, count(*) AS n FROM events GROUP BY type").fetchall()}
