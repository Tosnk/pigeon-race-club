# Instructions for AI agents

These are the rules every coding agent (Claude Code, Codex, Cursor, ...) follows in
this repository. Humans can read them too: they are the project's working agreement.

## What this project is

A season app for a pigeon racing club. Lofts have electronic timers that send events;
the app stores every event and computes race results on demand. The protocol is fixed
by the brief (`docs/brief-original.html`, summarised in `README.md`). **Never change the
wire format** of `POST /events` or `GET /races/{race_id}/results`: an external checker
compares our output with known answers.

## Map

| Path | What |
|------|------|
| `app/results.py` | Pure function: events -> results. No I/O. **All race rules live here.** |
| `app/events.py` | Pydantic models for the five event types, dedup keys. |
| `app/store.py` | Postgres: append-only `events` table, idempotent insert. |
| `app/main.py` | FastAPI routes, HTML pages. Thin. |
| `simulator/` | Ground-truth race generator + HTTP sender + checker. |
| `tests/` | Unit tests for rules, property tests against the generator. |
| `scripts/verify.sh` | End-to-end check against the running stack. |
| `docs/DECISIONS.md` | Why things are the way they are. Read before changing a rule. |
| `docs/ASSUMPTIONS.md` | What the brief does not say and what we chose. |

## Rules for changes

1. **Results are derived, never stored.** Events are the source of truth; results are
   recomputed on every read. That is what makes out-of-order, late and duplicate events
   harmless. Do not add a "results" table or incremental state without an ADR.
2. **Every rule change gets a test first** in `tests/test_results.py` that shows the
   scenario in plain words (see existing tests for style). Then change `app/results.py`.
3. **Order independence is an invariant.** `tests/test_property.py` shuffles and duplicates
   events and asserts identical output. Never weaken it.
4. Keep `results.py` free of I/O, clocks (`datetime.now`) and randomness.
5. Exact arithmetic: times as `datetime`, speeds as `Fraction`, round half-up only at the
   output boundary. No floats inside the computation.
6. If the brief is silent, decide, then add a line to `docs/ASSUMPTIONS.md`.
7. If a decision is non-obvious or hard to reverse, add an entry to `docs/DECISIONS.md`.

## How to run and check

```bash
docker compose up -d --build          # app on :8000, db, simulator
docker compose run --rm tests         # unit + property tests (no running app needed)
./scripts/verify.sh                   # end-to-end: adversarial scenario over HTTP
```

Definition of done for any change: tests pass, `verify.sh` passes, docs updated if a rule
or assumption changed. Commit in small steps with a message that says *why*.
