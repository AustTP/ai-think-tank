"""FFmpeg media-assembly lane: agents run the vetted ffmpeg CLI to trim,
concat, normalize, and encode the tank's own media (dialogue audio, rendered
shots) into episode cuts -- the same thin-adapter pattern as the Blender
lane (475): the tank runs the distro binary (upstream ffmpeg/ffmpeg on the
trusted-codebase registry, same provenance class) and contributes only the
gate and the guardrails.

Why the wrapper exists (beyond provenance): ffmpeg takes an argument LIST
that can read network streams, capture devices, and the concat: PROTOCOL
(whose argument smuggles file paths past any single-path check). The tool
therefore runs ffmpeg with no shell, forces -nostdin, rewrites every `-i`
input to its validated realpath INSIDE the Library, refuses protocol-form
arguments, and confines the single output to library/renders/<agent>/ with
a hard subprocess timeout, a size cap, and an action_log entry per run --
exactly the blast-radius shape the Blender lane accepts (its scene scripts
are arbitrary Python at full user rights; this is strictly weaker).

If the tool is not trusted or not installed, the lane refuses with the
sanctioned fix in the message, like the X and Blender lanes."""

import json
import os
import re
import shlex
import shutil
import subprocess
import time

from fastapi import Request
from fastapi.responses import JSONResponse

_FFMPEG_TRUSTED_REPO = 'ffmpeg/ffmpeg'
_FFMPEG_TIMEOUT_S = 300.0
_FFMPEG_TIMEOUT_MAX_S = 900.0
_FFMPEG_ARGS_MAX_CHARS = 8000
_FFMPEG_MAX_OUTPUT_BYTES = 200 * 1024 * 1024
_FFMPEG_RENDERS_SUBDIR = 'renders'
# Suffixes a finished cut may take; anything else falls back to mp4.
_FFMPEG_OUTPUT_EXTS = frozenset({
    'mp3', 'wav', 'm4a', 'aac', 'flac', 'ogg', 'opus',
    'mp4', 'mov', 'mkv', 'png',
})
# An argument that names a REMOTE or synthetic source instead of a Library
# file: network streams, device captures via protocol form, and the concat:
# PROTOCOL (paths hidden inside its argument -- the -f concat DEMUXER with a
# Library list file is the sanctioned route).
_FFMPEG_BAD_PROTOCOL = re.compile(
    r'^(?:[A-Za-z][A-Za-z0-9+.-]*://|concat:|data:|pipe:|subfile=|crypto:)')


def _ffmpeg_binary():
    return shutil.which('ffmpeg')


def _ffmpeg_gate():
    """(binary, error_message) -- shared preconditions: tool trusted and
    installed. Message names the sanctioned fix, like the other lanes."""
    if not source_is_trusted(_FFMPEG_TRUSTED_REPO):
        return None, ('ffmpeg is not on the trusted-codebase registry '
                      f'({_FFMPEG_TRUSTED_REPO}); an operator adds it via '
                      'POST /api/trusted-codebase')
    binary = _ffmpeg_binary()
    if not binary:
        return None, ('ffmpeg CLI not installed on the server '
                      '(sudo apt-get install ffmpeg)')
    return binary, None


def _ffmpeg_tank_root():
    """The Library's parent (the tank checkout): the base relative input
    paths are resolved against, since agents write paths like
    'library/audio/june/line-s1-n01.mp3'."""
    return os.path.dirname(os.path.abspath(LIBRARY_DIR)) or os.sep


def _resolve_library_input(token):
    """Resolve one input candidate to a realpath inside the Library, or
    return None. Accepts absolute paths and tank-root-relative paths (the
    'library/...' form agents use everywhere)."""
    for candidate in (token, os.path.join(_ffmpeg_tank_root(), token)):
        real = os.path.realpath(candidate)
        lib_real = os.path.realpath(LIBRARY_DIR)
        if real == lib_real or real.startswith(lib_real + os.sep):
            return real
    return None


def _validated_ffmpeg_argv(raw):
    """Turn the agent's argument string into the safe argv ffmpeg runs:
    guardrail prefix + the agent's args with every -i input rewritten to its
    validated Library realpath. Returns (argv_without_output, error)."""
    try:
        tokens = shlex.split(raw)
    except ValueError:
        return None, 'malformed args (unbalanced quotes)'
    if not tokens:
        return None, 'args is required (ffmpeg arguments, no shell)'
    argv = ['-hide_banner', '-nostdin', '-loglevel', 'error', '-y']
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == '-i':
            if i + 1 >= len(tokens):
                return None, '-i needs an input path'
            path_tok = tokens[i + 1]
            if _FFMPEG_BAD_PROTOCOL.match(path_tok):
                return None, (f'input {path_tok[:60]!r} names a remote or '
                              'synthetic source; every input must be a file '
                              'under library/ (for multi-file concat use '
                              '-f concat with a list file in the Library)')
            path = _resolve_library_input(path_tok)
            if path is None:
                return None, (f'input {path_tok!r} is not a file under '
                              'library/ (inputs must live in the Library)')
            argv += [tok, path]
            i += 2
            continue
        if _FFMPEG_BAD_PROTOCOL.match(tok):
            return None, (f'argument {tok[:60]!r} names a remote or '
                          'synthetic source; every input must be a file '
                          'under library/ (for multi-file concat use '
                          '-f concat with a list file in the Library)')
        argv.append(tok)
        i += 1
    return argv, None


def _ffmpeg_output_ext(name):
    base = os.path.basename(str(name or '')).lower()
    ext = base.rsplit('.', 1)[-1] if '.' in base else ''
    return ext if ext in _FFMPEG_OUTPUT_EXTS else 'mp4'


def _ffmpeg_render(agent_id, args):
    """Shared worker for the ask-tool and the operator endpoint. Returns
    (ok, payload_dict). Runs ffmpeg once with no shell, inputs confined to
    the Library, output confined to library/renders/<agent>/."""
    binary, err = _ffmpeg_gate()
    if err:
        return False, {'error': err}
    raw = str(args.get('args') or '').strip()
    if not raw:
        return False, {'error': 'args is required (ffmpeg arguments; the '
                                'output path is appended for you -- do not '
                                'pass one)'}
    if len(raw) > _FFMPEG_ARGS_MAX_CHARS:
        return False, {'error': (f'args too long ({len(raw)} chars; cap '
                                 f'{_FFMPEG_ARGS_MAX_CHARS})')}
    if '\n' in raw or '\r' in raw:
        return False, {'error': 'args must be a single line (quote the '
                                'filter_complex)'}
    try:
        timeout = float(args.get('timeoutS') or _FFMPEG_TIMEOUT_S)
        timeout = max(10.0, min(timeout, _FFMPEG_TIMEOUT_MAX_S))
    except (TypeError, ValueError):
        return False, {'error': 'malformed numeric arg'}
    argv, err = _validated_ffmpeg_argv(raw)
    if err:
        return False, {'error': err}

    out_dir = os.path.join(LIBRARY_DIR, _FFMPEG_RENDERS_SUBDIR, agent_id)
    os.makedirs(out_dir, exist_ok=True)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    base = os.path.basename(str(args.get('output') or 'render')).strip()
    base = re.sub(r'[^A-Za-z0-9._-]+', '-', base).strip('-.') or 'render'
    base = base[:64]
    ext = _ffmpeg_output_ext(base)
    # A name that already carries the chosen extension keeps it; anything
    # else gets the ext appended (no double .mp3.mp3).
    stem = base[:-len(ext) - 1] if base.lower().endswith('.' + ext) else base
    out_path = os.path.join(out_dir, f'{stamp}-{stem}.{ext}')
    argv.append(out_path)

    started = time.time()
    try:
        proc = subprocess.run(
            [binary] + argv, capture_output=True, text=True, timeout=timeout,
            stdin=subprocess.DEVNULL,
            cwd=_ffmpeg_tank_root())
    except subprocess.TimeoutExpired:
        log_action(agent_id, 'ffmpeg_render', {
            'agent': agent_id, 'output': out_path,
            'outcome': 'timeout', 'timeoutS': timeout})
        return False, {'error': (f'encode exceeded {timeout:.0f}s and was '
                                 'killed (raise timeoutS up to '
                                 f'{_FFMPEG_TIMEOUT_MAX_S:.0f})')}
    elapsed = round(time.time() - started, 1)
    if proc.returncode != 0 or not os.path.exists(out_path):
        tail = '\n'.join((proc.stderr or proc.stdout or '')
                         .strip().splitlines()[-8:])
        log_action(agent_id, 'ffmpeg_render', {
            'agent': agent_id, 'output': out_path,
            'outcome': 'failed', 'rc': proc.returncode})
        return False, {'error': 'encode failed', 'rc': proc.returncode,
                       'tail': tail[:800]}
    size = os.path.getsize(out_path)
    if not 0 < size <= _FFMPEG_MAX_OUTPUT_BYTES:
        try:
            os.remove(out_path)
        except OSError:
            pass
        log_action(agent_id, 'ffmpeg_render', {
            'agent': agent_id, 'output': out_path, 'bytes': size,
            'outcome': 'rejected-size'})
        return False, {'error': (f'output {size} bytes is outside the '
                                 f'1-byte..{_FFMPEG_MAX_OUTPUT_BYTES} '
                                 'budget and was deleted')}
    rel = os.path.relpath(out_path, LIBRARY_DIR)
    # Measured duration via ffprobe (same distro media stack): the lane's
    # QA bar compares this against the scripted beats, and agents have no
    # shell to run ffprobe themselves.
    duration = None
    try:
        probe = subprocess.run(
            ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'default=nw=1:nk=1', out_path],
            capture_output=True, text=True, timeout=30,
            stdin=subprocess.DEVNULL)
        if probe.returncode == 0:
            duration = float(probe.stdout.strip())
    except (ValueError, OSError, subprocess.TimeoutExpired):
        duration = None
    log_action(agent_id, 'ffmpeg_render', {
        'agent': agent_id, 'output': out_path, 'bytes': size,
        'durationS': duration, 'outcome': 'ok', 'elapsedS': elapsed})
    return True, {
        'ok': True, 'file': rel, 'bytes': size, 'elapsedS': elapsed,
        'durationS': duration,
        'note': ('read it back with local_file scope '
                 '/tanklib, path "' + rel + '"')}


def _ffmpeg_render_tool(agent_id, args):
    ok, out = _ffmpeg_render(agent_id, args)
    if not ok:
        return 'ffmpeg_render failed: ' + json.dumps(out)
        return (f"Encoded library/{out['file']} ({out['bytes']} bytes, "
                f"{out['elapsedS']}s, duration {out['durationS']}s). "
                f"{out['note']}")


_FFMPEG_TOOL = {
    'type': 'function',
    'function': {
        'name': 'ffmpeg_render',
        'description': 'Encode media with the vetted ffmpeg CLI: trim, '
                       'concat, loudness-normalize, mux, or caption-burn '
                       'the tank\'s own media into one output file. Pass '
                       '`args`: the ffmpeg arguments as ONE quoted shell-'
                       'style string (no shell is run; inputs via -i must '
                       'be files under library/ and are rewritten to their '
                       'real paths; remote/device/protocol sources are '
                       'refused). The output path is appended for you and '
                       'confined to library/renders/<your-id>/, readable '
                       'back via local_file. Runs are logged and time-capped '
                       '(default 300s, cap 900). Read the series edit lane '
                       'doc first for the of-record recipes.',
        'parameters': {
            'type': 'object',
            'properties': {
                'args': {'type': 'string',
                         'description': 'ffmpeg arguments, shell-style '
                                        'quoting, single line, no output '
                                        'path (e.g. "-i library/audio/... '
                                        '-filter_complex \\"...\\" -map '
                                        '"[out]\\" -ar 44100").'},
                'output': {'type': 'string',
                           'description': 'Output file base name with '
                                          'extension (default "render.mp4"; '
                                          'allowed: mp3 wav m4a aac flac '
                                          'ogg opus mp4 mov mkv png).'},
                'timeoutS': {'type': 'integer',
                             'description': 'Hard kill after N seconds '
                                            '(default 300, cap 900).'},
            },
            'required': ['args'],
        },
    },
}


@app.post('/api/ffmpeg/render')
async def api_ffmpeg_render(request: Request):
    if not _require_player_or_admin(request):
        return JSONResponse({'error': 'Unauthorized -- operator only'},
                            status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({'error': 'malformed body'}, status_code=400)
    ok, out = await asyncio.to_thread(_ffmpeg_render, 'operator', body)
    return JSONResponse(out, status_code=200 if ok else 400)
