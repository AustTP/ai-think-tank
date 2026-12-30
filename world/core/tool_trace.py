"""Task-round trace identity and tool receipts context (C2 substrate).

A tool-calling run mints one trace id; every action_log row written inside
that run (executor logs, curl, library writes) picks it up by default, so
"reconstruct what this round actually did" is one query on
action_log.trace_id instead of a (ts, agent) heuristic. Receipts (C1) ride
the same context: see write_tool_receipt in the server part that owns
log_action.
"""
import contextvars
import secrets

_CURRENT = contextvars.ContextVar('think_tank_trace', default=None)


def mint_trace_id():
    """A new opaque trace id: 'tr-' + 16 hex chars. Unguessable enough to
    never collide across restarts; short enough to read in a log line."""
    return 'tr-' + secrets.token_hex(8)


def set_current(trace_id, task_id=None, agent_id=None):
    """Bind a trace (and optionally its task and agent) to the current
    context. Nested runs keep an existing trace: a re-entrant loop inside a
    round must join the round, not fork a new identity."""
    existing = _CURRENT.get()
    if existing and existing.get('trace_id'):
        return existing['trace_id']
    ctx = {'trace_id': trace_id, 'task_id': task_id, 'agent_id': agent_id}
    _CURRENT.set(ctx)
    return trace_id


def bind_round(trace_id, task_id=None, agent_id=None):
    """Bind a round trace and return the reset token. Returns None when an
    ambient round already exists (a nested loop joins it; nothing to
    reset). Pair with unbind_round(token) so the trace ends with the run
    that minted it -- a later unrelated run in the same thread must not
    silently join a stale round."""
    existing = _CURRENT.get()
    if existing and existing.get('trace_id'):
        return None
    return _CURRENT.set({'trace_id': trace_id, 'task_id': task_id,
                         'agent_id': agent_id})


def unbind_round(token):
    """Reset the ambient trace to its pre-bind state. A None token (the
    nested-join case) is a no-op."""
    if token is not None:
        _CURRENT.reset(token)


def current():
    """The ambient trace dict ({trace_id, task_id}) or None."""
    return _CURRENT.get()


def current_trace_id():
    """The ambient trace id or None."""
    ctx = _CURRENT.get()
    return (ctx or {}).get('trace_id')


def current_task_id():
    """The ambient task id or None."""
    ctx = _CURRENT.get()
    return (ctx or {}).get('task_id')
