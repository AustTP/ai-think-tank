"""Tests for the CI triage helper."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ci_triage import failed_jobs, render, triage  # noqa: E402

PASSING_RUN = {
    'id': 50931624697,
    'head_sha': '156a053',
    'conclusion': 'failure',
    'jobs': [
        {'name': 'lint', 'conclusion': 'success',
         'steps': [{'name': 'flake8', 'conclusion': 'success'}]},
        {'name': 'test', 'conclusion': 'failure',
         'steps': [{'name': 'setup', 'conclusion': 'success'},
                   {'name': 'pytest', 'conclusion': 'failure'}]},
    ],
}

EMPTY_STEP_RUN = {
    'id': 2, 'head_sha': 'abc', 'conclusion': 'cancelled',
    'jobs': [{'name': 'deploy', 'conclusion': 'cancelled', 'steps': []}],
}

GREEN_RUN = {
    'id': 3, 'head_sha': 'def', 'conclusion': 'success',
    'jobs': [{'name': 'test', 'conclusion': 'success',
              'steps': [{'name': 'pytest', 'conclusion': 'success'}]}],
}


def test_failed_jobs_returns_only_failing_jobs():
    jobs = failed_jobs(PASSING_RUN)
    assert [job['name'] for job in jobs] == ['test']
    assert jobs[0]['failed_steps'] == [
        {'name': 'pytest', 'conclusion': 'failure'}]


def test_failed_jobs_handles_missing_steps():
    jobs = failed_jobs(EMPTY_STEP_RUN)
    assert jobs == [{'name': 'deploy', 'conclusion': 'cancelled',
                     'failed_steps': []}]


def test_triage_report_shape():
    report = triage(PASSING_RUN)
    assert report['run_id'] == 50931624697
    assert report['sha'] == '156a053'
    assert report['conclusion'] == 'failure'
    assert report['summary_lines'] == ['test: failed at pytest']


def test_triage_green_run_has_no_failures():
    report = triage(GREEN_RUN)
    assert report['failed_jobs'] == []
    assert report['summary_lines'] == []


def test_render_includes_sha_and_failing_step():
    text = render(PASSING_RUN)
    assert '156a053' in text
    assert 'test: failed at pytest' in text


def test_render_no_failed_jobs():
    text = render(GREEN_RUN)
    assert 'no failed jobs recorded' in text
