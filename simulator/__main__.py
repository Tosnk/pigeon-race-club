"""Timer simulator.

  python -m simulator run   --url http://app:8000   # the season, forever (compose service)
  python -m simulator check --url http://localhost:8000 --races 5   # end-to-end check

`run` plays one race after another and sends the faulty stream slowly, like real
timers would. `check` sends adversarial races as fast as possible, then compares
GET /races/{id}/results with the oracle and exits non-zero on any difference.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from datetime import datetime, timedelta, timezone

import httpx

from .model import Season


def log(msg: str) -> None:
    print(f"[sim {datetime.now(timezone.utc):%H:%M:%S}] {msg}", flush=True)


class Sender:
    """POST /events with the retry behaviour the brief describes: on error or timeout
    the same event is sent again (which is exactly why the app must be idempotent)."""

    def __init__(self, url: str, flaky: float = 0.0, seed: int = 0):
        self.client = httpx.Client(base_url=url, timeout=5)
        self.flaky = flaky
        self.rng = random.Random(seed)

    def wait_ready(self, timeout_s: float = 120) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                if self.client.get("/health").status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(1)
        raise SystemExit("app did not become ready")

    def send(self, ev: dict) -> None:
        delay = 0.5
        while True:
            try:
                r = self.client.post("/events", json=ev)
                if self.rng.random() < self.flaky:
                    raise httpx.ReadTimeout("simulated lost response")  # resend anyway
                if r.status_code < 300:
                    return
                if r.status_code < 500:
                    log(f"rejected {r.status_code}: {r.text[:200]}")
                    return
            except httpx.HTTPError:
                pass
            time.sleep(delay)
            delay = min(delay * 2, 10)


def run(args) -> None:
    sender = Sender(args.url, flaky=0.05, seed=args.seed)
    sender.wait_ready()
    # seq must keep growing across simulator restarts: start from wall-clock ms.
    season = Season(seed=args.seed or int(time.time()), seq_base=int(time.time() * 1000))
    while True:
        release = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(hours=6)
        sc = season.race(release)
        log(f"race {sc.race_id}: {len(sc.events)} events; " + "; ".join(sc.notes))
        pause = args.race_seconds / max(len(sc.events), 1)
        for ev in sc.events:
            sender.send(ev)
            time.sleep(pause)
        log(f"race {sc.race_id} delivered; expected winner "
            f"{sc.expected[0] if sc.expected else 'none'}")
        time.sleep(args.gap_seconds)


def check(args) -> int:
    sender = Sender(args.url, flaky=0.1, seed=args.seed)
    sender.wait_ready()
    tag = f"chk{int(time.time())}-"
    season = Season(seed=args.seed, tag=tag)
    failures = 0
    release = datetime(2026, 5, 3, 7, 0, tzinfo=timezone.utc)
    for i in range(args.races):
        sc = season.race(release + timedelta(days=7 * i))
        for ev in sc.events:
            sender.send(ev)
        got = sender.client.get(f"/races/{sc.race_id}/results").json()
        ok = got == sc.expected
        failures += not ok
        log(f"{'OK  ' if ok else 'FAIL'} {sc.race_id}: {len(sc.expected)} finishers, "
            f"{len(sc.events)} events sent ({'; '.join(sc.notes)})")
        if not ok:
            log("expected " + json.dumps(sc.expected))
            log("got      " + json.dumps(got))
    log(f"{args.races - failures}/{args.races} races match the oracle")
    return 1 if failures else 0


def main() -> None:
    p = argparse.ArgumentParser(prog="simulator")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--url", default="http://app:8000")
    r.add_argument("--seed", type=int, default=0)
    r.add_argument("--race-seconds", type=float, default=60)
    r.add_argument("--gap-seconds", type=float, default=30)
    c = sub.add_parser("check")
    c.add_argument("--url", default="http://localhost:8000")
    c.add_argument("--seed", type=int, default=7)
    c.add_argument("--races", type=int, default=5)
    a = p.parse_args()
    if a.cmd == "run":
        run(a)
    else:
        sys.exit(check(a))


if __name__ == "__main__":
    main()
