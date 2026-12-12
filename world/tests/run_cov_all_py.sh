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
PY_COV_ARGS=(run -p
    --source="world,scripts,health,sandboxes/sb-p1/checkout.py"
    --omit='*/tests/*,scripts/soak_tank.py')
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
"$PY" -m coverage report --fail-under=90
