
# ---------------------------------------------------------------------------
# Retrieval over the think tank's institutional memory (RAG, zero-dep).
#
# The tank's context assembly is keyword-shaped: library search is a literal
# substring scan, the working-guide is read wholesale, and nothing surfaces
# SEMANTICALLY related prior work. So a task about rate limiting never sees
# the retrospective about 429 storms unless the words overlap. This part
# builds a small embedding index over the two highest-value corpora -- the
# Library (which already contains the wiki bodies, they are files under
# library/wiki/) and the archived deliverables in task_archive -- and feeds
# retrieved anchors into three consumers: the library search agents already
# call for every task's context, the escalation prompt, and the grader.
#
# Embeddings are hashed sparse vectors: word unigrams plus character 3-grams,
# sublinear tf weighting, L2-normalized, hashed with md5 so the index is
# stable across restarts and CI. No numpy, no model download, no spend. The
# honest limit is lexical: no synonymy. The interface is the upgrade path --
# swapping _rag_embed for a real embedder changes nothing else.
#
# Search NEVER touches kv_state (the hot blob): the index lives in its own
# table and is refreshed incrementally by a bounded background pass, so a
# retrieval is one cached in-process scan plus python dot products (the row
# cache with a per-query COUNT/MAX probe landed 2026-11-15: at ~23k rows the
# old fetch-every-row-per-search path moved ~400 MB from Postgres and
# re-parsed ~every vector per query, and RSS climbed until the VM tank was
# OOM-killed).
# ---------------------------------------------------------------------------

_RAG_CHAR_NGRAM = 3
_RAG_MAX_DOC_CHARS = 24000
_RAG_MAX_FILE_BYTES = 262144
_RAG_DELIVERABLE_WINDOW = 300
_RAG_MIN_SCORE = 0.12


def _rag_stable_hash(token):
    import hashlib as _hashlib
    return int.from_bytes(
        _hashlib.md5(token.encode('utf-8', errors='replace')).digest()[:4],
        'big')


# pgvector sparsevec (2026-11-16): embeddings gain a native in-DB column
# (vec_sv) alongside the JSON text, so scoring can move into Postgres and
# the ~GB in-process parsed-vector cache can retire. sparsevec caps at 1e9
# declared dimensions; the feature ids are uint32 (md5[:4]), so vectors map
# into the 1e9 space with a deterministic remainder applied IDENTICALLY to
# docs and queries -- scoring is unchanged, and with <=400 features per doc
# the added collision probability is ~1e-4. The column is an accelerator,
# never load-bearing: sqlite (tests) has no pgvector and simply stores the
# literal as TEXT; if the extension is missing on Postgres everything
# keeps working off the JSON column.
_RAG_SV_DIMS = 1000000000


def _rag_sv_literal(dvec):
    """'{k:w,...}/<dims>' literal for the vec_sv sparsevec column."""
    if not dvec:
        return None
    pairs = ','.join(f'{int(k) % _RAG_SV_DIMS}:{float(w):.8g}'
                     for k, w in dvec.items())
    return '{' + pairs + '}/' + str(_RAG_SV_DIMS)


def _rag_tokens(text):
    """Lowercased word unigrams (len >= 2) plus character 3-grams, as a
    count vector over stable feature ids."""
    import re as _re
    counts = {}
    if not text:
        return counts
    text = str(text).lower()
    for tok in _re.findall(r'[a-z0-9]{2,}', text):
        key = _rag_stable_hash('w:' + tok)
        counts[key] = counts.get(key, 0) + 1
    compact = _re.sub(r'[^a-z0-9]+', ' ', text)
    for i in range(len(compact) - _RAG_CHAR_NGRAM + 1):
        gram = compact[i:i + _RAG_CHAR_NGRAM]
        if gram.strip() != gram or len(gram.strip()) < 2:
            continue
        key = _rag_stable_hash('c:' + gram)
        counts[key] = counts.get(key, 0) + 1
    return counts


def _rag_embed(text, cap=400):
    """Sparse L2-normalized embedding: sublinear tf (1 + log count) over the
    `cap` strongest features."""
    counts = _rag_tokens(text)
    if not counts:
        return {}
    kept = sorted(counts.items(), key=lambda kv: -kv[1])[:cap]
    vec = {k: 1.0 + math.log(c) for k, c in kept}
    norm = math.sqrt(sum(w * w for w in vec.values())) or 1.0
    return {k: w / norm for k, w in vec.items()}


# Village scoping (2026-11-01): every indexed doc carries the village it
# belongs to, so one village's institutional memory never surfaces in
# another's retrieval. Derivation follows the same path rules the library
# search already enforces (_library_path_village, 280): villages/ trees are
# their village, the flat legacy tree is 'main', and archived deliverables
# carry their own villageId. Rows with a NULL village (craft shared by
# design, like skill files, or legacy rows not yet backfilled) stay visible
# to every village -- shared knowledge, not another village's memory.


def _rag_ensure_table():
    _rag_ensure_pgvector()
    with _db() as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS rag_index (
            doc_id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            ref TEXT NOT NULL,
            title TEXT,
            room TEXT,
            text TEXT,
            vec TEXT,
            grade REAL,
            outcome TEXT,
            content_hash TEXT,
            updated_at REAL NOT NULL
        )''')
        # Village scoping, added after the table shipped: an existing index
        # migrates in place (NULL = shared/unknown until the pass backfills).
        # Check-then-alter, the memory.py idiom: a swallowed failed ALTER
        # would poison the whole Postgres transaction.
        existing_cols = {r[1] for r in conn.execute(
            'PRAGMA table_info(rag_index)')}
        if 'village_id' not in existing_cols:
            conn.execute('ALTER TABLE rag_index ADD COLUMN village_id TEXT')
        if 'vec_sv' not in existing_cols:
            conn.execute('ALTER TABLE rag_index ADD COLUMN vec_sv TEXT')
        conn.execute(
            'CREATE INDEX IF NOT EXISTS idx_rag_source ON rag_index (source)')


def _rag_ensure_pgvector():
    """Ensure the vector extension and the vec_sv column on Postgres, in its
    OWN transaction: a swallowed failure inside the main schema transaction
    would poison it (the memory.py idiom). sqlite has no pgvector; anything
    failing here leaves the JSON column authoritative and just skips the
    accelerator. Returns True once the column is known present."""
    global _RAG_PGVECTOR_OK
    if _RAG_PGVECTOR_OK:
        return True
    try:
        import db_backend as _dbm
        if not _dbm.is_postgres():
            return False
        with _db() as conn:
            conn.execute('CREATE EXTENSION IF NOT EXISTS vector')
            conn.execute('ALTER TABLE rag_index ADD COLUMN IF NOT EXISTS '
                         'vec_sv sparsevec(1000000000)')
        _RAG_PGVECTOR_OK = True
        return True
    except Exception:
        return False


_RAG_PGVECTOR_OK = False


def _rag_read_file_text(full):
    """Library file content for indexing: text-decodable, bounded, images and
    dotfiles excluded (the same exclusions _library_search_matches keeps --
    one policy, not two)."""
    if os.path.splitext(full)[1].lower() in INGEST_IMAGE_EXTENSIONS:
        return None
    try:
        if os.path.getsize(full) > _RAG_MAX_FILE_BYTES:
            return None
        with open(full, 'r', errors='replace') as f:
            return f.read(_RAG_MAX_DOC_CHARS)
    except OSError:
        return None


def _rag_candidates():
    """The corpus, as (doc_id, source, ref, title, room, village, text)
    tuples: every text file under the Library (wiki bodies included -- they
    are files under library/wiki/) and the most recent archived
    deliverables. Village derivation follows _library_path_village (280),
    the same rules the library search enforces at read time; a deliverable
    carries its own villageId."""
    out = []
    for root, _dirs, filenames in os.walk(LIBRARY_DIR):
        for fn in filenames:
            if fn.startswith('.'):
                continue
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, LIBRARY_DIR)
            body = _rag_read_file_text(full)
            if not body or not body.strip():
                continue
            out.append(('library:' + rel, 'library', rel,
                        os.path.splitext(fn)[0], '',
                        _library_path_village(rel), body))
    try:
        with _db() as conn:
            rows = conn.execute(
                'SELECT id, blob FROM task_archive '
                'ORDER BY updated_at DESC LIMIT ?',
                (_RAG_DELIVERABLE_WINDOW,)).fetchall()
    except Exception:
        rows = []
    for task_id, blob in rows:
        try:
            task = json.loads(blob)
        except Exception:
            continue
        parts = []
        for field in ('deliverableText', 'instructions', 'note'):
            body = (task.get(field) or '').strip()
            if body:
                parts.append(body)
        text = '\n\n'.join(parts)[:_RAG_MAX_DOC_CHARS]
        if not text:
            continue
        out.append(('deliverable:' + task_id, 'deliverable', task_id,
                    (task.get('title') or '')[:200],
                    (task.get('room') or '')[:40],
                    (task.get('villageId') or 'main'), text))
    return out


def _rag_row_outcome(task_ref):
    """The grade_outcomes verdict for a deliverable's task ref, when the
    calibration ledger has classified it."""
    try:
        with _db() as conn:
            row = conn.execute(
                'SELECT outcome FROM grade_outcomes WHERE task_ref = ? '
                'ORDER BY grade_ts DESC LIMIT 1', (task_ref,)).fetchone()
        return row[0] if row else None
    except Exception:
        return None


def _rag_index_pass(budget=60):
    """Incrementally index stale or missing documents, newest-first, at most
    `budget` per pass. Unchanged content only bumps its timestamp. Legacy
    rows with a NULL village get theirs backfilled without re-embedding.
    Returns {'indexed': n, 'skipped': n, 'pending': n}."""
    _rag_ensure_table()
    now = time.time()
    indexed = skipped = 0
    try:
        with _db() as conn:
            if _RAG_PGVECTOR_OK:
                cols = ('doc_id, content_hash, updated_at, village_id, vec_sv')
            else:
                cols = 'doc_id, content_hash, updated_at, village_id'
            known = {r[0]: tuple(r[1:]) for r in conn.execute(
                f'SELECT {cols} FROM rag_index')}
    except Exception as e:
        # A failed known-index build must not degrade silently: with known={}
        # EVERY candidate ranks new, the walk-order head of the Library
        # monopolizes the budget each pass, and deliverables (the tail of the
        # candidate list) are never indexed -- the near-duplicate hint went
        # blind for two weeks behind exactly this swallow (2026-11-16..12-02,
        # CompatRow slice KeyError). Log it rate-limited; a one-off DB blip
        # costs one degraded pass, a permanent failure is visible.
        global _RAG_KNOWN_FAIL_LAST_LOG
        _now = time.time()
        if _now - _RAG_KNOWN_FAIL_LAST_LOG > 300:
            _RAG_KNOWN_FAIL_LAST_LOG = _now
            print(f'[rag] known-index build failed, indexing blind this '
                  f'pass: {e}', flush=True)
        known = {}
    pending = []
    for doc_id, source, ref, title, room, village, text in _rag_candidates():
        # Postgres refuses NUL bytes inside text parameters (sqlite tolerated
        # them): a library file with a stray 0x00 killed every indexing pass
        # with "A string literal cannot contain NUL (0x00) characters" and
        # the calibration loop surfaced it every 30 minutes. Strip NULs
        # BEFORE the content hash so the stored digest always matches the
        # stored text (2026-11-07).
        text = (text or '').replace('\x00', '')
        title = (title or '').replace('\x00', '')
        digest = hashlib.sha256(text.encode('utf-8', errors='replace')).hexdigest()
        entry = known.get(doc_id)
        if entry and entry[0] == digest:
            if entry[2] != village:
                # Stamp the village in place (no re-embed): legacy rows that
                # never had a village, AND rows whose derivation changed --
                # a library file moved between villages (or out of one) must
                # follow its new path, or the old village keeps surfacing
                # knowledge that no longer lives there.
                try:
                    with _db() as conn:
                        conn.execute('UPDATE rag_index SET village_id = ? '
                                     'WHERE doc_id = ?', (village, doc_id))
                    indexed += 1
                except Exception:
                    pass
            if _RAG_PGVECTOR_OK and entry[3] is None:
                # Backfill the native vector in place (no re-embed): parse
                # the stored JSON once and store its sparsevec literal. The
                # hash->1e9 mapping is the same one queries use, so scores
                # are identical.
                try:
                    with _db() as conn:
                        row = conn.execute(
                            'SELECT vec FROM rag_index WHERE doc_id = ?',
                            (doc_id,)).fetchone()
                        if row and row[0]:
                            conn.execute(
                                'UPDATE rag_index SET vec_sv = ? '
                                'WHERE doc_id = ?',
                                (_rag_sv_literal(json.loads(row[0])), doc_id))
                except Exception:
                    pass
            if entry[1] < now - 7 * 86400:
                pending.append((0.0, now, doc_id, source, ref, title, room,
                                village, text, digest))
            skipped += 1
            continue
        pending.append((1.0, 0.0, doc_id, source, ref, title, room, village,
                        text, digest))
    pending.sort(key=lambda item: (-item[0], item[1]))
    done = 0
    for _stale_rank, _age, doc_id, source, ref, title, room, village, text, digest in pending:
        if done >= budget:
            break
        grade = None
        outcome = None
        if source == 'deliverable':
            try:
                with _db() as conn:
                    blob = conn.execute(
                        'SELECT blob FROM task_archive WHERE id = ?',
                        (ref,)).fetchone()
                task = json.loads(blob[0]) if blob else {}
                grade = task.get('grade') if isinstance(task, dict) else None
            except Exception:
                grade = None
            outcome = _rag_row_outcome(ref)
        vec = json.dumps(_rag_embed(text))
        sv = _rag_sv_literal(json.loads(vec))
        with _db() as conn:
            conn.execute(
                'INSERT INTO rag_index (doc_id, source, ref, title, room, '
                'village_id, text, vec, vec_sv, grade, outcome, content_hash, '
                'updated_at) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) '
                'ON CONFLICT(doc_id) DO UPDATE SET source = excluded.source, '
                'ref = excluded.ref, title = excluded.title, room = excluded.room, '
                'village_id = excluded.village_id, '
                'text = excluded.text, vec = excluded.vec, '
                'vec_sv = excluded.vec_sv, grade = excluded.grade, '
                'outcome = excluded.outcome, content_hash = excluded.content_hash, '
                'updated_at = excluded.updated_at',
                (doc_id, source, ref, title, room, village, text, vec, sv,
                 grade, outcome, digest, now))
        done += 1
        indexed += 1
    return {'indexed': indexed, 'skipped': skipped,
            'pending': max(0, len(pending) - done)}


_VEC_PARSE_CACHE = {}
_VEC_PARSE_CACHE_MAX = 8192


def _vec_parsed(vec_raw):
    """Parse one stored embedding vector, memoized by its raw JSON text
    (2026-11-02). _rag_search re-parsed EVERY row's vector per search --
    ~6612 rows x ~12 KB of JSON, ~80 MB parsed on every library search.
    The stored text for a doc only changes when the doc is re-indexed, so
    the parse result is stable; a bounded cache makes repeat searches
    pay for the changed rows only. Off the hot path's event loop since
    search_library moved to run_in_threadpool, but the CPU cost itself
    was worth killing."""
    if not vec_raw:
        return {}
    if vec_raw in _VEC_PARSE_CACHE:
        return _VEC_PARSE_CACHE[vec_raw]
    dvec = {int(k): v for k, v in json.loads(vec_raw).items()}
    if len(_VEC_PARSE_CACHE) >= _VEC_PARSE_CACHE_MAX:
        _VEC_PARSE_CACHE.clear()
    _VEC_PARSE_CACHE[vec_raw] = dvec
    return dvec


_RAG_SEARCH_CACHE = {}            # ref -> cached (parsed) row tuple
_RAG_SEARCH_SNAPSHOT = ()         # immutable reader-facing snapshot
_RAG_SEARCH_STATE = {'count': -1, 'max_ts': 0.0}
_RAG_SEARCH_LOCK = threading.Lock()
_RAG_SQL_FAIL_LAST_LOG = 0.0
_RAG_KNOWN_FAIL_LAST_LOG = 0.0


def _rag_release_row_cache():
    """Free the in-process parsed-index cache (the 2026-11-16 tracemalloc
    profile measured it at ~3.5 GB retained on the VM: every doc's parsed
    sparse vector plus its row tuple). Only the sqlite/fallback path needs
    this cache; once the SQL scorer is serving queries, holding it is pure
    waste. Cheap O(1) check per search; the actual clear runs once."""
    if _RAG_SEARCH_CACHE or _RAG_SEARCH_SNAPSHOT:
        with _RAG_SEARCH_LOCK:
            _RAG_SEARCH_CACHE.clear()
            globals()['_RAG_SEARCH_SNAPSHOT'] = ()
            _RAG_SEARCH_STATE['count'] = -1
            _RAG_SEARCH_STATE['max_ts'] = 0.0
        print('[rag] released in-process row cache (SQL scorer is serving)',
              flush=True)


def _rag_search_rows_sync():
    """One parsed in-process copy of the index, synced by delta.

    The row cache landed 2026-11-15 after the VM tank was OOM-killed:
    _rag_search used to fetch EVERY row's text + vector JSON per query
    (~400 MB moved from Postgres, every vector re-parsed), and the
    8192-slot parse memo thrashed once the index passed that size -- RSS
    climbed gigabytes per minute under the sim's steady search load.
    This cache holds one parsed dict per ref. The delta pass (same day,
    after the cache's own full reload churned ~2 GB every time the index
    pass purged stale rows and shrank COUNT) scans the cheap (ref,
    updated_at) projection: new/changed refs are fetched in bounded
    chunks, refs gone from the table are dropped from the cache, and an
    unchanged index costs one COUNT/MAX probe per query."""
    global _RAG_SEARCH_SNAPSHOT
    # Never build the giant in-process cache on a Postgres box where the SQL
    # scorer is the engine: the cache holds a parsed sparse vector per doc
    # (~3.5 GB at the VM's index size, measured 2026-11-16). It belongs to
    # the sqlite/fallback path only.
    try:
        import db_backend as _dbm
        if _RAG_PGVECTOR_OK and _dbm.is_postgres():
            print('[rag] row cache requested on the SQL path -- refusing to '
                  'build it (searches score in Postgres)', flush=True)
            return ()
    except Exception:
        pass
    with _db() as conn:
        count, max_ts = conn.execute(
            'SELECT COUNT(*), COALESCE(MAX(updated_at), 0) FROM '
            'rag_index').fetchone()
    state = _RAG_SEARCH_STATE
    if count == state['count'] and max_ts <= state['max_ts'] \
            and _RAG_SEARCH_SNAPSHOT:
        return _RAG_SEARCH_SNAPSHOT
    with _RAG_SEARCH_LOCK:
        if (count == state['count'] and max_ts <= state['max_ts']
                and _RAG_SEARCH_SNAPSHOT):
            return _RAG_SEARCH_SNAPSHOT
        if not _RAG_SEARCH_SNAPSHOT:
            # First build after a restart: one full load, then deltas only.
            # Keyed by doc_id (the primary key), NOT ref: refs are NOT
            # unique -- hybrid docs reuse their task id as ref, so
            # deliverable:task-N and hybrid:<agent>:task-N can both exist
            # (2026-11-16: 626 duplicate refs on the live index). A ref
            # key silently kept one arbitrary row per ref and DROPPED the
            # rest from retrieval.
            with _db() as conn:
                rows = conn.execute(
                    'SELECT doc_id, source, ref, title, room, village_id, '
                    'text, vec, updated_at FROM rag_index').fetchall()
            cache = _RAG_SEARCH_CACHE
            cache.clear()
            newest = 0.0
            for doc_id, source, ref, title, room, village_id, text, \
                    vec_raw, ts in rows:
                try:
                    dvec = {int(k): v
                            for k, v in json.loads(vec_raw).items()}
                except Exception:
                    continue
                if not dvec:
                    continue
                cache[doc_id] = (source, ref, title, room, village_id,
                                 (text or '')[:240], dvec, ts)
                if ts > newest:
                    newest = ts
            state['count'] = count
            state['max_ts'] = max(newest, max_ts)
            _RAG_SEARCH_SNAPSHOT = tuple(cache.values())
            return _RAG_SEARCH_SNAPSHOT
        # Delta pass: a shrank count (the index pass purging stale rows) or
        # fresh rows both land here. The (doc_id, updated_at) projection is
        # ~1 MB for a 23k-row index -- never the blobs, never the vectors.
        with _db() as conn:
            live = dict(conn.execute(
                'SELECT doc_id, updated_at FROM rag_index').fetchall())
        stale = [doc_id for doc_id in _RAG_SEARCH_CACHE
                 if doc_id not in live]
        for doc_id in stale:
            _RAG_SEARCH_CACHE.pop(doc_id, None)
        fetch = [doc_id for doc_id, ts in live.items()
                 if doc_id not in _RAG_SEARCH_CACHE
                 or _RAG_SEARCH_CACHE[doc_id][7] != ts]
        for i in range(0, len(fetch), 200):
            batch = fetch[i:i + 200]
            marks = ','.join('?' * len(batch))
            with _db() as conn:
                rows = conn.execute(
                    'SELECT doc_id, source, ref, title, room, village_id, '
                    'text, vec, updated_at FROM rag_index '
                    f'WHERE doc_id IN ({marks})',
                    tuple(batch)).fetchall()  # nosec B608 -- '?' placeholders
            for doc_id, source, ref, title, room, village_id, text, \
                    vec_raw, ts in rows:
                try:
                    dvec = {int(k): v
                            for k, v in json.loads(vec_raw).items()}
                except Exception:
                    continue
                if not dvec:
                    continue
                _RAG_SEARCH_CACHE[doc_id] = (source, ref, title, room,
                                             village_id, (text or '')[:240],
                                             dvec, ts)
        state['count'] = count
        state['max_ts'] = max_ts
        _RAG_SEARCH_SNAPSHOT = tuple(_RAG_SEARCH_CACHE.values())
        return _RAG_SEARCH_SNAPSHOT


def _rag_search_sql(qvec, k, min_score, sources, village):
    """Score in Postgres over the native sparsevec column. Returns hits, or
    None when the SQL path is unavailable (no pgvector / no Postgres) so the
    caller falls back to the legacy in-process loop. Score semantics are
    IDENTICAL to the Python loop: cosine similarity of L2-normalized sparse
    vectors (pgvector's <=> is cosine DISTANCE), the same min_score floor,
    the same village/source scoping. Any query failure returns None -- the
    accelerator never breaks retrieval."""
    if not _RAG_PGVECTOR_OK:
        return None
    try:
        import db_backend as _dbm
        if not _dbm.is_postgres():
            return None
    except Exception:
        return None
    qlit = _rag_sv_literal(qvec)
    if not qlit:
        return []
    where = ['vec_sv IS NOT NULL']
    args = []
    if sources:
        where.append('source IN ('
                     + ', '.join(['?'] * len(sources)) + ')')
        args.extend(sources)
    if village:
        where.append('(village_id IS NULL OR village_id = ?)')
        args.append(village)
    sql = ('SELECT source, ref, title, room, '
           "COALESCE(LEFT(text, 240), '') AS snippet, "
           '1 - (vec_sv <=> ?::sparsevec) AS score '
           f'FROM rag_index WHERE {" AND ".join(where)} '
           'AND 1 - (vec_sv <=> ?::sparsevec) >= ? '
           'ORDER BY score DESC, ref ASC LIMIT ?')
    try:
        with _db() as conn:
            # Placeholder pairing: SELECT score ?; sources ?s; village ?;
            # WHERE score ?; >= ?; LIMIT ?. (An extra qlit here meant every
            # live query failed with 'not all arguments converted' and --
            # before the None-fallback fix above -- silently flipped the
            # tank onto the 3.5 GB row cache. CI never saw it: sqlite stands
            # the SQL path down, so the bug only fired on Postgres.)
            rows = conn.execute(sql, tuple([qlit] + args
                                           + [qlit, min_score, k])
                                ).fetchall()
    except Exception as e:
        # Transient Postgres failure while the SQL scorer is the expected
        # engine: return [] (this query scores nothing) rather than None,
        # because None silently flips the caller onto the in-process row
        # cache -- whose first build loads the whole rag_index and retains
        # ~3.5 GB of parsed vectors for the life of the process (measured
        # on the VM 2026-11-16). Retrieval misses one query during a DB
        # blip; memory never balloons. Log rate-limited.
        global _RAG_SQL_FAIL_LAST_LOG
        now = time.time()
        if now - _RAG_SQL_FAIL_LAST_LOG > 300:
            _RAG_SQL_FAIL_LAST_LOG = now
            print(f'[rag] sql scoring failed, returning no hits this query '
                  f'(not falling back to the row cache): {e}', flush=True)
        return []
    return [{'source': s, 'ref': r, 'title': t, 'room': ro,
             'score': round(float(sc), 4), 'snippet': sn}
            for s, r, t, ro, sn, sc in rows]


def _rag_search(query, k=5, min_score=_RAG_MIN_SCORE, sources=None,
                village=None):
    """Ranked semantic hits over the index: cosine similarity (the vectors
    are L2-normalized, so a dot product), min_score floor to keep noise out,
    optional source filter. `village` scopes the retrieval the way the wiki
    already scopes reads: docs stamped with another village are excluded;
    NULL-village docs (shared craft, legacy rows) stay visible to all.
    Empty index or empty query -> []. DB-only: no model calls, safe on
    decision paths. Postgres with the native vector scores in-database
    (_rag_search_sql); everything else scores the in-process cache."""
    qvec = _rag_embed(query, cap=200)
    if not qvec:
        return []
    try:
        sql_hits = _rag_search_sql(qvec, k, min_score, sources, village)
    except Exception:
        sql_hits = None
    if sql_hits is not None:
        # The SQL scorer just served a query: the sqlite-era row cache is
        # dead weight -- release it if an earlier fallback ever built one.
        _rag_release_row_cache()
        return sql_hits
    try:
        rows = _rag_search_rows_sync()
    except Exception:
        return []
    hits = []
    for source, ref, title, room, village_id, snippet, dvec, _ts in rows:
        if sources and source not in sources:
            continue
        if village and village_id is not None and village_id != village:
            continue
        # json.dumps stringifies dict keys; the embeddings were ints.
        if len(qvec) < len(dvec):
            score = sum(w * dvec.get(key, 0.0) for key, w in qvec.items())
        else:
            score = sum(w * qvec.get(key, 0.0) for key, w in dvec.items())
        if score >= min_score:
            hits.append({'source': source, 'ref': ref, 'title': title,
                         'room': room, 'score': round(score, 4),
                         'snippet': snippet})
    hits.sort(key=lambda h: -h['score'])
    return hits[:k]


def _rag_room_anchors(room, exclude_ref=None, k=2, village=None):
    """Calibration anchors for the grader: recent comparable deliverables in
    the SAME room, with their grade and -- when the outcome ledger has
    classified them -- what happened next. A judge that sees what an 8 looked
    like, and that one apparently-strong deliverable later came back for
    rework, grades against the room's real bar instead of its own reflex.
    `village` keeps the bar the grader sees inside its own village (NULL
    village rows stay visible -- shared craft). Best-effort: [] on any
    failure."""
    try:
        _rag_ensure_table()
        with _db() as conn:
            where = ("source = 'deliverable' AND room = ? AND grade IS NOT NULL")
            args = [room]
            if village:
                where += ' AND (village_id IS NULL OR village_id = ?)'
                args.append(village)
            rows = conn.execute(
                f'SELECT ref, title, grade FROM rag_index WHERE {where} '
                'ORDER BY updated_at DESC LIMIT 12', tuple(args)).fetchall()
    except Exception:
        return []
    anchors = []
    for ref, title, grade in rows:
        if exclude_ref and ref == exclude_ref:
            continue
        # Outcome read LIVE, not from the index row: verdicts mature after
        # indexing (a held deliverable can later flip to rework), and the
        # grader should never quote a stale verdict.
        outcome = _rag_row_outcome(ref)
        verdict = ''
        if outcome == 'held':
            verdict = ' and it held up'
        elif outcome == 'rework':
            verdict = ' and it later came back for rework'
        try:
            grade_text = f'{float(grade):.0f}'
        except (TypeError, ValueError):
            grade_text = '?'
        anchors.append(
            f'Comparable prior deliverable in this room, "{title}" ({ref}), '
            f'was graded {grade_text}/10{verdict}.')
        if len(anchors) >= k:
            break
    return anchors


def _rag_status():
    """Operator visibility: what is indexed, how fresh, is the pass keeping
    up. DB-only."""
    _rag_ensure_table()
    out = {'sources': {}, 'pendingEstimate': None}
    try:
        with _db() as conn:
            for source, n, newest in conn.execute(
                    'SELECT source, COUNT(*), MAX(updated_at) FROM rag_index '
                    'GROUP BY source'):
                out['sources'][source] = {
                    'docs': n,
                    'newestAgeS': round(time.time() - newest, 1) if newest else None}
            out['pendingEstimate'] = max(
                0, len(_rag_candidates()) - sum(
                    s['docs'] for s in out['sources'].values()))
    except Exception:
        pass
    return out
