# News Desk (operator, 2026-12-18): the tank shares judged candidates on a
# surface the operator steers; selection taste and tank application are
# deliberately separate channels.
#
# Contract (three rules, in priority order):
# 1. A vote (like/dismiss) moves SELECTION taste only. It never mints work,
#    never writes the library, never touches the village. Liking a paper
#    about Rust does not schedule a Rust migration.
# 2. 'Work on' is an explicit second button. It mints ONE card into the
#    queue with the item's URL, excerpt and the operator's note.
# 3. Whether anything from an assigned item applies to the tank is the
#    village's normal judgment on the card (versions in use, fleet posture),
#    not a side effect of selection. The desk filters candidates; the
#    constitution filters adoptions.
#
# Candidates come from the existing RSS registry ring buffer (integrations/
# rss.py poll loop + watchlist topic matching). Each new item gets ONE Jev
# decision (pick-one-of-N: signal / facts / hype / junk) scored against this
# tank's context. Ranking is deterministic: class weight x confidence x
# freshness x watchlist-topic boost x operator taste weights.

import hashlib

NEWS_CLASS_WEIGHTS = {'signal': 1.0, 'facts': 0.7, 'hype': 0.25,
                      'junk': 0.0, 'unjudged': 0.5, 'pinned': 1.3}
NEWS_PIN_BOOST = 2.0
NEWS_JUDGE_BUDGET = int(
    os.environ.get('NEWS_JUDGE_BUDGET', '8'))
NEWS_DESK_INTERVAL_S = max(300, int(os.environ.get('NEWS_DESK_INTERVAL_S', '900')))
NEWS_KEEP_LIMIT = 60
NEWS_TASTE_STEP = 0.25
NEWS_TASTE_CLAMP = 4.0
NEWS_CANDIDATE_WINDOW_MS = 48 * 3600 * 1000

_NEWS_CRITERIA = {
    'signal': ('Actionable for THIS tank right now: an autonomous agent fleet '
               'running GLM-family models on OpenRouter, self-hosted on one '
               'Ubuntu VM, with published code, a flag, a release, or a number '
               'the operator could act on this week.'),
    'facts': ('Objectively true and relevant but not actionable now: a record, '
              'a measurement, a standard, a benchmark result.'),
    'hype': ('Attention without substance: "changes everything", no release, '
             'no code, no number.'),
    'junk': ('Not worth the operator\'s attention at all.'),
}


def _news_ensure():
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('''CREATE TABLE IF NOT EXISTS news_items (
            id TEXT PRIMARY KEY, url TEXT, title TEXT, excerpt TEXT,
            feed_id TEXT, topics TEXT, item_class TEXT, confidence REAL,
            cost REAL, score REAL, first_seen REAL, status TEXT, vote TEXT,
            assigned_task_id TEXT)''')
        conn.execute('''CREATE TABLE IF NOT EXISTS news_taste (
            key TEXT PRIMARY KEY, weight REAL)''')
    # Source feeds: arXiv cs.CR (crypto/security preprints) and Hacker News
    # frontpage. Registry is DB-backed; add idempotently at boot.
    try:
        for fid, name, url, interval in (
                ('arxiv_cs_cr', 'arXiv cs.CR', 'https://rss.arxiv.org/rss/cs.CR', 3600),
                ('hnrss_frontpage', 'Hacker News frontpage', 'https://hnrss.org/frontpage', 900)):
            with _db() as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute('SELECT id FROM rss_feeds WHERE id = ?', (fid,)).fetchone()
            if row is None:
                _rss_feed_upsert({'id': fid, 'name': name, 'url': url,
                                  'interval_s': interval}, status='active')
                _load_rss_feeds()
                log_action(None, 'news_desk_feed_added', {'feedId': fid, 'url': url})
    except Exception:
        # Import-time guard: a seeding failure (fresh test DB without the
        # schema yet, locked DB) must never take the server down. The desk
        # re-checks feeds on every pass anyway via _news_prune; seeding is
        # best-effort.
        pass


def _news_candidates():
    """Dedupe recent ring-buffer items across all feeds; oldest-first return."""
    now_ms = time.time() * 1000
    seen, out = set(), []
    for feed_id in list(_RSS_BUFFER.keys()):
        for it in _rss_recent(feed_id, max_items=80):
            link = (it.get('link') or '').strip()
            title = (it.get('title') or '').strip()
            if not title:
                continue
            if not link:
                link = 'nolink:' + hashlib.sha1(title.encode()).hexdigest()
            if (now_ms - float(it.get('ts') or 0)) > NEWS_CANDIDATE_WINDOW_MS:
                continue
            if link in seen:
                continue
            seen.add(link)
            out.append({'feed_id': feed_id, 'title': title[:200],
                        'link': link,
                        'summary': (it.get('summary') or '')[:500],
                        'topics': list(it.get('matchedTopics') or []),
                        'ts': float(it.get('ts') or 0)})
    out.sort(key=lambda c: c['ts'])
    return out


def _news_judge(item):
    """One Jev decision per item. Returns (item_class, confidence, cost).
    Fails closed to ('unjudged', 0.0, 0.0) -- an unjudged item still shows on
    the desk (weight 0.5) rather than silently vanishing."""
    text = item['title'] + (' -- ' + item['summary'] if item['summary'] else '')
    try:
        data = _call_openrouter_decision_sync(
            _jev_model(), {'messages': [], 'signals': {}},
            {'_kind': 'news_desk_hfs',
             'choice': {'type': 'choice',
                        'instructions': ('Classify this item for the operator '
                                         'of an autonomous-agent think tank: '
                                         '"' + text + '".'),
                        'criteria': _NEWS_CRITERIA}})
        choice, confidence, cost = _jev_choice(data)
    except Exception as exc:
        log_action(None, 'news_judge_failed', {'error': str(exc)[:200]})
        return 'unjudged', 0.0, 0.0
    if choice not in _NEWS_CRITERIA:
        return 'unjudged', 0.0, cost or 0.0
    return choice, float(confidence or 0.0), float(cost or 0.0)


def _news_taste_read():
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute('SELECT key, weight FROM news_taste').fetchall()
    return {r['key']: float(r['weight']) for r in rows}


def _news_score(item, item_class, confidence, taste):
    now_s = time.time()
    age_h = max(0.0, (now_s - item['ts'] / 1000.0) / 3600.0)
    freshness = 1.0 / (1.0 + age_h / 12.0)
    boost = 0.0
    for topic in item.get('topics') or []:
        boost += max(0.0, taste.get('topic:' + topic, 0.0))
    boost += max(0.0, taste.get('source:' + item['feed_id'], 0.0))
    return (NEWS_CLASS_WEIGHTS.get(item_class, 0.5) * max(0.05, confidence)
            * freshness * (1.0 + boost))


def _news_upsert(conn, item, item_class, confidence, cost, score):
    conn.execute('''INSERT INTO news_items
        (id, url, title, excerpt, feed_id, topics, item_class, confidence,
         cost, score, first_seen, status, vote, assigned_task_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', NULL, NULL)
        ON CONFLICT(id) DO UPDATE SET score = excluded.score,
            item_class = excluded.item_class,
            confidence = excluded.confidence''',
        (item['link'], item['link'], item['title'], item['summary'],
         item['feed_id'], json.dumps(item.get('topics') or []),
         item_class, confidence, cost, score, time.time()))


def _news_desk_pass():
    """Judge and rank new ring-buffer items. Jev budget per pass bounds cost;
    unjudged leftovers wait for the next pass."""
    candidates = _news_candidates()
    if not candidates:
        return {'judged': 0, 'kept': 0}
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        known = {r['id'] for r in
                 conn.execute('SELECT id FROM news_items').fetchall()}
    fresh = [c for c in candidates if c['link'] not in known]
    if not fresh:
        return {'judged': 0, 'kept': 0}
    taste = _news_taste_read()
    judged = kept = 0
    for item in fresh:
        if judged >= NEWS_JUDGE_BUDGET:
            break
        item_class, confidence, cost = _news_judge(item)
        judged += 1
        if item_class == 'junk':
            continue
        score = _news_score(item, item_class, confidence, taste)
        with _db() as conn:
            conn.row_factory = sqlite3.Row
            _news_upsert(conn, item, item_class, confidence, cost, score)
        kept += 1
    _news_prune()
    if kept:
        log_action(None, 'news_desk_pass', {'judged': judged, 'kept': kept})
    return {'judged': judged, 'kept': kept}


def _news_prune():
    """Retention policy (operator, 2026-12-18): the desk is a daily river.
    Unacted feed items expire after 24 hours and are replaced by the next
    curated pass. Explicit operator actions persist: pinned items, liked
    items, and items with an assigned card still in flight. Dismissed rows
    are deleted at once -- taste was already applied at vote time, and
    deleting them lets a later pin of the same URL work."""
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        # A pinned row is never auto-pruned as junk: the model may disagree
        # with the operator's explicit capture (live 2026-12-18: a test pin
        # got judged junk and vanished). The badge still shows the judgment;
        # only the operator's dismiss removes a pin.
        conn.execute("DELETE FROM news_items WHERE item_class = 'junk' "
                     "AND feed_id != 'pinned'")
        conn.execute("DELETE FROM news_items WHERE status = 'dismissed'")
        conn.execute('''DELETE FROM news_items
                        WHERE status = 'new'
                        AND feed_id != 'pinned'
                        AND first_seen < ?''', (time.time() - 86400,))
        rows = conn.execute('''SELECT id, status, feed_id FROM news_items
                               ORDER BY score DESC''').fetchall()
        feed_rows = [r for r in rows
                     if r['status'] not in ('liked', 'assigned')
                     and r['feed_id'] != 'pinned']
        for row in feed_rows[NEWS_KEEP_LIMIT:]:
            conn.execute('DELETE FROM news_items WHERE id = ?', (row['id'],))


async def _news_desk_loop():
    while True:
        try:
            await asyncio.to_thread(_news_desk_pass)
        except Exception as exc:
            log_action(None, 'news_desk_loop_error', {'error': str(exc)[:200]})
        await asyncio.sleep(NEWS_DESK_INTERVAL_S)


@app.get('/api/news')
async def news_desk(request: Request):
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'operator session required'}, status_code=403)
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute(
            '''SELECT * FROM news_items WHERE status != 'dismissed'
               ORDER BY score DESC LIMIT ?''', (NEWS_KEEP_LIMIT,)).fetchall()]
    for row in rows:
        row['topics'] = json.loads(row.get('topics') or '[]')
        row['ageMin'] = max(0, int((time.time() - row['first_seen']) / 60))
    return JSONResponse({'items': rows, 'taste': _news_taste_read()})


def _news_apply_vote(item, vote):
    """Vote mutates taste ONLY. The topics and source the operator reacted to
    get nudged up or down so future selection shifts; nothing else happens."""
    delta = NEWS_TASTE_STEP if vote == 'like' else -NEWS_TASTE_STEP
    keys = ['source:' + item['feed_id']] + \
           ['topic:' + t for t in (item.get('topics') or [])]
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        for key in keys:
            row = conn.execute('SELECT weight FROM news_taste WHERE key = ?',
                               (key,)).fetchone()
            weight = float(row['weight']) if row else 0.0
            weight = max(-NEWS_TASTE_CLAMP,
                         min(NEWS_TASTE_CLAMP, weight + delta))
            conn.execute('''INSERT INTO news_taste (key, weight)
                            VALUES (?, ?) ON CONFLICT(key)
                            DO UPDATE SET weight = excluded.weight''',
                         (key, weight))
        conn.execute('UPDATE news_items SET status = ?, vote = ? WHERE id = ?',
                     ('liked' if vote == 'like' else 'dismissed', vote,
                      item['id']))


@app.post('/api/news/vote')
async def news_vote(request: Request):
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'operator session required'}, status_code=403)
    body = await request.json()
    item_id, vote = body.get('itemId'), body.get('vote')
    if vote not in ('like', 'dismiss'):
        return JSONResponse({'error': 'vote must be like or dismiss'}, status_code=400)
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute('SELECT * FROM news_items WHERE id = ?',
                           (item_id,)).fetchone()
    if row is None:
        return JSONResponse({'error': 'unknown item'}, status_code=404)
    item = dict(row)
    item['topics'] = json.loads(item.get('topics') or '[]')
    await asyncio.to_thread(_news_apply_vote, item, vote)
    # The log line is the audit that a vote changed taste and NOTHING else:
    # no workQueue touch, no library write.
    log_action('player', 'news_vote', {'itemId': item_id, 'vote': vote,
                                       'title': item['title'][:80],
                                       'note': 'taste-only: no work minted'},
               authorized=True)
    return JSONResponse({'ok': True, 'taste': _news_taste_read()})


def _news_assign_item(state_obj, item, note):
    """The explicit second channel: ONE card, operator note attached. Whether
    the card's findings apply to the tank is the village's judgment."""
    import sim as _sim
    instructions = (
        'Operator picked this from the news desk to work on. Source: '
        + item['url'] + '\nExcerpt: ' + (item['excerpt'] or '')[:400]
        + ('\nOperator note: ' + note if note else '')
        + '\nAssess what (if anything) applies to this tank given what we '
          'actually run; file findings in the library. Do not change tank '
          'configuration without operator approval.')
    task_ids = _sim.queue_work(state_obj, [{
        'title': ('[NEWS] ' + item['title'])[:140],
        'room': None,
        'instructions': instructions,
        'taskType': 'report',
        'deliverable': 'report',
        'priority': 'low',
        'feature': 'news-desk:' + item['id'][:12],
    }])
    return task_ids


@app.post('/api/news/assign')
async def news_assign(request: Request):
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'operator session required'}, status_code=403)
    body = await request.json()
    item_id = body.get('itemId')
    note = str(body.get('note') or '')[:500]
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute('SELECT * FROM news_items WHERE id = ?',
                           (item_id,)).fetchone()
    if row is None:
        return JSONResponse({'error': 'unknown item'}, status_code=404)
    item = dict(row)
    task_ids = await asyncio.to_thread(_news_assign_item, state, item, note)
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('''UPDATE news_items SET status = 'assigned',
                        assigned_task_id = ? WHERE id = ?''',
                     (json.dumps(task_ids or []) if task_ids else None, item_id))
    log_action('player', 'news_assign', {'itemId': item_id,
                                         'title': item['title'][:80],
                                         'note': note[:200],
                                         'tasks': task_ids}, authorized=True)
    return JSONResponse({'ok': True, 'tasks': task_ids})


def _news_pin_token():
    """A server-held secret for the operator's own capture shortcuts (iOS
    share sheet, bookmarklet). Mirrors the agent-key pattern: the token never
    leaves the server except through the session-gated desk page, and it
    authorizes exactly one endpoint."""
    token = _get_setting('news_pin_token')
    if not token:
        import secrets
        token = secrets.token_hex(16)
        _set_setting('news_pin_token', token)
    return token


def _news_pin_authorized(request):
    if verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return True
    header = request.headers.get('x-operator-token', '')
    return bool(header) and header == _news_pin_token()


def _news_pin_taste_bump(topics):
    """Pinning is a strong like: double-step taste on the item's topics and
    the pinned source so future sweeps lean that way."""
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        for key in (['source:pinned'] + ['topic:' + t for t in (topics or [])]):
            row = conn.execute('SELECT weight FROM news_taste WHERE key = ?',
                               (key,)).fetchone()
            weight = float(row['weight']) if row else 0.0
            weight = max(-NEWS_TASTE_CLAMP,
                         min(NEWS_TASTE_CLAMP,
                             weight + NEWS_TASTE_STEP * 2))
            conn.execute('''INSERT INTO news_taste (key, weight)
                            VALUES (?, ?) ON CONFLICT(key)
                            DO UPDATE SET weight = excluded.weight''',
                         (key, weight))


@app.post('/api/news/pin')
async def news_pin(request: Request):
    """Pinterest-style capture: the operator saves a link found anywhere
    (an X post, a blog, a repo) straight into the desk. Pinned items are
    pre-taste-selected by definition: scored to the top for the day and
    tasted doubly. Judging still runs so the badge reflects substance."""
    if not _news_pin_authorized(request):
        return JSONResponse({'error': 'operator session or pin token required'},
                            status_code=403)
    body = await request.json()
    url = str(body.get('url') or '').strip()
    if not (url.startswith('http://') or url.startswith('https://')):
        return JSONResponse({'error': 'url must be http(s)'}, status_code=400)
    title = str(body.get('title') or '').strip()[:200] or url
    note = str(body.get('note') or '').strip()[:500]
    topics = [str(t)[:60] for t in (body.get('topics') or ['pinned'])][:8]
    item_id = hashlib.sha1(url.encode()).hexdigest()
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute('SELECT id FROM news_items WHERE id = ?',
                           (item_id,)).fetchone()
    if row is not None:
        return JSONResponse({'ok': True, 'itemId': item_id,
                             'alreadyPinned': True})
    item = {'feed_id': 'pinned', 'title': title,
            'link': url, 'summary': note, 'topics': topics,
            'ts': time.time() * 1000}
    judged_class, confidence, cost = await asyncio.to_thread(
        _news_judge, item)
    freshness = 1.0
    boost = sum(max(0.0, _news_taste_read().get('topic:' + t, 0.0))
                for t in topics)
    score = (NEWS_CLASS_WEIGHTS.get(judged_class, 0.5)
             * max(0.05, confidence) * freshness * (1.0 + boost)
             * NEWS_PIN_BOOST)
    with _db() as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('''INSERT INTO news_items
            (id, url, title, excerpt, feed_id, topics, item_class,
             confidence, cost, score, first_seen, status, vote,
             assigned_task_id)
            VALUES (?, ?, ?, ?, 'pinned', ?, ?, ?, ?, ?, ?, 'new',
                    NULL, NULL)''',
            (item_id, url, title, note, json.dumps(topics), judged_class,
             confidence, cost, score, time.time()))
    _news_prune()
    _news_pin_taste_bump(topics)
    log_action('player', 'news_pin', {'itemId': item_id, 'url': url,
                                      'title': title[:80], 'topics': topics},
               authorized=True)
    return JSONResponse({'ok': True, 'itemId': item_id,
                         'itemClass': judged_class, 'score': round(score, 3)})


@app.get('/api/news/pin-token')
async def news_pin_token(request: Request):
    if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)):
        return JSONResponse({'error': 'operator session required'}, status_code=403)
    return JSONResponse({'token': _news_pin_token()})


_news_ensure()
