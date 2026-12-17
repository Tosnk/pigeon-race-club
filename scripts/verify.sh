#!/usr/bin/env bash
# End-to-end check on a running stack (or starts it). Everything runs inside Docker,
# so the host needs nothing but Docker.
#   1. unit + property tests
#   2. adversarial races over HTTP vs the oracle (duplicates, shuffled order, late
#      batches, power cuts, ring replacements, lost responses that get re-sent)
#   3. persistence: results survive `docker compose down` + `up`
set -euo pipefail
cd "$(dirname "$0")/.."
dc() { docker compose "$@"; }

echo "== build & start"
dc up -d --build --wait app db

echo "== 1. tests"
dc run --rm tests

echo "== 2. adversarial races over HTTP"
dc run --rm --no-deps simulator python -m simulator check --url http://app:8000 --races 6

echo "== 3. persistence across down/up"
race=$(dc exec -T app python -c "import json,urllib.request as u;r=json.load(u.urlopen('http://localhost:8000/races'));print(sorted(x['race_id'] for x in r if x['race_id'].startswith('chk'))[-1])")
before=$(dc exec -T app python -c "import urllib.request as u;print(u.urlopen('http://localhost:8000/races/$race/results').read().decode())")
dc down
dc up -d --wait app db
after=$(dc exec -T app python -c "import urllib.request as u;print(u.urlopen('http://localhost:8000/races/$race/results').read().decode())")
[ "$before" = "$after" ] && [ "$before" != "[]" ] || { echo "FAIL: $race changed after restart"; exit 1; }
echo "OK  $race results identical after down/up"
dc up -d   # bring the simulator back
echo "== all checks passed"
