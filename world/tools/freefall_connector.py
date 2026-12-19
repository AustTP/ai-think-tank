#!/usr/bin/env python3
"""Tank device connector: runs on the operator's Mac next to Freefall.

The connector CALLS HOME -- it polls the think tank over Tailscale for
queued commands and relays them to a persistent `freefall mcp` (stdio)
subprocess. The Mac always initiates the connection, so the tank needs no
inbound route to the Mac and no tunnel supervision.

Get a token once (operator session, on the tank):
    curl -b cookie.txt -H 'Content-Type: application/json' \\
      -d '{"deviceId":"operator-macbook","capabilities":["observe"]}' \\
      https://<tank>:8936/api/device/register

Run it on the Mac (launchd or tmux):
    python3 freefall_connector.py --tank https://100.88.51.79:8936 \\
        --token <token>

Privacy: observe results are relayed as TEXT plus a frame digest only. Raw
screen frames never leave the Mac through this connector; image blocks in
MCP results are counted (bytes) and dropped.

Mock mode (--mock) answers locally with canned observations so the whole
bridge can be exercised without a Mac: run it anywhere with a token.
"""
import argparse
import hashlib
import json
import os
import subprocess
import time
import urllib.error
import urllib.request

POLL_INTERVAL_S = 5.0
RESULT_TEXT_CAP = 8000


def _post(url, token, body, timeout=30):
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(),
        headers={'Content-Type': 'application/json',
                 'X-Device-Token': token})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def _get(url, token, timeout=30):
    req = urllib.request.Request(url, headers={'X-Device-Token': token})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


class MockBackend:
    """Canned backend so the bridge can be tested without a Mac."""

    NAME = 'mock'

    def call(self, kind, payload):
        if kind == 'observe':
            frame = ('mock screen frame ' + str(time.time()))
            return {'ok': True, 'label': 'mock-screen',
                    'mode': 'background', 'tasks': [],
                    'text': 'MOCK OBSERVATION: Finder is frontmost; a '
                            'terminal shows the tank deploy log.',
                    'frame': {'sha256': hashlib.sha256(
                        frame.encode()).hexdigest(),
                        'width': 1470, 'height': 956}}
        if kind == 'act':
            return {'ok': False,
                    'error': 'mock device refuses act commands'}
        if kind == 'stop':
            return {'ok': True, 'text': 'mock stop acknowledged'}
        return {'ok': False, 'error': f'unknown kind {kind}'}


class McpBackend:
    """Persistent `freefall mcp` subprocess over stdio JSON-RPC."""

    NAME = 'freefall-mcp'
    TOOL_FOR_KIND = {'observe': 'freefall_observe', 'act': 'freefall_act',
                     'stop': 'freefall_stop'}

    def __init__(self, cmd):
        self._cmd = cmd
        self._proc = None
        self._next_id = 1

    def _ensure(self):
        if self._proc is not None and self._proc.poll() is None:
            return
        self._proc = subprocess.Popen(
            self._cmd, shell=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self._rpc('initialize', {
            'protocolVersion': '2024-11-05', 'capabilities': {},
            'clientInfo': {'name': 'tank-device-connector', 'version': '0.1'}})
        self._proc.stdin.write(json.dumps(
            {'jsonrpc': '2.0', 'method': 'notifications/initialized'}) + '\n')
        self._proc.stdin.flush()

    def _read_response(self, want_id, deadline):
        while time.time() < deadline:
            line = self._proc.stdout.readline()
            if not line:
                raise RuntimeError('freefall mcp closed its stdout')
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get('id') == want_id:
                if 'error' in msg:
                    raise RuntimeError(str(msg['error'])[:300])
                return msg.get('result') or {}
        raise RuntimeError('freefall mcp did not answer in time')

    def _rpc(self, method, params, timeout_s=30):
        self._ensure()
        rid = self._next_id
        self._next_id += 1
        self._proc.stdin.write(json.dumps(
            {'jsonrpc': '2.0', 'id': rid, 'method': method,
             'params': params}) + '\n')
        self._proc.stdin.flush()
        return self._read_response(rid, time.time() + timeout_s)

    def call(self, kind, payload):
        tool = self.TOOL_FOR_KIND.get(kind)
        if tool is None:
            return {'ok': False, 'error': f'unknown kind {kind}'}
        args = {}
        if kind == 'act':
            args = {'commands': payload.get('commands') or []}
        result = self._rpc('tools/call', {'name': tool, 'arguments': args})
        return _extract_text(result)

    def shutdown(self):
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.stdin.close()
                self._proc.wait(timeout=5)
            except Exception:
                self._proc.kill()


def _extract_text(mcp_result):
    """Text + frame digest only. Image blocks are counted, never relayed."""
    content = (mcp_result or {}).get('content') or []
    texts, image_bytes = [], 0
    for block in content:
        if block.get('type') == 'text':
            texts.append(str(block.get('text') or ''))
        elif block.get('type') == 'image':
            image_bytes += len(str(block.get('data') or ''))
    text = '\n'.join(t for t in texts if t)[:RESULT_TEXT_CAP]
    out = {'ok': not (mcp_result or {}).get('isError', False), 'text': text}
    if image_bytes:
        out['imageBlocksBytes'] = image_bytes
        out['note'] = ('image content dropped by the connector: frames never '
                       'cross the bridge')
    return out


def process_command(backend, command):
    kind = command.get('kind')
    payload = command.get('payload') or {}
    started = time.time()
    try:
        result = backend.call(kind, payload)
    except Exception as exc:
        result = {'ok': False, 'error': str(exc)[:300]}
    result['durMs'] = int((time.time() - started) * 1000)
    return {'commandId': command['id'], 'ok': bool(result.get('ok')),
            'payload': result}


def run(args):
    backend = MockBackend() if args.mock else McpBackend(args.freefall_cmd)
    base = args.tank.rstrip('/')
    print(f'[connector] tank={base} backend={backend.NAME} '
          f'interval={args.interval}s', flush=True)
    try:
        while True:
            try:
                batch = _get(base + '/api/device/poll', args.token)
                commands = batch.get('commands') or []
            except (urllib.error.URLError, urllib.error.HTTPError,
                    TimeoutError, OSError) as exc:
                print(f'[connector] poll failed: {exc}', flush=True)
                if args.once:
                    break
                time.sleep(min(args.interval * 4, 60))
                continue
            if commands:
                results = [process_command(backend, c) for c in commands]
                try:
                    _post(base + '/api/device/results', args.token,
                          {'results': results})
                    for r in results:
                        print(f"[connector] {r['commandId'][:8]} "
                              f"ok={r['ok']} {r['payload'].get('durMs')}ms",
                              flush=True)
                except (urllib.error.URLError, urllib.error.HTTPError,
                        TimeoutError, OSError) as exc:
                    print(f'[connector] result post failed: {exc}',
                          flush=True)
            if args.once:
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass
    finally:
        if hasattr(backend, 'shutdown'):
            backend.shutdown()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--tank', default=os.environ.get('TANK_URL', ''),
                    help='tank base URL, e.g. https://100.x.y.z:8936')
    ap.add_argument('--token', default=os.environ.get('DEVICE_TOKEN', ''),
                    help='device token from /api/device/register')
    ap.add_argument('--interval', type=float, default=POLL_INTERVAL_S)
    ap.add_argument('--mock', action='store_true',
                    help='canned backend, no Freefall needed')
    ap.add_argument('--freefall-cmd', default='freefall mcp',
                    help="command that starts the MCP server (default 'freefall mcp')")
    ap.add_argument('--once', action='store_true',
                    help='poll once, process, exit (for tests)')
    args = ap.parse_args()
    if not args.tank or not args.token:
        ap.error('--tank and --token are required (or TANK_URL/DEVICE_TOKEN)')
    run(args)


if __name__ == '__main__':
    main()
