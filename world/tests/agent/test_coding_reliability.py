"""Coding-executor reliability: a reply that is prose or JSON must never be
executed as a shell command, and a fixable failure gets one corrective round."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import content  # noqa: E402
import sim  # noqa: E402
import core.structured_edits as structured_edits  # noqa: E402


def test_shell_command_recognition():
    assert content._looks_like_shell("cat > a.py << 'EOF'\nprint(1)\nEOF")
    assert content._looks_like_shell('python -c "print(1)"')
    assert content._looks_like_shell("mkdir -p tests && cat > tests/test_a.py << 'EOF'\nEOF")
    assert content._looks_like_shell('./run.sh')
    # Read-only inspection replies are shell too (2026-12-13, task-40062):
    # a bare grep was classified not-shell and burned both correction
    # rounds before the model gave up claiming it "can't inspect".
    assert content._looks_like_shell(
        "grep -n -A 100 -B 12 'def _extract_written_python_files' world/agents/content_parts/10_body_02.py")
    assert content._looks_like_shell(
        "rg -n '_extract_written_python_files' world --glob '*.py'")
    assert content._looks_like_shell('find . -name test_*.py | head -20')
    for bad in ('Let me explain the fix first.',
                'Here is the code you asked for:',
                '{"edits": [], "commands": []}',
                '[1, 2, 3]',
                'The answer is:',
                ''):
        assert not content._looks_like_shell(bad), bad


def test_syntax_error_detection():
    assert content._is_command_syntax_error('bash: -c: line 1: syntax error near unexpected token `(\'')
    assert content._is_command_syntax_error('bash: -c: line 1: unexpected EOF')
    assert content._is_command_syntax_error('bash: Let: command not found')
    assert not content._is_command_syntax_error('1 failed, 2 passed')
    assert not content._is_command_syntax_error('')


def test_probe_request_parses_a_fenced_or_narrated_object():
    payload = {'probeRequest': {'path': 'index.html', 'actions': [], 'probes': ['x']}}
    assert content._parse_probe_request('```json\n' + json.dumps(payload) + '\n```')['path'] == 'index.html'
    assert content._parse_probe_request('Here it is:\n' + json.dumps(payload))['probes'] == ['x']
    # A bare shell command is still not a probe.
    assert content._parse_probe_request("cat > a.py << 'EOF'\nEOF") is None


def test_structured_edit_accepts_a_fenced_object():
    payload = {'edits': [{'path': 'a.py', 'old': None, 'new': 'print(1)\n'}], 'commands': []}
    cmd = structured_edits.command('```json\n' + json.dumps(payload) + '\n```')
    assert cmd.startswith('python -c ')


def test_structured_edit_rejects_prose():
    try:
        structured_edits.command('Let me make that change now.')
    except ValueError:
        pass
    else:
        raise AssertionError('prose must not become a command')


def test_prose_replies_are_never_executed(monkeypatch):
    """The live storm: non-command replies were run as shell. Two corrections,
    then an honest failure with no /api/execute call at all."""
    replies = iter(['Let me explain the fix first.',
                    'Here is the code you asked for:',
                    'The answer is below.'])
    calls = []

    def fake_http(method, base, path, payload, key):
        if path == '/api/chat':
            return {'reply': next(replies)}
        calls.append(path)
        return {'allowed': True, 'exitCode': 0, 'stdout': '', 'stderr': ''}

    monkeypatch.setattr(content._serve, '_http_json', fake_http)
    monkeypatch.setattr(content._serve, '_coding_tier_slug', lambda: 'model')
    monkeypatch.setattr(content._serve, 'get_or_create_agent_key', lambda a: 'key')
    monkeypatch.setattr(content, '_review_sandbox_id', lambda *a: 'sandbox-x')
    monkeypatch.setattr(content, '_agent_name', lambda *a: 'Ben')
    task = {'id': 'task-x', 'title': 'Fix the HTML title', 'taskType': 'code'}
    results = []
    content._run_coding_content_inner(
        {}, 'ben', task, result_sink=lambda tid, result: results.append(result))
    assert '/api/execute' not in calls
    assert len(results) == 1
    assert 'did not return an executable shell command' in results[0]['note']
    assert results[0]['ok'] is False


def test_tool_call_block_unwraps_command():
    # Live 2026-12-12 (task-39947): a model answered in its training harness's
    # tool-call dialect; the executor ran the XML itself as bash and the run
    # died on 'syntax error near unexpected token'. The block's command
    # parameter IS the requested shell command.
    inner = "python3 - <<'PY'\nprint('probe')\nPY"
    block = ('<function=shell>\n<parameter=command>\n' + inner +
             '\n</parameter>\n</function>')
    assert content._parse_tool_call_block(block) == inner
    # A trailing prose tail after a complete block is harmless: the command
    # parameter is still unambiguous.
    assert content._parse_tool_call_block(block + ' trailing prose') == inner
    for not_a_block in ('', 'cat > a.py << \'EOF\'\nx\nEOF',
                        '<function=shell>no params'):
        assert content._parse_tool_call_block(not_a_block) is None, not_a_block


def test_tool_call_dialect_reply_executes_unwrapped(monkeypatch):
    """The same dialect at the executor level: the unwrapped command runs --
    the XML never reaches bash."""
    inner = "cat > world/tests/agent/test_written.py << 'EOF'\nassert True\nEOF"
    block = ('<function=shell>\n<parameter=command>\n' + inner +
             '\n</parameter>\n</function>')
    seen = []

    def fake_http(method, base, path, payload, key):
        if path == '/api/chat':
            return {'reply': block}
        seen.append((path, (payload or {}).get('command')))
        return {'allowed': True, 'exitCode': 0, 'stdout': '', 'stderr': ''}

    monkeypatch.setattr(content._serve, '_http_json', fake_http)
    monkeypatch.setattr(content._serve, '_coding_tier_slug', lambda: 'model')
    monkeypatch.setattr(content._serve, 'get_or_create_agent_key', lambda a: 'key')
    monkeypatch.setattr(content, '_review_sandbox_id', lambda *a: 'sandbox-x')
    monkeypatch.setattr(content, '_agent_name', lambda *a: 'Ben')
    monkeypatch.setattr(content, '_run_quality_pipeline',
                        lambda *a, **k: {'ok': True, 'skipped': True, 'note': 'sk'})
    task = {'id': 'task-x', 'title': 'Fix the HTML title', 'taskType': 'code'}
    results = []
    content._run_coding_content_inner(
        {}, 'ben', task, result_sink=lambda tid, result: results.append(result))
    executed = [cmd for path, cmd in seen if path == '/api/execute']
    assert executed and executed[0] == inner
    assert '<function=shell>' not in executed[0]


def test_coding_run_bumps_heartbeat_before_model_call(monkeypatch):
    seen = []

    def fake_bump(task_id):
        seen.append(task_id)

    def fake_http(method, base, path, payload, key):
        assert 'task-hb' in seen, 'the coding run must heartbeat before the call'
        return {'error': 'stop after heartbeat check'}

    monkeypatch.setattr(sim, '_bump_content_heartbeat', fake_bump)
    monkeypatch.setattr(content._serve, '_http_json', fake_http)
    monkeypatch.setattr(content._serve, '_coding_tier_slug', lambda: 'model')
    monkeypatch.setattr(content._serve, 'get_or_create_agent_key', lambda a: 'key')
    monkeypatch.setattr(content, '_review_sandbox_id', lambda *a: 'sandbox-x')
    monkeypatch.setattr(content, '_agent_name', lambda *a: 'Ben')
    content._run_coding_content_inner(
        {}, 'ben', {'id': 'task-hb', 'title': 'Fix the page', 'taskType': 'code'},
        result_sink=lambda tid, result: None)
    assert seen


def test_contract_task_detection():
    # The operator's prescriptive contracts carry the marker; ordinary task
    # notes and titles must not trip the mode.
    assert content._is_contract_task('do X. Apply the exact patch below; do not inspect first.')
    assert content._is_contract_task('APPLY THE EXACT PATCH from the note.')
    assert not content._is_contract_task('Extend _extract_written_python_files to credit tee writes.')
    assert not content._is_contract_task('')
    assert not content._is_contract_task(None)


def test_contract_write_nothing_nudge_names_the_contract():
    # Live 2026-12-13 (task-40109, JUNE-158): even with the contract
    # directive in the prompt, the executor opened with a bare `ls -la` and
    # the generic write-nothing nudge did not convert it -- the model
    # re-inspected. A contract task's nudge must point at the contract's own
    # PATCH STEP 1 / ACCEPTANCE COMMAND markers and forbid inspection
    # outright, while the generic nudge keeps its original wording.
    nudge = content.CONTRACT_WRITE_NOTHING_NUDGE
    assert 'PATCH STEP 1' in nudge
    assert 'ACCEPTANCE COMMAND' in nudge
    assert 'No ls' in nudge
    generic = content.WRITE_NOTHING_NUDGE
    assert 'WROTE NO FILES' in generic
    assert 'heredoc' in generic


def test_work_through_blockers_directives_require_executed_verification():
    # Operator (2026-12-13): executors refused correct work on INVENTED
    # objections (task-40113/40114 applied the known-good contract, then
    # terra stalled JUNE-161 retries on "the patch credits writes the task
    # forbids" -- false). An unverifiable objection must never end a run:
    # the general directive demands a real verifying command in the same
    # reply, and the contract variant names the acceptance command as the
    # arbiter and demands the adapted patch still ride ONE command.
    general = content.WORK_THROUGH_BLOCKERS_PROMPT
    assert 'DO NOT stop at explaining the problem' in general
    assert 'same reply' in general
    assert 'not a blocker' in general
    contract = content.CONTRACT_WORK_THROUGH_PROMPT
    assert 'ACCEPTANCE COMMAND is the arbiter' in contract
    assert 'invented' in contract.lower() or 'you may be wrong' in contract
    assert 'objection you did not test' in contract
