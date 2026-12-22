# Systemd reference units

The live units on the VM: /etc/systemd/system/think-tank{,-db-backup,-restart,-daily-restart,-sim-watchdog,-watchdog}.{service,timer},
plus /etc/think-tank.env (TANK_HOST) and the SearXNG container.

`think-tank-watchdog.{service,timer}` + `think-tank-watchdog.sh` (added
2026-12-22) are the HTTP watchdog pair; the script's live home is
/usr/local/bin/think-tank-watchdog.sh, not /etc. A probe failing 2 minutes
twice in a row is worth checking by hand before trusting "all quiet".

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

## http-watchdog (external chief-of-staff lite)

`think-tank-watchdog.timer` runs `/usr/local/bin/think-tank-watchdog.sh` every
2 minutes: probes the tank URL, restarts the service after 3 consecutive
failures, alerts to Telegram, and pauses auto-restart after 3 restarts in
an hour (crash-loop guard). State lives in /home/ubuntu/.cache/
(think-tank-watchdog.failures / .restarts) because the unit runs as
User=ubuntu and /run is root-owned -- the original /run paths 403'd
silently, the failure streak never accumulated, and the guard never
engaged (found 2026-12-22).

Maintenance windows that deliberately stop the tank (OS upgrade, fleet
migration) must pause BOTH watchdogs or the sim-watchdog will restart the
tank mid-procedure (21:40 2026-12-22): `systemctl stop
think-tank-watchdog.timer` plus `touch /tmp/think-tank-sim-watchdog-pause`.
/home/ubuntu/upgrade-26.04/run-upgrade.sh now does this automatically and
both exit paths re-arm.
