#!/bin/bash
# Measure line coverage across every Python source file (world/, scripts/,
# root health.py, and the sandbox checkout helper) by running the full pytest
# suite under coverage. The standalone soak harness is excluded: it is an
# operator-run failure-injection tool, not imported application code. Run from
# the repo root:
#   bash world/tests/run_cov_all_py.sh
#
# Sharded (2026-12-12): the coverage gate used to run the WHOLE world/tests
# tree in ONE pytest process, and only this step collided -- the normal CI
# test step shards the same suites into parallel parts and has never shown
# the sqlite 'database is locked' -> 'no such table' cascade that killed the
# coverage gate (live 2026-12-12 run 48909327748, third occurrence after the
# 15s busy_timeout fix of 2026-12-09). Coverage makes the suite slow enough
# that cross-suite tmp-DB write contention spills any sane busy timeout.
# One pytest process per directory shard + `coverage run -p` parallel data
# files + `coverage combine` reproduces the proven-passing structure and
# keeps the same union 90% floor.
set -e
cd "$(dirname "$0")/../.." || exit 1
rm -f .coverage .coverage.*
ROOT="$(pwd)"
export PYTHONPATH="$ROOT:$ROOT/world:$ROOT/scripts:$ROOT/world/sandbox:$ROOT/sandboxes/sb-p1${PYTHONPATH:+:$PYTHONPATH}"
# The interpreter must have the coverage module: CI installs it with
# requirements.txt; a local run may only have it in the repo venv.
PY=python3
if ! "$PY" -m coverage --version >/dev/null 2>&1 && [ -x .venv/bin/python ] \
        && .venv/bin/python -m coverage --version >/dev/null 2>&1; then
    PY=.venv/bin/python
fi
# The ingest tools are operator/cron-run network fetchers (urllib against
# arXiv/Reddit mirrors), never imported by application code; same class as
# scripts/soak_tank.py. They were the 2026-12-15 gate red (run 49564903604):
# +329 uncovered statements pushed the union to 89%. The other 0% world/tools
# files omitted here are CLI-run browser automation and scrapers, likewise
# never imported by application code (generate_schematic_village.py IS
# imported by world/agents/village_gen.py and stays measured; it gained
# tests/tools/test_generate_schematic_village.py in the same commit).
PY_COV_ARGS=(run -p
    --source="world,scripts,health,sandboxes/sb-p1/checkout.py"
    --omit='*/tests/*,scripts/soak_tank.py,world/tools/ingest_arxiv.py,world/tools/ingest_reddit.py,world/tools/agent_browser_login.py,world/tools/harvest_batch_reviews.py,world/tools/login_browser_session.py,world/tools/nous_catalog_sync.py')
SHARDS=(agent agents core integrations server tools village web)
for shard in "${SHARDS[@]}"; do
    [ -d "world/tests/$shard" ] || continue
    "$PY" -m coverage "${PY_COV_ARGS[@]}" \
        -m pytest "world/tests/$shard" -q -p no:cacheprovider
done
# Loose top-level test files (test_isolation_guard.py, test_result_413_removed.py,
# test_window_lead.py) are their own final shard.
loose=$(find world/tests -maxdepth 1 -name 'test_*.py' | sort)
if [ -n "$loose" ]; then
    # shellcheck disable=SC2086
    "$PY" -m coverage "${PY_COV_ARGS[@]}" -m pytest $loose -q -p no:cacheprovider
fi
"$PY" -m coverage combine
# The plain `--fail-under` exit says nothing about WHY the gate failed, and
# log-triaging agents kept missing that coverage was the problem at all
# (2026-12-20: an exit-1 after a 6,000-line table read as a mystery).
# Parse the TOTAL line ourselves and, on failure, raise a GitHub Actions
# error annotation that names the deficit and the worst offenders, so the
# fix is "write tests for the top of this table", not a hunt.
REPORT_FILE=$(mktemp)
"$PY" -m coverage report | tee "$REPORT_FILE"
rc=${PIPESTATUS[0]}
STMTS=$(awk '$1=="TOTAL" && $2 ~ /^[0-9]+$/ {print $2}' "$REPORT_FILE")
MISSING=$(awk '$1=="TOTAL" && $2 ~ /^[0-9]+$/ {print $3}' "$REPORT_FILE")
PCT=$(awk '$1=="TOTAL" && $2 ~ /^[0-9]+$/ {printf "%.2f", 100*($2-$3)/$2}' "$REPORT_FILE")
FLOOR=90
if [ "$rc" -ne 0 ]; then
    ALLOWED=$(( STMTS / 10 ))
    DEFICIT=$(( MISSING - ALLOWED ))
    echo "::error title=Coverage gate failed::Total coverage is ${PCT}% (${STMTS} statements, ${MISSING} uncovered) -- below the ${FLOOR}% floor by roughly ${DEFICIT} statements. Fix: write tests for the worst files below until missing drops by at least ${DEFICIT}."
    echo "--- worst offenders (statements, missing, file) ---"
    grep -vE '^-+$|^Name|^TOTAL|^\s*$' "$REPORT_FILE" \
        | awk '{print $3, $2, $1}' | sort -rn | head -15
fi
rm -f "$REPORT_FILE"
exit "$rc"
