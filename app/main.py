"""HTTP layer. Thin on purpose: validation -> store; store -> results.compute."""
from __future__ import annotations

import html
import json
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import ValidationError

from . import results as R
from .events import EventAdapter
from .store import Store

store = Store()


@asynccontextmanager
async def lifespan(_app):
    store.open()
    yield
    store.close()


app = FastAPI(title="Pigeon race club", lifespan=lifespan)


# ----------------------------------------------------------------------- protocol

@app.post("/events")
async def post_event(request: Request):
    try:
        body = json.loads(await request.body())
        ev = EventAdapter.validate_python(body)
    except (ValueError, ValidationError) as e:
        # 4xx: the sender should not retry a malformed event.
        detail = e.errors(include_url=False) if isinstance(e, ValidationError) else str(e)
        return JSONResponse({"error": "invalid event", "detail": detail}, status_code=422)
    created = store.add(ev)
    return {"status": "accepted" if created else "duplicate"}


def _report(race_id: str) -> R.RaceReport:
    race = store.race(race_id)
    if race is None:
        raise HTTPException(404, f"unknown race {race_id}")
    return R.compute(race, store.timer_events_for_race(race_id), store.ring_events())


@app.get("/races/{race_id}/results")
def race_results(race_id: str):
    return _report(race_id).results


# ------------------------------------------------------------ for people & audit

@app.get("/races/{race_id}/report")
def race_report(race_id: str):
    """Every entered bird with its status and the evidence behind it."""
    rep = _report(race_id)

    def arrival(a):
        return None if a is None else {
            "timer_id": a.timer_id, "seq": a.seq, "ring_seen": a.ring_seen,
            "clock": a.clock.isoformat(), "true_time": a.true_time and a.true_time.isoformat()}

    return {
        "race_id": rep.race_id,
        "release_at": rep.release_at.isoformat(),
        "results": rep.results,
        "birds": [{"ring": b.ring, "loft_id": b.loft_id, "status": b.status,
                   "speed_m_per_min": b.speed_rounded, "flight_seconds": b.flight_seconds,
                   "distance_m": b.distance_m, "note": b.note, "arrival": arrival(b.arrival),
                   "all_arrivals": [arrival(a) for a in b.arrivals]} for b in rep.birds],
        "unmatched_arrivals": [arrival(a) for a in rep.unmatched],
    }


@app.get("/races")
def races():
    return store.races()


@app.get("/timers/{timer_id}")
def timer(timer_id: str):
    return R.timer_audit(store.timer_events(timer_id))


@app.get("/health")
def health():
    return {"ok": True, "events": store.counts()}


# -------------------------------------------------------------------- HTML pages

CSS = """body{font:15px/1.5 system-ui,sans-serif;max-width:980px;margin:24px auto;padding:0 16px}
table{border-collapse:collapse;width:100%;margin:8px 0 20px}td,th{border-bottom:1px solid #ddd;
padding:4px 8px;text-align:left}th{background:#f3f3f3}.flag{color:#b00}.muted{color:#777}"""


def page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(f"<!doctype html><meta charset=utf-8><title>{html.escape(title)}"
                        f"</title><style>{CSS}</style><h1>{html.escape(title)}</h1>{body}")


def table(head, rows) -> str:
    th = "".join(f"<th>{html.escape(str(h))}</th>" for h in head)
    trs = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><tr>{th}</tr>{trs}</table>"


e = lambda v: html.escape("" if v is None else str(v))  # noqa: E731


@app.get("/", response_class=HTMLResponse)
def index():
    rs = sorted(store.races(), key=lambda r: r["release_at"] or "", reverse=True)
    body = "<p class=muted>Results are recomputed from stored events on every view.</p>"
    body += "<h2>Races</h2>" + table(
        ["race", "released", "entries"],
        [[f"<a href='/races/{e(r['race_id'])}'>{e(r['race_id'])}</a>", e(r["release_at"]),
          e(r["entries"])] for r in rs])
    rows = []
    for t in store.timers():
        audit = R.timer_audit(store.timer_events(t))
        flags = sorted({f for c in audit for f in c["flags"]})
        rows.append([f"<a href='/timers/{e(t)}/page'>{e(t)}</a>", len(audit) - 1,
                     f"<span class=flag>{e('; '.join(flags))}</span>"])
    body += "<h2>Timers</h2>" + table(["timer", "power cuts", "flags"], rows)
    return page("Pigeon race club", body)


@app.get("/races/{race_id}", response_class=HTMLResponse)
def race_page(race_id: str):
    rep = _report(race_id)
    fin = sorted([b for b in rep.birds if b.status == "finished"], key=lambda b: -b.speed)
    body = f"<p>Released {e(rep.release_at.isoformat())}. <a href='/'>all races</a></p>"
    body += "<h2>Results</h2>" + table(
        ["#", "ring", "loft", "m/min", "flight", "arrived (true)", "timer clock"],
        [[i + 1, e(b.ring), e(b.loft_id), e(b.speed_rounded),
          e(f"{b.flight_seconds / 60:.1f} min"), e(b.arrival.true_time.isoformat()),
          e(b.arrival.clock.isoformat()) + (" (corrected)" if b.arrival.clock !=
                                            b.arrival.true_time else "")]
         for i, b in enumerate(fin)])
    other = [b for b in rep.birds if b.status != "finished"]
    body += "<h2>Not ranked</h2>" + table(
        ["ring", "loft", "status", "why"],
        [[e(b.ring), e(b.loft_id), e(b.status), e(b.note)] for b in other])
    body += ("<h2>Arrivals of rings not in this race</h2><p class=muted>Often a bird whose "
             "owner forgot to report a ring replacement.</p>") + table(
        ["ring seen", "timer", "seq", "true time"],
        [[e(a.ring_seen), e(a.timer_id), e(a.seq),
          e(a.true_time and a.true_time.isoformat())] for a in rep.unmatched])
    return page(f"Race {race_id}", body)


@app.get("/timers/{timer_id}/page", response_class=HTMLResponse)
def timer_page(timer_id: str):
    audit = R.timer_audit(store.timer_events(timer_id))
    body = "<p><a href='/'>back</a></p>" + table(
        ["cycle", "power_on seq", "judge offsets (s)", "arrivals", "unresolved", "flags"],
        [[c["cycle"], e(c["power_on_seq"]), e(c["checks_s"]), c["arrivals"],
          c["unresolved_arrivals"], f"<span class=flag>{e('; '.join(c['flags']))}</span>"]
         for c in audit])
    return page(f"Timer {timer_id}", body)
