# Operator-side tier refresh runner: exec the serve_parts exactly like
# serve.py does, then run one logged tier re-pick in a fresh process.
# Usage: python3 tools/run_tier_refresh.py "<reason>"
import asyncio
import os
import sys

_here = os.path.dirname(os.path.abspath(__file__))
_world = os.path.join(os.path.dirname(_here), 'world')
_parts = os.path.join(_world, 'server', 'serve_parts')
for _p in (_world, _parts):
    if _p not in sys.path:
        sys.path.insert(0, _p)
for _fn in sorted(f for f in os.listdir(_parts) if f.endswith('.py')):
    _target = os.path.join(_parts, _fn)
    with open(_target, encoding='utf-8') as _fh:
        exec(compile(_fh.read(), _target, 'exec'))

reason = sys.argv[1] if len(sys.argv) > 1 else 'operator manual re-pick'
# F821 is a false positive: the name is defined by
# 020_backup_think_tank_db.py above, exec'd into this shared
# namespace like serve.py does. Deleting the line would break
# the runner.
fresh, changed = asyncio.run(
    _tier_refresh_logged(reason))  # noqa: F821
print('refresh result:',
      {b: m['id'] for b, m in fresh.items()},
      'changed:', changed)
