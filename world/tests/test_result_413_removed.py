import pathlib

_SOURCE = (pathlib.Path(__file__).resolve().parent.parent
           / 'server' / 'serve_parts' / '130_run_browser_act_sync.py')


def test_dead_result_413_bindings_removed():
    assert 'result_413' not in _SOURCE.read_text(encoding='utf-8')
