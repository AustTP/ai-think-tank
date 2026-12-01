# Systemd reference units

The live units on the VM: /etc/systemd/system/think-tank{,-db-backup,-restart,-daily-restart,-sim-watchdog}.{service,timer},
plus /etc/think-tank.env (TANK_HOST) and the SearXNG container.

These reference copies exist so install_tank.sh can stand up a fresh VM
(it copies library/projects/systemd/* into /etc/systemd/system).

History: moved to the private repo 2026-11-18 ("Provision drift bake-in"),
accidentally deleted by the manifest rsync 2026-11-30 (f0510a6, --delete vs
a dir absent in the live library), restored same day (8bea176).

think-tank.env carries TANK_HOST (the Tailscale IP the server binds).

## sim-watchdog (external liveness)

`think-tank-sim-watchdog.timer` runs `scripts/sim_liveness.py --restart` every
minute. The sim writes `/tmp/think-tank-sim-heartbeat.json` at every tick
phase; a tick stale for 300s means the in-process watchdog is stuck inside
the same loop, so the oneshot restarts the service from OUTSIDE it.

For maintenance that legitimately pauses ticks, touch
`/tmp/think-tank-sim-watchdog-pause` (the check exits cleanly while it
exists) and remove it afterwards; a restart is not attempted in that window.
Override the heartbeat path with THINK_TANK_SIM_HEARTBEAT in /etc/think-tank.env
if an install needs a different location.
