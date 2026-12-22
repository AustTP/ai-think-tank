"""Triage a failed GitHub Actions CI run.

Reads the JSON payload shape used by the Actions API for a run
(``jobs`` -> ``steps`` with ``name``/``conclusion`` fields) and produces
a small structured triage report: which jobs failed, which step inside
each job failed, and a one-line summary a reviewer can paste into a
card. Nothing here invents a conclusion: a job with no failed step is
reported as "job-level failure, no failing step recorded".
"""
from __future__ import annotations

TERMINAL_OK = {'success', 'skipped', 'neutral'}


def _failed_steps(job):
    steps = []
    for step in job.get('steps') or []:
        if not isinstance(step, dict):
            continue
        conclusion = str(step.get('conclusion') or '')
        if conclusion and conclusion not in TERMINAL_OK:
            steps.append({
                'name': str(step.get('name') or 'unnamed step'),
                'conclusion': conclusion,
            })
    return steps


def failed_jobs(run):
    """Return the failing jobs of a run payload as dicts.

    A job counts as failed when its conclusion is set and is not a
    success-shaped value. A cancelled/failed job with no recorded failed
    step still appears, with an empty step list.
    """
    jobs = []
    for job in run.get('jobs') or []:
        if not isinstance(job, dict):
            continue
        conclusion = str(job.get('conclusion') or '')
        if not conclusion or conclusion in TERMINAL_OK:
            continue
        jobs.append({
            'name': str(job.get('name') or 'unnamed job'),
            'conclusion': conclusion,
            'failed_steps': _failed_steps(job),
        })
    return jobs


def triage(run):
    """Build the triage report dict for one run payload."""
    jobs = failed_jobs(run)
    lines = []
    for job in jobs:
        if job['failed_steps']:
            step_names = ', '.join(s['name'] for s in job['failed_steps'])
            lines.append(f"{job['name']}: failed at {step_names}")
        else:
            lines.append(f"{job['name']}: job-level failure, "
                         "no failing step recorded")
    return {
        'run_id': run.get('id') or run.get('run_id'),
        'sha': run.get('head_sha') or run.get('sha') or 'unknown',
        'conclusion': run.get('conclusion') or 'unknown',
        'failed_jobs': jobs,
        'summary_lines': lines,
    }


def render(run):
    """Render the triage report as plain text for a card or review."""
    report = triage(run)
    out = [f"run {report['run_id']} @ {report['sha']}: "
           f"conclusion={report['conclusion']}"]
    if report['summary_lines']:
        out.extend(f'- {line}' for line in report['summary_lines'])
    else:
        out.append('- no failed jobs recorded')
    return '\n'.join(out)
