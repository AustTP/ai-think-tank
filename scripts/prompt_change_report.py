"""Show model-facing text changed between two git revisions.

Prompt changes need a before/after eval note (BUSINESS-PROCESSES.md, section 0).
Use this to find them before writing the note:

    python scripts/prompt_change_report.py --base HEAD~1
    python scripts/prompt_change_report.py --base <sha> --head <sha>

The list is the seeded instruction files most often edited. Pass --path to add
another file; nothing here runs the app or evaluates a model.
"""
from __future__ import annotations

import argparse
import subprocess
import sys

DEFAULT_PATHS = (
    'CONSTITUTION.md',
    'world/core/constitution.py',
    'world/village/sim_parts/165__scheduled_items.py',
    'world/village/sim_parts/050_inject_wiki_context.py',
    'world/server/serve_parts/130_run_browser_act_sync.py',
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', default='HEAD~1')
    parser.add_argument('--head', default=None,
                        help='git revision; omit to compare against the working tree')
    parser.add_argument('--path', action='append', default=[],
                        help='additional model-facing path (repeatable)')
    args = parser.parse_args(argv)
    paths = list(DEFAULT_PATHS) + args.path
    cmd = ['git', 'diff', '--unified=2', args.base]
    if args.head:
        cmd.append(args.head)
    cmd.append('--')
    cmd.extend(paths)
    result = subprocess.run(cmd, text=True, capture_output=True)
    if result.returncode:
        print(result.stderr, file=sys.stderr)
        return result.returncode
    if not result.stdout.strip():
        print('No model-facing text changed between those revisions.')
        return 0
    print(result.stdout)
    print('---')
    print('For each change above: name the eval run before and after, or say '
          'plainly that none was run. Keep per-request values out of cached '
          'prompt prefixes.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
