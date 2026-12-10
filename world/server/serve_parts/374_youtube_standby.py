# YouTube standby session (operator, 2026-11-23, after BEN-210): a dedicated,
# pre-provisioned Colab CPU session with the vetted media stack pre-installed,
# so a video job never pays the cold-start tax or hunts for the right recipe.
# Same pattern as the Laya standby (170_colab_standby_reachable.py): the colab
# CLI owns the session; the tank only checks reachability and warms the recipe.
#
# Why: task-35861 burned a card cycle proving the LANE SEQUENCE for one video
# (host shim missing module -> sandbox OOM -> VPS yt-dlp bot-walled -> Colab
# works). The lane knowledge was real, the warmup was real (pip installs,
# model preload, ffmpeg), and the 429 burst-limit is real. A standing session
# with the stack baked in removes all three for the next video card.
#
# Rate-limit envelope (empirical, 2026-11-23): YouTube posts no published
# limit for captions/extractor calls; enforcement is IP-reputation based and
# UNPUBLISHED. A short burst from one IP fails within minutes. Like the page
# budget, the honest storage is the empirical envelope + a soft self-cap, with
# the batch pattern (few calls per job; captions-then-whisper in one pass;
# off the watch page unless downloading):
#   Per-failure: back off >= 60 min after any 429/bot challenge from that IP.
#   Per video: ONE exec pass on the standby (few calls, batched).
#   Self-cap (convention, not a YouTube number): YOUTUBE_DAILY_JOB_CAP jobs/day
#   defaults OFF so the empirical guidance is the only active rule.

def _youtube_standby_enabled():
    """Same triple opt-in shape as the Laya standby: colab CLI present AND
    COLAB_ENABLED AND an explicit operator opt-in (YOUTUBE_STANDBY_ENABLED=1).
    Off by default so existing test suites and machines without the CLI never
    see this surface."""
    try:
        flag = str(_load_env().get('YOUTUBE_STANDBY_ENABLED', '') or '')
    except Exception:
        return False
    return bool(COLAB_ENABLED and COLAB_CLI_AVAILABLE
                and flag.lower() in ('1', 'true', 'yes'))


YOUTUBE_SESSION = str((_load_env().get('YOUTUBE_SESSION') or 'ytpack') or 'ytpack')

# The vetted media stack (mirrors library/skills/youtube.md's approved list):
# yt-dlp + youtube-transcript-api (captions), faster-whisper (no-caption
# fallback), transformers/torch/PIL (captioning frames on the runtime).


def _youtube_standby_ready(session=None):
    """True when the session is ALIVE (colab status does not say not-found)
    AND a lightweight ping exec answers. Deliberately does NOT run the warm
    recipe on every check -- the recipe only runs in the warm pass so a
    reachability poll never pays pip cost."""
    session = session or YOUTUBE_SESSION
    return _colab_session_exists(session, account='primary')


def _youtube_standby_warm(session=None):
    """One exec pass: install anything missing from the vetted stack and
    confirm ffmpeg. Returns (ok, tail). Never raises; surfaces the CLI tail
    like every other tool result."""
    session = session or YOUTUBE_SESSION
    ok, msg = _colab_standby_ensure_session(session)
    if not ok:
        return False, f'provision failed: {msg[:300]}'
    code = (
        "import os, subprocess, importlib.util, json\n"
        "need = {\n"
        "    'yt_dlp': 'yt-dlp',\n"
        "    'youtube_transcript_api': 'youtube-transcript-api',\n"
        "    'faster_whisper': 'faster-whisper',\n"
        "    'transformers': 'transformers',\n"
        "    'torch': 'torch',\n"
        "    'PIL': 'pillow',\n"
        "}\n"
        "missing = [pkg for mod, pkg in need.items() if importlib.util.find_spec(mod) is None]\n"
        "# Modern yt-dlp solves YouTube's JS challenges through the companion\n"
        "# yt-dlp-ejs scripts package (pip extra [default]); a bare yt-dlp\n"
        "# install can no longer download from YouTube (EJS, 2026-12-10 burn).\n"
        "try:\n"
        "    import importlib.metadata as _md\n"
        "    ejs_missing = not _md.version('yt-dlp-ejs')\n"
        "except Exception:\n"
        "    ejs_missing = True\n"
        "if 'yt-dlp' in missing or ejs_missing:\n"
        "    missing.append('yt-dlp[default]')\n"
        "if missing:\n"
        "    r = subprocess.run(['pip', 'install', '-qU'] + missing, capture_output=True, text=True, timeout=560)\n"
        "    print('__PIP__' + ''.join(missing) + ' rc=' + str(r.returncode))\n"
        "state = {m: importlib.util.find_spec(m) is not None for m in need}\n"
        "import shutil as _sh\n"
        "state['ffmpeg'] = bool(_sh.which('ffmpeg'))\n"
        "# yt-dlp also needs a JS runtime for YouTube extraction (deno is\n"
        "# auto-detected; node requires --js-runtimes). Colab ships node.\n"
        "state['deno'] = bool(_sh.which('deno'))\n"
        "state['node'] = bool(_sh.which('node'))\n"
        "print(json.dumps(state))\n"
    )
    rc, out = _colab_cli('exec', '-s', session, '--timeout', '700', input=code)
    tail = (out or '')[-400:]
    if rc != 0:
        return False, tail
    try:
        state = json.loads((out or '').strip().splitlines()[-1])
    except Exception:
        return False, 'warm state unreadable: ' + tail
    if not (state.get('deno') or state.get('node')):
        return False, ('no JS runtime on the standby and yt-dlp needs one '
                       '(EJS): ' + tail[:200])
    return True, tail


def _youtube_standby_status():
    """Operator/observability shape: the session, whether it is alive, the
    daily-cap setting, and today's job count. Used by the service page and
    any future ytpack tool ad; cheap on purpose (one CLI status call)."""
    return {
        'session': YOUTUBE_SESSION,
        'alive': _youtube_standby_ready(),
        'enabled': _youtube_standby_enabled(),
        'dailyCap': float(_load_env().get('YOUTUBE_DAILY_JOB_CAP', '0') or 0),
    }


# These names live in other serve_parts (170: _colab_cli/_load_env, 040:
# _youtube_video_id) -- the parts share one module namespace when served,
# so direct references resolve at call time. `_YOUTUBE_TRANSCRIPT_MAX_CHARS`
# guards the returned text the same way the captions path does.

_YOUTUBE_TRANSCRIPT_MAX_CHARS = 200000


def _youtube_standby_transcript(url, lang='en', model_size='small'):
    """The restored audio-transcription fallback (operator decision
    2026-12-10, after the Nov 5 removal read as broader than intended).
    Captionless or caption-blocked videos get ONE exec pass on the ytpack
    standby session: yt-dlp downloads the audio and faster-whisper
    transcribes it ON THE RUNTIME -- no video audio ever touches the host,
    matching the teams-own-external-services spirit (the runtime is the
    tank's own Colab account; the tank sends code and reads stdout).
    Triple opt-in gate (_youtube_standby_enabled): without it the caller
    falls through to the honest recipe-2 error. Returns (text, None) or
    (None, error); fails closed -- a refused or cooldown slot is an honest
    error, never a fabricated transcript. `YOUTUBE_RESIDENTIAL_PROXY_URL`,
    when set, rides onto the runtime's yt-dlp call too."""
    if not _youtube_standby_enabled():
        return None, 'standby lane not enabled'
    vid = _youtube_video_id(url)
    if not vid:
        return None, 'could not resolve a YouTube video id from the URL'
    # Self-healing: Colab free-tier sessions die on idle, so a transcription
    # request re-provisions + re-warms when the session is not answering
    # (the warm pass is idempotent -- it only installs what is missing).
    if not _youtube_standby_ready():
        warmed, warm_msg = _youtube_standby_warm()
        if not warmed:
            return None, (f'standby session not alive and re-warm failed: '
                          f'{warm_msg[:200]}')
    proxy = (str(_load_env().get('YOUTUBE_RESIDENTIAL_PROXY_URL', '') or '').strip()
             or None)
    # One exec pass; CPU small model, generous timeout. The transcript is
    # capped to the same limit the captions path applies (chars guard).
    code = (
        "import json, os, subprocess, tempfile\n"
        "vid = {vid!r}\n"
        "lang = {lang!r}\n"
        "proxy = {proxy!r}\n"
        "model_size = {model_size!r}\n"
        "try:\n"
        "    with tempfile.TemporaryDirectory(prefix='ytw_') as tmp:\n"
        "        out = os.path.join(tmp, 'audio')\n"
        "        import shutil\n"
        "        # yt-dlp 2026.12+ auto-detects only deno; node must be named\n"
        "        # explicitly (EJS requirement for YouTube extraction).\n"
        "        js = ['--js-runtimes', 'node'] if shutil.which('node') else []\n"
        "        cmd = (['yt-dlp'] + js + ['-x', '--audio-format', 'mp3',\n"
        "               '--no-playlist', '-o', out, '--',\n"
        "               'https://www.youtube.com/watch?v=' + vid])\n"
        "        if proxy:\n"
        "            cmd = cmd[:1] + ['--proxy', proxy] + cmd[1:]\n"
        "        dl = subprocess.run(cmd, capture_output=True, text=True, timeout=560)\n"
        "        if dl.returncode != 0:\n"
        "            raise RuntimeError('yt-dlp download failed: ' + (dl.stderr or dl.stdout)[-300:])\n"
        "        import glob\n"
        "        files = glob.glob(out + '*')\n"
        "        if not files:\n"
        "            raise RuntimeError('yt-dlp produced no audio file')\n"
        "        from faster_whisper import WhisperModel\n"
        "        model = WhisperModel(model_size, device='cpu', compute_type='int8')\n"
        "        segments, info = model.transcribe(files[0], language=None if lang in ('en',) else lang)\n"
        "        text = ' '.join((s.text or '').strip() for s in segments)\n"
        "    print('__WHISPER__' + json.dumps({{'ok': True, 'text': text[:{max_chars}]}}))\n"
        "except Exception as e:\n"
        "    print('__WHISPER__' + json.dumps({{'ok': False, 'error': str(e)[:400]}}))\n"
    ).format(vid=_youtube_video_id(url), lang=lang, proxy=proxy,
             model_size=model_size, max_chars=_YOUTUBE_TRANSCRIPT_MAX_CHARS)
    try:
        rc, out = _colab_cli('exec', '-s', YOUTUBE_SESSION, '--timeout',
                             '1700', input=code, timeout=1800)
    except Exception as e:
        return None, f'standby exec failed: {type(e).__name__}: {e}'
    if rc != 0:
        return None, f'standby exec rc={rc}: {(out or "")[-300:]}'
    # Parse from the FULL output: the payload line can carry up to the
    # transcript cap (200k chars), so a tail slice would cut the marker.
    out = out or ''
    marker = out.rfind('__WHISPER__')
    if marker < 0:
        return None, f'standby exec produced no result marker: {out[-300:]}'
    try:
        payload = json.loads(out[marker + len('__WHISPER__'):].strip().splitlines()[0])
    except Exception:
        return None, f'standby exec result unreadable: {out[-200:]}'
    if not payload.get('ok'):
        return None, f'standby transcription failed: {payload.get("error")}'
    text = (payload.get('text') or '').strip()
    if len(text) < 40:
        return None, 'standby transcription effectively empty'
    return text, None
