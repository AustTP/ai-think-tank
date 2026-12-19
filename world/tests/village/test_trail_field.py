"""The stigmergic trail field: reinforcement, evaporation, and the pick tiebreak.

The shared space is state['trails']: per-card-title hit counts reinforced by
logged agent actions (the action_log is the ground agents walk over) and
decayed on a half-life. The pick layer reads a bounded 0..3 bucket from it as
a same-priority tiebreak -- traffic orders the queue, urgency still wins.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import sim  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))


def _item(title, priority=1, lane='', size='M', not_before=None):
    return {'title': title, 'room': 'r', 'instructions': 'i', 'priority': priority,
            'lane': lane, 'sizeEstimate': size, 'notBefore': not_before}


def test_trail_refresh_reinforces_titled_actions():
    state = {}
    now = sim._ctime.time()
    rows = [(now - 30, '{"title": "Build: X"}'),
            (now - 20, '{"title": "Build: X"}'),
            (now - 10, '{"title": "Build: Y"}'),
            (now - 10, '{"taskId": "t1"}'),        # no title -> no trace
            (now - 10, 'not json'),                # malformed -> no trace
            (now - 10, None)]                      # null details -> no trace

    class FakeConn:
        def execute(self, query, params):
            expected_in = 'IN (%s)' % ','.join('?' * len(sim._TRAIL_ACTIONS))
            assert 'action_log' in query and expected_in in query
            return FakeResult(rows)

    class FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

    class FakeDb:
        def __call__(self):
            return FakeCtx()

    class FakeCtx:
        def __enter__(self):
            return FakeConn()

        def __exit__(self, *a):
            return False

    class FakeServe:
        _db = FakeDb()

    real_serve = sys.modules.get('serve')
    sys.modules['serve'] = FakeServe
    try:
        field = sim.trail_refresh(state, now_s=now)
    finally:
        if real_serve is None:
            sys.modules.pop('serve', None)
        else:
            sys.modules['serve'] = real_serve
    by = field['by']
    assert abs(by['Build: X']['hits'] - 2.0) < 1e-9
    assert abs(by['Build: Y']['hits'] - 1.0) < 1e-9
    # The cursor advanced past the newest row; a stale row was dropped.
    assert field['since'] == now - 10
    # No ghost entries for untitled/malformed rows.
    assert set(by) == {'Build: X', 'Build: Y'}


def test_trail_refresh_caches_and_decays():
    import unittest.mock
    now = 100000.0
    state = {'trails': {'since': now - 60, 'at': now,
                        'by': {'Old: trace': {'hits': 4.0}}}}
    real_serve = sys.modules.get('serve')

    class EmptyConn:
        def execute(self, *a):
            return FakeResult([])

    class FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

    class FakeCtx:
        def __enter__(self):
            return EmptyConn()

        def __exit__(self, *a):
            return False

    class FakeServe:
        _db = staticmethod(lambda: FakeCtx())

    sys.modules['serve'] = FakeServe
    try:
        # Inside the cache window: a no-op read, the field is untouched.
        field = sim.trail_refresh(state, now_s=now)
        assert field['at'] == now
        assert field['by']['Old: trace']['hits'] == 4.0
        # Past the window with nothing new: evaporation applies. A 300s
        # half-life over a 300s elapsed window is exactly one halving.
        with unittest.mock.patch.object(sim, '_trail_halflife_s', lambda: 300.0):
            field = sim.trail_refresh(state, now_s=now + 300)
        assert abs(field['by']['Old: trace']['hits'] - 2.0) < 1e-6
        assert field['at'] == now + 300
        # Fully evaporated traces are pruned so the field cannot grow unbounded.
        field['by']['Old: trace']['hits'] = 0.001
        with unittest.mock.patch.object(sim, '_trail_halflife_s', lambda: 300.0):
            field = sim.trail_refresh(state, now_s=now + 700)
        assert 'Old: trace' not in field['by']

        # DB failure after the cursor has moved: fail-open -- the field and
        # its traces survive, 'at' is stamped, the retry happens next refresh.
        class BrokenCtx:
            def __enter__(self):
                raise RuntimeError('db down')

            def __exit__(self, *a):
                return False

        class BrokenServe:
            _db = staticmethod(lambda: BrokenCtx())

        sys.modules['serve'] = BrokenServe
        state['trails']['by'] = {'Old: trace': {'hits': 2.0}}
        with unittest.mock.patch.object(sim, '_trail_halflife_s', lambda: 300.0):
            field = sim.trail_refresh(state, now_s=now + 1000)
        assert field['by']['Old: trace']['hits'] == 2.0
        assert field['at'] == now + 1000
    finally:
        if real_serve is None:
            sys.modules.pop('serve', None)
        else:
            sys.modules['serve'] = real_serve


def test_db_failure_keeps_previous_field():
    state = {}
    import unittest.mock
    class FakeServe:
        class _db:
            def __enter__(self):
                raise RuntimeError('down')

            def __exit__(self, *a):
                return False

    real_serve = sys.modules.get('serve')
    sys.modules['serve'] = FakeServe
    try:
        field = sim.trail_refresh(state, now_s=1000.0)
    finally:
        if real_serve is None:
            sys.modules.pop('serve', None)
        else:
            sys.modules['serve'] = real_serve
    assert field['by'] == {}
    assert field['since'] == 0  # cursor not advanced past an unreadable window


def test_malformed_field_is_rebuilt():
    state = {'trails': 'garbage'}
    field = sim.trail_refresh(state, now_s=1.0)
    assert isinstance(field, dict) and 'by' in field
    state2 = {'trails': {'at': 0.0, 'since': 0.0, 'by': 'nope'}}
    field2 = sim.trail_refresh(state2, now_s=1.0)
    assert isinstance(field2['by'], dict)


def test_trail_bucket_bounds_and_strength():
    state = {'trails': {'by': {'Hot: card': {'hits': 9.0},
                               'Warm: card': {'hits': 2.4}}}}
    assert sim.trail_strength(state, 'Hot: card') == 9.0
    assert sim.trail_strength(state, 'Absent: card') == 0.0
    assert sim.trail_bucket(state, 'Hot: card') == 3      # bounded 0..3
    assert sim.trail_bucket(state, 'Warm: card') == 2
    assert sim.trail_bucket(state, 'Absent: card') == 0
    assert sim.trail_bucket({'trails': None}, 'Any: card') == 0
    assert sim.trail_bucket(None, 'Any: card') == 0


def test_pick_orders_same_priority_by_trail_not_arrival():
    # Two equal-priority, equal-size, equal-lane cards. Without trails the
    # strict > keeps arrival order (first wins). With a trail on the SECOND
    # card, the field pulls it ahead -- traffic is the ordering signal.
    first = _item('Quiet: card')
    second = _item('Hot: card')
    queue = [first, second]
    idx = sim.pick_next_due_index(queue, now_ms=1_000_000, exclude_items=None)
    assert queue[idx] is first  # no trail field: arrival order preserved
    state = {'trails': {'by': {'Hot: card': {'hits': 3.0}}}}
    idx = sim.pick_next_due_index(queue, now_ms=1_000_000,
                                  exclude_items=None, state=state)
    assert queue[idx] is second

    # Urgency still outranks every trail: an urgent quiet card beats a hot
    # normal card.
    urgent = _item('Urgent: card', priority=3)
    hot_normal = _item('Hot: card', priority=1)
    queue2 = [hot_normal, urgent]
    state2 = {'trails': {'by': {'Hot: card': {'hits': 8.0}}}}
    idx = sim.pick_next_due_index(queue2, now_ms=1_000_000,
                                  exclude_items=None, state=state2)
    assert queue2[idx] is urgent


def test_trail_never_beats_lane_or_tier_boost_order():
    # Lane outranks trail: an open-lane quiet card beats a lane-less hot card.
    laneless_hot = _item('Hot: card', lane='')
    open_quiet = _item('Quiet: card', lane='open')
    queue = [laneless_hot, open_quiet]
    state = {'trails': {'by': {'Hot: card': {'hits': 8.0}}}}
    idx = sim.pick_next_due_index(queue, now_ms=1_000_000,
                                  exclude_items=None, state=state)
    assert queue[idx] is open_quiet
