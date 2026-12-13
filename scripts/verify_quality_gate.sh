#!/usr/bin/env bash
# Verify the local quality gate before a change goes to review.
#
# Runs the same four Python steps the sandbox pipeline runs (flake8, mypy,
# bandit, pytest with aggregate coverage) plus the JS steps, and prints a
# single GREEN/RED verdict. Coverage is measured in TOTAL across the whole
# workspace, so the threshold is only met by the project as a whole.
#
# Nothing here lowers a threshold or rewrites a test: --cov-fail-under=90 is
# the project rule, and a red step is reported as red.
set -u

fail=0

step() { printf '\n=== %s ===\n' "$1"; }

record() {
    status=$1
    label=$2
    if [ "$status" -ne 0 ]; then
        fail=1
        printf 'FAIL: %s (exit %s)\n' "$label" "$status"
    else
        printf 'ok: %s\n' "$label"
    fi
}

step "flake8"
python -m flake8 .
record $? "flake8"

step "mypy"
python -m mypy .
record $? "mypy"

step "bandit"
python -m bandit -r . -q
record $? "bandit"

step "pytest + aggregate coverage (threshold 90%)"
python -m pytest -q --cov=. --cov-report=term-missing --cov-fail-under=90
record $? "pytest --cov-fail-under=90"

step "node --check (JS syntax)"
js_fail=0
while IFS= read -r jsfile; do
    if ! node --check "$jsfile"; then
        js_fail=1
        printf 'syntax error: %s\n' "$jsfile"
    fi
done < <(find . -path ./node_modules -prune -o \( -name '*.js' -o -name '*.mjs' \) -print)
record "$js_fail" "node --check"

step "node --test (JS unit tests)"
js_tests=$(find . -path ./node_modules -prune -o -name '*.test.mjs' -print)
if [ -n "$js_tests" ]; then
    # shellcheck disable=SC2086
    node --test $js_tests
    record $? "node --test"
else
    printf 'no *.test.mjs files present; JS test step skipped\n'
fi

printf '\n=== summary ===\n'
if [ "$fail" -ne 0 ]; then
    printf 'QUALITY GATE: RED -- do not mark the card ready for review\n'
    exit 1
fi
printf 'QUALITY GATE: GREEN -- tests pass, coverage >= 90%%, flake8 clean\n'
