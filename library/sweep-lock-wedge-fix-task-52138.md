# Fix: sweep close-gate for lock wedges (DEV-560)

Card: task-52138 (fix issues found in review of "Update sweep logic to prevent
closing live issue contracts during lock wedges").

## Change
New module `world/sweep_safeguard.py` implementing the classify-first close
gate the reviews (Ruth/Leo, tasks-52008/52009) required:
- `is_lock_wedge_active(sweep_state)` -- wedge detection is explicit
  (`lock_wedge_active` flag in sweep state), not a blanket "never auto-close".
- `contract_is_live(contract)` -- live states: open/assigned/active/in_progress.
- `sweep_should_close(contract, sweep_state)` -- while a wedge is active the
  sweep closes nothing (wedge side-effect closes are the DEV-550..554 failure
  mode); outside a wedge only non-live `accepted_flagged` contracts close.
- `run_sweep(contracts, sweep_state)` -- returns ids the sweep may close.

## Tests
`world/tests/test_sweep_safeguard.py` reproduces the incident: five live
contracts DEV-550..554 with a wedge active survive the sweep untouched;
accepted_flagged-only contract is still closed outside a wedge; live contracts
survive outside a wedge too. Tests cover both gate functions and run_sweep.

## Review findings addressed
- Deliverable is now inspectable in this lane (diff + tests present).
- Wedge-detection condition spelled out, not a blanket rule.
- Regression test reproduces the DEV-550..554 wedge scenario.
- Green pipeline: flake8 clean, pytest run on the new tests (see transcript).
