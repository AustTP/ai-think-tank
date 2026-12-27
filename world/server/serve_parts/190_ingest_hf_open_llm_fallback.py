

def _ingest_hf_open_llm_fallback(models):
    """Fallback metric for open-weights models the Artificial Analysis index
    never measured (Mistral NeMo, Llama 3.1 70B, ...): their MMLU-Pro score
    from the archived HF Open LLM Leaderboard. Matched exactly through each
    catalog entry's hugging_face_id where present, else by normalized name.
    INSERT OR IGNORE: an existing row -- player research, an AA score -- is
    never clobbered by a fallback. pyarrow is an optional dependency; when it
    is not installed the fallback is skipped with a log line, exactly like the
    other optional ingestion dependencies (openpyxl, pypdf, ...)."""
    import urllib.request as _ur
    try:
        import pyarrow.parquet  # noqa: F401 -- availability guard
    except ImportError:
        print('[model-tiers] pyarrow not installed, skipping HF Open LLM fallback', flush=True)
        return 0
    parquet_url = _get_data_source('hf_contents_parquet_url')
    source_url = _get_data_source('hf_contents_source_url') or parquet_url
    if not parquet_url:
        print('[model-tiers] data source hf_contents_parquet_url unset -- skipping HF Open LLM fallback', flush=True)
        return 0
    try:
        with _ur.urlopen(parquet_url, timeout=20) as resp:  # nosec B310 -- URL comes from the operator registry, not user input
            meta = json.loads(resp.read().decode('utf-8', 'ignore'))
        data_url = (meta.get('parquet_files') or [{}])[0].get('url')
        if not data_url:
            return 0
        with _ur.urlopen(data_url, timeout=60) as resp:  # nosec B310 -- URL comes from the operator registry, not user input
            data = resp.read()
    except Exception:
        return 0
    hf = _parse_hf_contents(data)
    if not hf:
        return 0
    now = time.time()
    added = 0
    with _db() as conn:
        for m in models:
            mid = m['id']
            hf_id = m.get('hugging_face_id')
            value = hf.get(str(hf_id).lower()) if hf_id else None
            if value is None:
                # No exact hub id: match by name tokens. Prefer the SHORTEST
                # hub id that contains the catalog name's tokens -- fine-tunes
                # carry extra tokens (DPO, remix, ...), so the closest base
                # identity wins.
                nt = _benchmark_name_tokens(m.get('name') or mid)
                best_id, best_len = None, None
                for hub_id, score in hf.items():
                    if not nt or score is None:
                        continue
                    if nt <= _benchmark_name_tokens(hub_id) and (best_len is None or len(_benchmark_name_tokens(hub_id)) < best_len):
                        best_id, best_len = hub_id, len(_benchmark_name_tokens(hub_id))
                if best_id is not None:
                    value = hf[best_id]
            if value is None:
                continue
            cur = conn.execute(
                'INSERT OR IGNORE INTO model_benchmark_scores (model_id, benchmark, score, source_url, evaluator, checked_at) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                (mid, 'MMLU-Pro', value, source_url, EVALUATOR_HUGGINGFACE, now),
            )
            if cur.rowcount:
                added += 1
    return added


# --- multi-provider catalog -------------------------------------------------
# A model id that is a provider's OWN meta-router, not a real model:
# routing through one would hand the tank's model choice to the vendor's
# router stacked on top of the tank's own JEV routing. Never stored, never
# scored, never picked, no matter which provider lists it.
_PROVIDER_ROUTER_MODELS = {'jev-router'}

# Provider registry: catalog name -> name of the module-level fetcher that
# returns that provider's OpenRouter-shaped model list. Resolved through
# globals() AT CALL TIME so tests and operators can monkeypatch any fetcher
# without touching the registry. Adding a provider is one fetcher plus one
# entry here -- nothing downstream knows OpenRouter's name except the call
# transport the tier picks are dialed through.
PROVIDER_CATALOGS = {
    'openrouter': '_fetch_openrouter_catalog_sync',
    'straitly': '_fetch_straitly_catalog_sync',
    'cheaperinference': '_fetch_cheaperinference_catalog_sync',
    'nous': '_fetch_nous_catalog_sync',
    'deeprelay': '_fetch_deeprelay_catalog_sync',
    'martllm': '_fetch_martllm_catalog_sync',
    'explabs': '_fetch_explabs_catalog_sync',
}

# Tier-distinct rule (operator, 2026-11-24): sublow/low/mid/high are distinct
# reasoning rungs, EXCEPT the operator explicitly waived low==mid. Coding is
# a capability band that MAY share the high band's model (both serve
# deep-work calls; the sweep may still pick them differently) but must NEVER
# equal sublow/low/mid -- mid peer-reviews the coding band's output, and one
# model grading its own work is the failure mode. Bounty and vision sit
# outside the ladder. Keys list the bands a band must differ from; a band
# only checks bands already picked, so the coding-first order below relies
# on sublow/low/mid listing coding to enforce their half of each pair.
BAND_MUST_DIFFER = {
    'sublow': ('low', 'mid', 'coding', 'high'),
    'low': ('sublow', 'coding', 'high'),
    'mid': ('sublow', 'coding', 'high'),
    'coding': ('sublow', 'low', 'mid'),
    'high': ('sublow', 'low', 'mid'),
}


# Pick order (operator, 2026-11-28): coding resolves FIRST so its score
# floor is set by the whole catalog before a cheaper rung claims a model.
# Other bands keep their configured order. Computed per refresh so a live
# config reload that adds or drops a band is honored.
TIER_PICK_FIRST_BAND = 'coding'


def _tier_pick_order():
    if TIER_PICK_FIRST_BAND not in MODEL_BAND_PURPOSE:
        return list(MODEL_BAND_PURPOSE)
    return [TIER_PICK_FIRST_BAND] + [
        band for band in MODEL_BAND_PURPOSE if band != TIER_PICK_FIRST_BAND]


def _band_pick_conflict(band, slug, chosen):
    """The already-picked band this band's candidate collides with under the
    tier-distinct rule, or None when the pick is allowed. Identity is the
    normalized model FAMILY (`_freepool_model_family`), not the raw slug:
    one model sold under two ids (cheaperinference 'hy4-flash' vs
    OpenRouter's vendor-prefixed 'tencent/hy4-flash') is the same weights,
    and a band must not dodge the rule by hopping provider under a second
    id (operator, 2026-11-28: coding paid 2.2x doing exactly that).
    Unnormalizable slugs (family '') compare by exact id as before."""
    family = _freepool_model_family(slug)
    for other in BAND_MUST_DIFFER.get(band, ()):
        other_id = (chosen.get(other) or {}).get('id')
        if not other_id:
            continue
        if other_id == slug:
            return other
        if family and _freepool_model_family(other_id) == family:
            return other
    return None


def _sync_provider_catalog_rows(provider, models):
    """Persist one provider's raw catalog slice into model_provider_catalog
    (its own table, its own rows -- a provider-wide outage or price change
    never corrupts another provider's record). Returns the count of rows
    dropped by this provider's own one-cycle grace, mirroring the canonical
    purge policy below."""
    keep = set()
    now = time.time()
    grace = now - MODEL_TIER_REFRESH_INTERVAL_S
    with _db() as conn:
        for m in models:
            mid = m.get('id')
            if not mid or mid in _PROVIDER_ROUTER_MODELS:
                continue
            try:
                prompt_price = float(m['pricing']['prompt'])
                completion_price = float(m['pricing']['completion'])
            except (KeyError, TypeError, ValueError):
                continue
            if prompt_price < 0 or completion_price < 0:
                # ELI-41: vendor router/meta products (openrouter/auto,
                # typesafe/jev-router at -$2,000,000/M) carry negative list
                # prices. Never persist them -- a negative row cannot be
                # servable, and the raw slice was landing in
                # model_provider_catalog anyway. Not added to `keep`, so a
                # previously stored negative row is purged by this
                # provider's grace sweep on the next cycle.
                continue
            keep.add(mid)
            arch = m.get('architecture') or {}
            # Content-conditional upsert (2026-12-26): every sweep used to
            # rewrite every keep row's content columns + last_seen -- 2.27M
            # row updates for 2171 rows in 3 days (one sweep every ~4 min)
            # and an autovacuum pass every ~3.5 min on the live store. The
            # WHERE skips rows whose content is byte-identical UNLESS their
            # last_seen has aged past half the grace window: last_seen stays
            # fresh enough that the one-cycle grace purge below keeps its
            # full "absent for a whole refresh interval" semantics even for
            # a model whose prices never move (a vendor whose /models blips
            # empties its slice must still get the grace, not an instant
            # purge of stale-but-kept rows).
            conn.execute(
                'INSERT INTO model_provider_catalog (provider, model_id, name, context_length, prompt_price, completion_price, price_per_m, image_capable, last_seen) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) '
                'ON CONFLICT(provider, model_id) DO UPDATE SET name=excluded.name, '
                'context_length=excluded.context_length, prompt_price=excluded.prompt_price, '
                'completion_price=excluded.completion_price, price_per_m=excluded.price_per_m, '
                'image_capable=excluded.image_capable, last_seen=excluded.last_seen '
                'WHERE model_provider_catalog.name IS DISTINCT FROM excluded.name '
                'OR model_provider_catalog.context_length IS DISTINCT FROM excluded.context_length '
                'OR model_provider_catalog.prompt_price IS DISTINCT FROM excluded.prompt_price '
                'OR model_provider_catalog.completion_price IS DISTINCT FROM excluded.completion_price '
                'OR model_provider_catalog.price_per_m IS DISTINCT FROM excluded.price_per_m '
                'OR model_provider_catalog.image_capable IS DISTINCT FROM excluded.image_capable '
                'OR model_provider_catalog.last_seen < ?',
                (provider, mid, m.get('name', mid), m.get('context_length'),
                 prompt_price, completion_price,
                 (prompt_price + completion_price) * 1_000_000,
                 1 if 'image' in (arch.get('input_modalities') or []) else 0,
                 now, now - MODEL_TIER_REFRESH_INTERVAL_S / 2),
            )
        if keep:
            placeholders = ','.join('?' * len(keep))
            gone = [r[0] for r in conn.execute(
                f'SELECT model_id FROM model_provider_catalog WHERE provider = ? '
                f'AND model_id NOT IN ({placeholders}) AND last_seen < ?',  # nosec B608 -- placeholders are parameterized '?'
                tuple([provider] + sorted(keep) + [grace])).fetchall()]
        else:
            gone = [r[0] for r in conn.execute(
                'SELECT model_id FROM model_provider_catalog WHERE provider = ? AND last_seen < ?',
                (provider, grace)).fetchall()]
        for mid in gone:
            conn.execute('DELETE FROM model_provider_catalog WHERE provider = ? AND model_id = ?',
                         (provider, mid))
    return len(gone)


def _merge_provider_catalogs(per_provider):
    """Union every provider's catalog into one canonical model list, deduped
    by id. A model listed by several providers keeps its first-listed entry's
    metadata but carries the CHEAPEST listing's prices -- the market price a
    value pick actually pays -- plus a `providers` key naming every catalog
    that lists it. Returns (union_models, keep_ids): keep_ids is every id at
    least one provider still lists, i.e. the purge scope for the canonical
    table (a row survives as long as ANY provider still sells the model)."""
    merged = {}
    keep_ids = set()
    # Providers whose only listing of an id is negative-priced still owe
    # the union entry their provenance once a sane listing creates it.
    neg_only = {}
    # Registry order first (deterministic), then any provider a caller saw
    # fit to pass that the registry doesn't know yet -- a registry trim (or
    # a provider added before its fetcher is registered) must not silently
    # drop that provider's slice.
    for provider in list(PROVIDER_CATALOGS) + \
            [p for p in per_provider if p not in PROVIDER_CATALOGS]:
        for m in per_provider.get(provider) or []:
            mid = m.get('id')
            if not mid or mid in _PROVIDER_ROUTER_MODELS:
                continue
            try:
                prompt_price = float(m['pricing']['prompt'])
                completion_price = float(m['pricing']['completion'])
            except (KeyError, TypeError, ValueError):
                continue
            # Vendor router/meta products carry NEGATIVE list prices
            # (openrouter/auto, nvidia/switchyard at -$2,000,000/M). Such a
            # listing never prices the union: it cannot win the
            # cheapest-wins comparison, poison the canonical row, or -- the
            # real trap -- shadow a sane listing of the same id from another
            # provider (the union would carry the negative price, the bucket
            # filter's <= 0 check would then hide the model entirely, and a
            # scored model would vanish from every band). Provenance is
            # still owed when a sane listing exists.
            if prompt_price < 0 or completion_price < 0:
                entry = merged.get(mid)
                if entry is not None:
                    if provider not in entry['providers']:
                        entry['providers'].append(provider)
                else:
                    neg_only.setdefault(mid, []).append(provider)
                continue
            keep_ids.add(mid)
            entry = merged.get(mid)
            if entry is None:
                entry = dict(m)
                entry['providers'] = [provider]
                for p in neg_only.pop(mid, []):
                    entry['providers'].append(p)
                merged[mid] = entry
                continue
            if provider not in entry['providers']:
                entry['providers'].append(provider)
            if prompt_price + completion_price < float(entry['pricing']['prompt']) + float(entry['pricing']['completion']):
                entry['pricing'] = m['pricing']
    return list(merged.values()), keep_ids


def _ingest_benchmark_scores(models):
    """Pull evaluation scores for the current catalog union from the
    operator-registered sources (AA/HF fallback/MMMU) and carry every known
    score into the catalog rows' `scores` column.

    Runs on its OWN midnight cadence (_score_ingest_loop), NOT inside
    _sync_model_catalog: AA updates at most daily, so the 6h sweep spent
    three no-op HTTP GETs per cycle on a source that had not changed (the
    2026-11-25 morning state). Catalog prices, delistings and the purge
    stay with the price cycles.  Returns the number of rows the backfills
    actually added -- informational; a source failing contributes an empty
    slice (fail-open, same shape as the sync-time ingests)."""
    before = _count_benchmark_rows()
    _ingest_catalog_benchmarks(models)
    _ingest_aa_leaderboard(models)
    _ingest_mmmu_leaderboard(models)
    _ingest_frontiercode2_leaderboard(models)
    _ingest_terminalbench41_leaderboard(models)
    _ingest_livecodebench_leaderboard(models)
    _ingest_kingbench4_leaderboard(models)
    _ingest_hf_open_llm_fallback(models)
    with _db() as conn:
        # Carry over each model's known benchmark scores into the catalog row
        # (batched -- same round-trip economics as the catalog sync above).
        known = {}
        for r in conn.execute('SELECT model_id, benchmark, score, evaluator FROM model_benchmark_scores').fetchall():
            known.setdefault(r[0], {})[r[1]] = {'score': r[2], 'evaluator': r[3]}
        _batched_execute(
            conn,
            'UPDATE model_catalog SET scores = ? WHERE model_id = ?',
            [(json.dumps(bench_scores), mid) for mid, bench_scores in known.items()],
        )
    return _count_benchmark_rows() - before


def _count_benchmark_rows():
    with _db() as conn:
        return conn.execute('SELECT COUNT(*) FROM model_benchmark_scores').fetchone()[0]


def _batched_execute(conn, sql, rows):
    """Page-wise batched writes on the live Postgres backend (one round trip
    per page instead of three per row). Raw sqlite3 connections -- used by the
    isolated unit tests and local dev -- have no psycopg2 execute_batch, so
    they take the equivalent executemany path."""
    batch = getattr(conn, 'execute_batch', None)
    if batch is not None:
        batch(sql, rows, page_size=1000)
    elif rows:
        conn.executemany(sql, rows)


def _sync_model_catalog(models, keep_ids=None):
    """Persist the current multi-provider catalog UNION into model_catalog
    and reconcile it against what the DB already knows:
      * new models are inserted (first_seen = now); `providers` records the
        comma list of catalogs listing the model (absent on legacy callers
        keeps whatever the row already says)
      * known models get refreshed prices -- the merge already selected the
        CHEAPEST provider's listing
      * score ingestion does NOT run here: benchmark sources update at most
        daily, so _score_ingest_loop (midnight) owns the backfills and the
        scores column carry-over (_ingest_benchmark_scores)
    Returns the number of models purged (0 normally), so callers can surface
    catalog churn. Score ingestion is NOT part of this: it runs on its own
    midnight cadence (_ingest_benchmark_scores / _score_ingest_loop).

    * models gone from EVERY provider are removed from the catalog -- the
      every-provider scope (from _merge_provider_catalogs) is also the purge
      scope; None (legacy single-catalog callers/tests) scopes it to `models`
      alone. A score record for a model nobody sells anymore rides the same
      purge -- a benchmark row for a delisted model is dead weight the value
      pick can never use."""
    now = time.time()
    seen_ids = set()
    _log_date = time.strftime('%Y-%m-%d', time.gmtime())
    with _db() as conn:
        # Batch the per-model upserts (2026-11-25): the per-row .execute loop
        # paid 3 network round trips per model per statement through the
        # savepoint wrapper -- 911 models x 2 statements x 60ms RTT pushed a
        # full sync past 6 minutes inside one transaction, past the 60s
        # statement_timeout whenever any second writer was touching
        # model_catalog (every full re-pick failed at 19:39 / 22:35 UTC).
        # execute_batch pipelines the same statements page-wise: one round
        # trip per page, identical semantics, 0.4s measured for the full
        # table. Rows with unparsable prices are skipped exactly as before.
        catalog_rows = []
        price_rows = []
        for m in models:
            mid = m['id']
            seen_ids.add(mid)
            try:
                prompt_price = float(m['pricing']['prompt'])
                completion_price = float(m['pricing']['completion'])
            except (KeyError, TypeError, ValueError):
                continue
            arch = m.get('architecture') or {}
            image_capable = 1 if 'image' in (arch.get('input_modalities') or []) else 0
            _blended = (prompt_price + completion_price) * 1_000_000
            _providers = ','.join(m['providers']) if m.get('providers') else None
            catalog_rows.append(
                (mid, m.get('name', mid), prompt_price, completion_price,
                 _blended, image_capable, _providers, now, now,
                 # Presence floor: skip rewriting identical rows until the
                 # one-cycle purge grace could go stale (see the
                 # model_provider_catalog upsert above -- same rationale).
                 now - MODEL_TIER_REFRESH_INTERVAL_S / 2),
            )
            # Daily price snapshot: append today's price for every model so
            # the market-wide history survives model_catalog's in-place
            # overwrite. Same-day re-runs overwrite (PK log_date+model_id).
            price_rows.append((_log_date, mid, _blended, now))
        _batched_execute(
            conn,
            'INSERT INTO model_catalog (model_id, name, prompt_price, completion_price, price_per_m, image_capable, providers, first_seen, last_seen) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) '
            'ON CONFLICT(model_id) DO UPDATE SET name=excluded.name, prompt_price=excluded.prompt_price, '
            'completion_price=excluded.completion_price, price_per_m=excluded.price_per_m, '
            'image_capable=excluded.image_capable, '
            'providers=COALESCE(excluded.providers, model_catalog.providers), last_seen=excluded.last_seen '
            'WHERE model_catalog.name IS DISTINCT FROM excluded.name '
            'OR model_catalog.prompt_price IS DISTINCT FROM excluded.prompt_price '
            'OR model_catalog.completion_price IS DISTINCT FROM excluded.completion_price '
            'OR model_catalog.price_per_m IS DISTINCT FROM excluded.price_per_m '
            'OR model_catalog.image_capable IS DISTINCT FROM excluded.image_capable '
            'OR model_catalog.providers IS DISTINCT FROM '
            'COALESCE(excluded.providers, model_catalog.providers) '
            'OR model_catalog.last_seen < ?',
            catalog_rows,
        )
        _batched_execute(
            conn,
            'INSERT INTO catalog_price_daily (log_date, model_id, price_per_m, logged_at) VALUES (?, ?, ?, ?) '
            'ON CONFLICT(log_date, model_id) DO UPDATE SET price_per_m=excluded.price_per_m, logged_at=excluded.logged_at',
            price_rows,
        )
        # Carry over each model's known benchmark scores into the catalog row
        # (batched -- same round-trip economics as the catalog sync above).
        # Scores re-serialize identically every sweep, so skip the row when
        # the stored JSON already matches (another 600+ no-op rewrites per
        # sweep on the live store otherwise).
        known = {}
        for r in conn.execute('SELECT model_id, benchmark, score, evaluator FROM model_benchmark_scores').fetchall():
            known.setdefault(r[0], {})[r[1]] = {'score': r[2], 'evaluator': r[3]}
        _batched_execute(
            conn,
            'UPDATE model_catalog SET scores = ? WHERE model_id = ? '
            'AND scores IS DISTINCT FROM ?',
            [(json.dumps(bench_scores), mid, json.dumps(bench_scores))
             for mid, bench_scores in known.items()],
        )
        # Purge models that are gone from EVERY provider -- both the catalog
        # row and any player-entered benchmark scores for that model.
        # Scanned from BOTH tables: a score row can exist for a model that
        # was never inserted into model_catalog (e.g. pre-catalog research),
        # so a purge keyed only on catalog rows would orphan it forever.
        #
        # One-cycle GRACE period before purging: a model absent for a single
        # refresh is presumed a transient fetch gap (partial provider
        # response, one vendor's outage while another still lists it), and
        # its player-entered scores are research that cannot be re-created
        # from a retry -- same "never cache a blip as permanent" rule as
        # MODEL_VERIFY_ATTEMPTS. Only a model missing from TWO consecutive
        # daily syncs (last_seen older than one refresh interval) is treated
        # as genuinely removed. keep_ids is the every-provider scope from
        # _merge_provider_catalogs; None scopes the purge to `models` alone
        # (legacy single-catalog callers).
        scope_ids = set(keep_ids) if keep_ids is not None else seen_ids
        grace_floor = now - MODEL_TIER_REFRESH_INTERVAL_S
        placeholders = ','.join('?' * len(scope_ids)) if scope_ids else ''
        if placeholders:
            gone = {r[0] for r in conn.execute(
                f'SELECT model_id FROM model_catalog WHERE model_id NOT IN ({placeholders}) AND last_seen < ?',  # nosec B608 -- placeholders are parameterized '?'
                tuple(scope_ids) + (grace_floor,)).fetchall()}
            gone |= {r[0] for r in conn.execute(
                f'SELECT model_id FROM model_benchmark_scores WHERE model_id NOT IN ({placeholders}) AND checked_at < ?',  # nosec B608 -- placeholders are parameterized '?'
                tuple(scope_ids) + (grace_floor,)).fetchall()}
        else:
            gone = {r[0] for r in conn.execute(
                'SELECT model_id FROM model_catalog WHERE last_seen < ?', (grace_floor,)).fetchall()}
            gone |= {r[0] for r in conn.execute(
                'SELECT model_id FROM model_benchmark_scores WHERE checked_at < ?', (grace_floor,)).fetchall()}
        for mid in gone:
            conn.execute('DELETE FROM model_benchmark_scores WHERE model_id = ?', (mid,))
            conn.execute('DELETE FROM model_catalog WHERE model_id = ?', (mid,))
    return len(gone)


def _ensure_tier_fallbacks_table(conn):
    """init_db() only runs in the __main__ path, not under uvicorn, so a
    table added after the DB was first created must be ensured where it is
    used."""
    conn.execute('''CREATE TABLE IF NOT EXISTS model_tier_fallbacks (
        band TEXT NOT NULL,
        rank INTEGER NOT NULL,
        slug TEXT NOT NULL,
        name TEXT NOT NULL,
        price_per_m REAL NOT NULL,
        chosen_at REAL NOT NULL,
        PRIMARY KEY (band, rank)
    )''')


def _tier_fallback_candidates(band, pool, scores, picked, limit=3):
    """The next-best alternates for a band after `picked`: in-floor
    qualifiers under the winning benchmark first (cheapest first). A
    capability band's chain is never filled with unscored pool members --
    an unscored fallback last ran real work to a 1.7B toy model once a
    corrupt score row emptied the qualifier list (2026-11-24). Fewer than
    `limit` qualifiers means a shorter chain; that is what live-call
    failures falling through to the Jev default model are for. Excludes the
    pick; not live-verified."""
    if not picked:
        return []
    seen = {picked['id']}
    out = []
    # ELI-42: the chain uses the SAME walk order as the pick (speed tie-break
    # plus host preference), so the first alternate is what the pick would
    # try next -- a multi-host leg within the premium beats a cheaper
    # single-host one when the pick itself rests on one vendor.
    for m in _tier_walk_order(_best_value_qualifiers_sync(pool, scores or {},
                                                         BAND_QUALITY_FLOOR_GAP.get(band),
                                                         min_score=BAND_MIN_SCORE.get(band)),
                              band):
        if m['id'] not in seen:
            out.append(m)
            seen.add(m['id'])
        if len(out) >= limit:
            break
    if not out and scores and BAND_MIN_SCORE.get(band) is not None:
        # The relative window can come up empty on a band whose pool has a
        # steep score spread: no candidate lands within the gap of the
        # pick, the chain writes zero rows, and every live transport
        # failure then drops straight into the free pool. For a floored
        # band that is the churn the paid-first directive forbids (live
        # 2026-12-12/13: 34 coding calls fell through to pool junk in one
        # night and fed the JUNE-149 family's failure loops; manual
        # fallback rows were wiped twice by refreshes). Widen to the
        # cheapest scored candidates that still hold the band's ABSOLUTE
        # floor -- the same bar the pick itself passed -- instead of the
        # pick-relative window. The floor stays; only relative closeness
        # relaxes, and only when the strict window is empty.
        floor = BAND_MIN_SCORE[band]
        for m in sorted(pool, key=lambda x: x.get('price', 0)):
            mid = m.get('id')
            if not mid or mid in seen or (scores.get(mid) or 0) < floor:
                continue
            out.append(m)
            seen.add(mid)
            if len(out) >= 2:
                break
    return out


def _pick_provider(per_provider):
    """The provider tier picks are selected from: the first DIALING provider
    (registry order) that lists models and has spend left under its own
    monthly cap AND whose live prepaid balance is above the pivot floor
    (balance-aware pick, operator 2026-11-28: tiers kept naming openrouter
    all day while the account sat at $0 and every band call remapped at
    dial time). A capped or balance-drained provider is skipped, so the
    picks -- and every call the bands then dial -- move to a provider with
    budget, under the SAME evaluation-score and cost policy per band
    (operator, 2026-11-13). When every provider is capped, drained or
    empty, the first listing provider still wins: the transports gate per
    call, and the bands keep their previous picks rather than going
    blank."""
    fallback = None
    for provider in PROVIDER_CATALOGS:
        models = per_provider.get(provider) or []
        if not models:
            continue
        if fallback is None:
            fallback = provider
        try:
            capped = _provider_cap_exceeded(provider)
        except Exception:
            capped = False
        if capped:
            continue
        if _provider_credits_banned(provider):
            continue  # confirmed 402s: the pick waits out the soft-ban window
        try:
            broke = _provider_balance_exhausted(provider)
        except Exception:
            broke = False
        if broke:
            continue
        return provider
    return fallback


def _annotate_cheapest_dialers(pick_models, per_provider, pick_provider):
    """Cross-provider price scan (operator, 2026-11-20): the band picks must
    consider every DIALING provider's listing, not just the pick provider's
    slice. For each candidate in the pick slice, look the SAME model id up in
    the other providers' listings and rewrite the candidate's pricing and
    `_dial_provider` to the cheapest listing the transports can serve --
    a capped provider's cheaper listing is skipped (its gate refuses the
    call), registry order breaks exact ties, and a model only the pick
    provider sells comes back untouched. Returns fresh dicts; the fetched
    slices are never mutated."""
    listings = {}
    for provider in per_provider:
        if provider == pick_provider:
            continue
        for m in per_provider.get(provider) or []:
            mid = m.get('id')
            if not mid or mid in _PROVIDER_ROUTER_MODELS:
                continue
            try:
                price = float(m['pricing']['prompt']) + float(m['pricing']['completion'])
            except (KeyError, TypeError, ValueError):
                continue
            listings.setdefault(mid, []).append((price, provider, m))
    capped = {}

    def _capped(provider):
        if provider not in capped:
            try:
                capped[provider] = bool(_provider_cap_exceeded(provider)) \
                    or bool(_provider_credits_banned(provider))
            except Exception:
                capped[provider] = False
        return capped[provider]

    out = []
    for m in pick_models:
        mid = m.get('id')
        if not mid or mid in _PROVIDER_ROUTER_MODELS:
            continue
        try:
            own = float(m['pricing']['prompt']) + float(m['pricing']['completion'])
        except (KeyError, TypeError, ValueError):
            continue
        best = (own, None, None)
        for price, provider, raw in listings.get(mid, []):
            if _capped(provider):
                continue
            if price < best[0] - 1e-15:
                best = (price, provider, raw)
        if best[1] is None:
            out.append(m)
            continue
        fresh = dict(m)
        fresh['pricing'] = best[2]['pricing']
        fresh['_dial_provider'] = best[1]
        out.append(fresh)
    return out


def _union_dialing_catalog(per_provider, only_provider=None):
    """One candidate list across every dialing provider, deduped by model id
    at the cheapest listing a transport can actually serve. Registry order
    breaks exact price ties. A capped or balance-drained provider's listing
    is skipped (operator, 2026-11-28: an openrouter account at $0 cannot
    pay for its cheaper listing, so the pick must not ride it); if every
    provider is capped or drained the registry-first slice still wins so
    bands keep picks (the transports gate each call). Each returned
    candidate is stamped with `provider`/`_dial_provider` so live
    verification and the tier row use the listing the price came from, not
    the default provider."""
    order = [only_provider] if only_provider else list(PROVIDER_CATALOGS)
    providers = [p for p in order if per_provider.get(p)]
    if not providers:
        return []
    cap_state = {}

    def _capped(provider):
        if provider not in cap_state:
            try:
                cap_state[provider] = bool(_provider_cap_exceeded(provider)) \
                    or bool(_provider_balance_exhausted(provider)) \
                    or bool(_provider_credits_banned(provider))
            except Exception:
                cap_state[provider] = False
        return cap_state[provider]

    source = [p for p in providers if not _capped(p)] or providers
    best = {}
    listing = {}
    for provider in source:
        for model in per_provider.get(provider) or []:
            mid = model.get('id')
            if not mid:
                continue
            listing.setdefault(mid, set()).add(provider)
            try:
                price = float(model['pricing']['prompt']) + float(model['pricing']['completion'])
            except (KeyError, TypeError, ValueError):
                continue
            if mid in best and price >= best[mid][0] - 1e-15:
                continue
            fresh = dict(model)
            fresh['provider'] = provider
            fresh['_dial_provider'] = provider
            best[mid] = (price, fresh)
    out = []
    for _price, model in best.values():
        # ELI-42 host-count tiebreak: how many servable providers list this
        # model at all (the cheapest listing's provider may differ). A
        # single-host cheapest qualifier is one vendor outage away from
        # taking the whole band down; the walk prefers multi-host models.
        model['hosts'] = sorted(listing.get(model['id'], set()))
        out.append(model)
    return out


# --- Cap-crossing watch -----------------------------------------------------
# A provider's spend crossing its monthly cap is a re-pick EVENT, not
# something the 30-min price watch or the 2h sweep should be first to notice
# (operator, 2026-11-13): every band still dialing a capped provider would
# keep burning against a gate that refuses the calls until the next scheduled
# sweep. The watch polls the cap state directly and runs one full re-pick the
# minute a provider crosses its threshold IN EITHER DIRECTION (month reset
# migrates the picks back to the cheaper registry-first provider the same
# way). The JEV decisions lane is NOT part of this: it is its own spend lane
# (`__jev__`) with its own cap and its own failover chain -- crossing it
# reroutes decisions, never the band picks.
_PROVIDER_CAP_STATE: dict = {}    # provider -> last observed cap-exceeded bool
PROVIDER_CAP_WATCH_INTERVAL_S = 60

# Credits-exhaustion soft ban (live 2026-12-08): a dialing provider whose
# 402s were confirmed by real calls but that exposes no balance endpoint
# (nous -- `_provider_balance_exhausted` fail-opens) stayed eligible at the
# pick layer forever; every re-pick re-chose the same dead dial and the
# bands burned task after task on it. A confirmed 402 bans the provider
# from PICKS for a window; the in-call fallbacks still serve from the free
# pool, and the ban expires so a topped-up provider returns on its own.
_PROVIDER_DIAL_BAN: dict = {}     # provider -> ban-until epoch
PROVIDER_DIAL_BAN_TTL_S = 15 * 60


def _note_provider_credits_banned(provider, now=None):
    """Record a provider as credits-exhausted for the pick layer's soft-ban
    window. Fail-open: queueing or state errors never break the call path."""
    if not provider:
        return
    try:
        _PROVIDER_DIAL_BAN[str(provider)] = (
            (now if now is not None else time.time()) + PROVIDER_DIAL_BAN_TTL_S)
    except Exception:
        pass


def _provider_credits_banned(provider, now=None):
    """True while a provider's credits-exhaustion soft ban is live."""
    if not provider:
        return False
    until = _PROVIDER_DIAL_BAN.get(str(provider))
    if until is None:
        return False
    now = time.time() if now is None else now
    if now >= until:
        _PROVIDER_DIAL_BAN.pop(str(provider), None)
        return False
    return True


def _provider_cap_transitions_sync():
    """(provider, now_capped) pairs whose cap state FLIPPED since the last
    poll, either direction. The first poll only seeds the cache -- a process
    boot into an already-capped world must not fire a spurious re-pick (the
    picks were migrated before the restart, or _pick_provider handles it on
    the next sweep). A provider whose cap read FAILS contributes nothing:
    an unreadable cap never fabricates a crossing."""
    current = {}
    for provider in PROVIDER_CATALOGS:
        try:
            current[provider] = bool(_provider_cap_exceeded(provider))
        except Exception:
            continue
    flipped = []
    if _PROVIDER_CAP_STATE:
        for provider, now_capped in current.items():
            was = _PROVIDER_CAP_STATE.get(provider)
            if was is not None and was != now_capped:
                flipped.append((provider, now_capped))
    for provider, now_capped in current.items():
        _PROVIDER_CAP_STATE[provider] = now_capped
    return flipped


_PROVIDER_BALANCE_STATE: dict = {}    # provider -> last observed balance-exhausted bool


def _provider_balance_transitions_sync():
    """(provider, now_exhausted) pairs whose prepaid-balance state FLIPPED
    across the pivot floor since the last poll, either direction. Same shape
    and seeding rule as _provider_cap_transitions_sync: the first poll only
    seeds the cache -- a process boot into an already-drained account must
    not fire a spurious re-pick (the dial-time pivot already guards every
    call in the meantime). A provider whose balance read FAILS contributes
    nothing: an unreadable balance never fabricates a crossing, and only
    providers with a readable prepaid balance (openrouter, straitly) are
    polled at all."""
    current = {}
    for provider in PROVIDER_CATALOGS:
        try:
            if _provider_remaining_usd(provider) is None:
                continue
            current[provider] = _provider_balance_exhausted(provider)
        except Exception:
            continue
    flipped = []
    if _PROVIDER_BALANCE_STATE:
        for provider, now_exhausted in current.items():
            was = _PROVIDER_BALANCE_STATE.get(provider)
            if was is not None and was != now_exhausted:
                flipped.append((provider, now_exhausted))
    for provider, now_exhausted in current.items():
        _PROVIDER_BALANCE_STATE[provider] = now_exhausted
    return flipped


async def _provider_cap_watch_loop():
    """The 60s watch owns BOTH provider re-pick events: a monthly spend cap
    crossing, and a prepaid-balance crossing of the pivot floor (operator,
    2026-11-28: the pick layer is balance-aware, so a drained OpenRouter
    account must re-pick the tiers onto a provider that can actually pay
    instead of waiting for the next scheduled sweep; crossing back up
    migrates the picks home the same way). One source failing never blocks
    the other: each poll contributes what it read, and a poll with no
    events refreshes nothing."""
    while True:
        await asyncio.sleep(PROVIDER_CAP_WATCH_INTERVAL_S)
        cap_events = []
        balance_events = []
        try:
            cap_events = await asyncio.to_thread(_provider_cap_transitions_sync)
        except Exception as e:
            print(f'[model-tiers] provider cap watch failed: {e}', flush=True)
            import traceback
            print(traceback.format_exc(), flush=True)
        try:
            balance_events = await asyncio.to_thread(
                _provider_balance_transitions_sync)
        except Exception as e:
            print(f'[model-tiers] provider balance watch failed: {e}', flush=True)
            import traceback
            print(traceback.format_exc(), flush=True)
        if not cap_events and not balance_events:
            continue
        parts = []
        if cap_events:
            parts.append('cap watch: ' + ', '.join(
                f'{p} {"hit" if capped else "fell under"} its cap'
                for p, capped in cap_events))
        if balance_events:
            parts.append('balance watch: ' + ', '.join(
                f'{p} fell to the pivot floor' if broke
                else f'{p} is above the pivot floor again'
                for p, broke in balance_events))
        try:
            await _tier_refresh_logged('; '.join(parts))
        except Exception as e:
            # Same fail-open rule as every other tier loop: keep current
            # tiers and let the next crossing poll or sweep retry.
            import traceback
            print(f'[model-tiers] cap-crossing re-pick failed: {e}\n{traceback.format_exc()}', flush=True)


async def refresh_model_tiers():
    # Multi-provider catalog sync: every provider in PROVIDER_CATALOGS is
    # fetched independently -- one vendor failing logs and contributes an
    # empty slice instead of blanking the catalog -- its raw slice is
    # persisted to model_provider_catalog, and the UNION drives the
    # canonical rows, the benchmark backfills (so a model only one provider
    # sells still gets scored), and the purge scope. The call-ability pools
    # (price buckets, band pools, live-verify probes) draw from ONE union
    # catalog across every dialing provider, deduped by model id at the
    # cheapest servable listing and stamped with that provider -- the tier
    # row prices and dials the cheapest vendor (operator, 2026-11-26,
    # replacing the 2026-11-20 pick-slice-only scan). A `tier_provider` pin
    # keeps the pinned provider's own listings only.
    per_provider = {}
    for provider, fetch_name in PROVIDER_CATALOGS.items():
        try:
            per_provider[provider] = await asyncio.to_thread(globals()[fetch_name]) or []
        except Exception as exc:
            print(f'[model-tiers] {provider} catalog fetch failed: {exc}', flush=True)
            per_provider[provider] = []
        try:
            # Catalog row upserts are bulk DB writes; on the Aiven backend each
            # row is a network round trip, so keep them off the event loop.
            await asyncio.to_thread(_sync_provider_catalog_rows,
                                    provider, per_provider[provider])
        except Exception as exc:
            print(f'[model-tiers] {provider} catalog rows sync failed: {exc}', flush=True)
    union_models, keep_ids = _merge_provider_catalogs(per_provider)
    await asyncio.to_thread(_sync_model_catalog, union_models, keep_ids=keep_ids)
    # Provider selection: the default transport's provider while its cap has
    # spend left, else the next DIALING provider with budget -- the same
    # score/price policy per band, whoever sells the model. The pick's
    # provider rides the tier rows, and the transport resolves base_url and
    # key from the dialing registry at call time.
    pick_provider = _pick_provider(per_provider)
    # Operator pin (2026-11-17, item E): a `tier_provider` settings row forces
    # the band picks onto that provider's listing -- the documented "other
    # providers join the dialing layer through pins" mechanism. Without it the
    # pick only knows monthly spend CAPS, not balance floors, so the default
    # provider keeps winning while its balance sits under the pivot floor and
    # every band call remaps at dial time (the 2026-11-17 morning state: tiers
    # said openrouter, calls pivoted to straitly all day). An empty or
    # unknown pin is ignored; the registry-order pick resumes. Delete the
    # settings row (or set it to '') to release the pin.
    try:
        pin = (_get_setting('tier_provider') or '').strip()
    except Exception:
        pin = ''
    pin_applied = False
    if pin:
        if per_provider.get(pin):
            if pin != pick_provider:
                print(f'[model-tiers] tier_provider pin active: picking from {pin}', flush=True)
            pick_provider = pin
            pin_applied = True
        else:
            print(f'[model-tiers] tier_provider pin {pin!r} has no listing this sweep; ignored', flush=True)
    else:
        pin_applied = False
    # One union catalog across every dialing provider (operator, 2026-11-26):
    # a model is judged at its cheapest servable listing, even when the pick
    # provider lists it higher or does not list it at all. An applied
    # `tier_provider` pin keeps the pinned provider's own listings only.
    pick_models = _union_dialing_catalog(
        per_provider, only_provider=pick_provider if pin_applied else None)
    buckets = _bucket_models_by_price(pick_models)
    # Operator funding directive (2026-12-24, refined): sublow dials
    # openrouter (plus the JEV lane when funds run out) and free models
    # below the low band's threshold -- never an unfunded provider. The
    # tier_provider pin does not bind sublow; its candidate universe is
    # the funded set regardless of the pin.
    _SUBLOW_PROVIDERS = ('openrouter', 'straitly')
    # jev-router (the router lane) is excluded: its provider field is a
    # dialing provider, so a plain provider filter would admit it, and the
    # JEV lane has its own failover machinery -- sublow must never eat it.
    sublow_raw = [
        m for m in _union_dialing_catalog(
            {p: per_provider.get(p) for p in _SUBLOW_PROVIDERS})
        if (m.get('provider') or '') in _SUBLOW_PROVIDERS
        and (m.get('id') or '') not in _PROVIDER_ROUTER_MODELS]
    # Normalize through the same bucketing the main pool uses: raw union
    # rows carry price_per_m and no 'price', so a funded fallback pick from
    # them crashed the write path (KeyError 'price') and their missing key
    # sorted as 0 (claude-opus-5-5 "cheapest"). Free listings are excluded
    # by the bucketing by design -- the free pool owns free models at call
    # time; the tier row wants a funded paid listing.
    sublow_buckets = _bucket_models_by_price(sublow_raw)
    sublow_models = [m for bp in sublow_buckets.values() for m in bp]
    sublow_pools = _band_candidate_pools(sublow_raw)
    all_benchmark_rows = get_model_benchmark_scores()
    pools = _band_candidate_pools(pick_models)
    chosen = {}
    fallbacks = {}
    for band in _tier_pick_order():
        # Aliased bands have no model of their own, and an operator's custom
        # endpoint is a PIN: re-picking it would overwrite the row the board
        # shows, spend a verify probe, and still never be used at call time
        # (_model_tier_slug returns @provider:<band> first).
        if MODEL_BAND_ALIASES.get(band) or _provider_spec_for_band(band):
            continue

        # 'coding', 'high' (planning) and 'sublow' all search EVERY price
        # band's candidates, not just a same-named price bucket -- for
        # coding/high because price bracket says nothing about whether a
        # model can write correct code or decompose a goal, and for sublow
        # because its $0.09 ceiling does the price scoping itself (a
        # capability-shaped band whose bound is a hard cap, not a bracket;
        # there is deliberately no 'sublow' price bucket to carve out of
        # 'low', so the low band's own pool is untouched). Several of the
        # strongest scores on file belong to models priced well under $5.
        # (There is no 'coding' price bucket at all, which is the point:
        # it's a capability band, not a cost band.) 'low' and 'mid' stay
        # scoped to their own price band instead -- their purpose text
        # ("cheap above all else" / "moderate cost is fine") is explicitly
        # cost-conscious, so widening their search would contradict the
        # very thing that makes them distinct, cheaper tiers.
        if band == 'sublow':
            buckets_b, pools_b = sublow_buckets, sublow_pools
        else:
            buckets_b, pools_b = buckets, pools
        candidate_pool = pools_b[band]
        # BAND_BENCHMARK[band] is an ordered metric CHAIN: use the first metric
        # any candidate in this pool is scored on, fall through only when
        # nothing is. Keeps each pick inside one evaluator's scale -- a
        # fallback-only model is never ranked against a primary-scored one.
        picked = None
        cheapest_qual = None
        scores = {}
        for benchmark in BAND_BENCHMARK[band]:
            scores = {r['model_id']: r['score'] for r in all_benchmark_rows if r['benchmark'] == benchmark}
            # The numeric floor applies ONLY on the band's primary benchmark
            # (BAND_BENCHMARK[band][0]): a fallback metric may use a
            # different scale, so a numeric floor there is not meaningful.
            min_score = BAND_MIN_SCORE.get(band) if benchmark == BAND_BENCHMARK[band][0] else None
            picked = await _best_value_pick(candidate_pool, scores, BAND_QUALITY_FLOOR_GAP.get(band), band=band,
                                            min_score=min_score, provider=pick_provider)
            if picked is not None:
                # Cheapest in-floor qualifier under the winning benchmark's
                # scores: the baseline the BP-63 audit compares this pick
                # against (a strictly pricier pick inside the parity band is
                # a latency-decided decision; see _attach_latency_audit).
                quals = _best_value_qualifiers_sync(candidate_pool, scores, BAND_QUALITY_FLOOR_GAP.get(band),
                                                    min_score=min_score)
                cheapest_qual = quals[0] if quals else None
                break

        # The empty check is the band's CANDIDATE pool, not its price
        # bucket: sublow has no price bucket of its own (its ceiling does
        # the scoping), so an empty bucket here silently skipped the band
        # before the wide-pool floor path could ever run (live 2026-12-24:
        # the sublow funding fix never executed and the unfunded pick
        # stayed).
        if picked is None and not candidate_pool:
            continue

        min_score = BAND_MIN_SCORE.get(band)
        if picked is None and min_score is not None:
            # The absolute floor is a hard bar: no scored candidate in this
            # band's own pool holds it (or none is scored at all -- the
            # failure mode that once landed an unscored cheapest-candidate
            # pick in the low band). Widen the search across every price
            # bucket (still under the band's price ceiling, which IS the
            # sublow band) and take the cheapest scored candidate that DOES
            # hold the floor: the tier keeps its evaluation-score threshold
            # and pays the minimum price that satisfies it. The Jev
            # classifier fallback below is deliberately NOT run for a
            # floored band -- a classifier pick has no evaluation score, so
            # by construction it cannot hold the threshold; leaving the
            # previous pick in place and logging the gap is the fail-closed
            # shape.
            wide_pool = _apply_band_price_ceiling(
                band, [m for bp in buckets_b.values() for m in bp])
            # Prefer the primary benchmark's scores so the floor applies on
            # its own scale; fall back to another benchmark only when the
            # primary has no rows, and drop the floor then (different scale).
            wide_scores = {r['model_id']: r['score']
                           for r in all_benchmark_rows if r['benchmark'] == BAND_BENCHMARK[band][0]}
            wide_min_score = BAND_MIN_SCORE.get(band) if wide_scores else None
            if not wide_scores:
                for benchmark in BAND_BENCHMARK[band]:
                    wide_scores = {r['model_id']: r['score']
                                   for r in all_benchmark_rows if r['benchmark'] == benchmark}
                    if wide_scores:
                        break
            if not wide_scores:
                # No evaluation score on file for ANY metric in the band's
                # chain: a floored band cannot claim to hold the threshold,
                # so keep the previous pick rather than handing the tier to
                # the unscored classifier fallback.
                print(f'[model-tiers] {band}: no evaluation score on file for '
                      'the band benchmark chain; keeping the previous pick', flush=True)
                continue
            for candidate in _tier_walk_order(
                    _best_value_qualifiers_sync(
                        wide_pool, wide_scores, BAND_QUALITY_FLOOR_GAP.get(band),
                        min_score=wide_min_score),
                    band):
                if await asyncio.to_thread(_verify_model_works_sync,
                                           candidate['id'],
                                           candidate.get('provider') or pick_provider):
                    picked = candidate
                    break
            if picked is None:
                # Operator funding directive (2026-12-24): the pinned provider
                # is the only funded leg. A previous pick on an unfunded
                # provider dials into a funding failure every time; the
                # cheapest VERIFIED pinned listing beats a dead row even when
                # no score qualifies it -- the score floor guards against
                # corrupt scores, not against unfundable rows.
                prev = (get_cached_model_tiers() or {}).get(band) or {}
                if band == 'sublow':
                    # The band's price ceiling applies here too: a funded
                    # listing over SUBLOW_TIER_MAX_PRICE_USD is not a sublow
                    # candidate.
                    allowed, funded_pool = _SUBLOW_PROVIDERS, _apply_band_price_ceiling('sublow', sublow_models)
                elif pin_applied and pick_provider:
                    allowed = (pick_provider,)
                    funded_pool = _apply_band_price_ceiling(
                        band, list(pick_models))
                else:
                    allowed, funded_pool = None, []
                if allowed and \
                        (prev.get('provider') or '') not in allowed:
                    funded_pool = sorted(
                        funded_pool,
                        key=lambda m: float(m.get('price') or 0))
                    for candidate in funded_pool[:8]:
                        if await asyncio.to_thread(
                                _verify_model_works_sync, candidate['id'],
                                candidate.get('provider') or pick_provider):
                            picked = candidate
                            print(f'[model-tiers] {band}: funding directive -- '
                                  f'no scored {pick_provider} candidate holds '
                                  f'the bar; picked the cheapest verified '
                                  f"listing {candidate['id']}", flush=True)
                            break
            if picked is None:
                print(f'[model-tiers] {band}: no scored candidate holds the '
                      f'{wide_min_score:g} floor anywhere in the catalog; keeping the '
                      'previous pick', flush=True)
                continue
            scores = wide_scores

        if picked is None:
            # Operator funding directive (2026-12-24): the pinned provider
            # is the only funded leg. A previous pick on an unfunded
            # provider dials into a funding failure every time; the
            # cheapest VERIFIED pinned listing beats a dead row even when
            # no score qualifies it -- the score floor guards against
            # corrupt scores, not against unfundable rows.
            prev = (get_cached_model_tiers() or {}).get(band) or {}
            if band == 'sublow':
                # The band's price ceiling applies here too: a funded listing
                # over SUBLOW_TIER_MAX_PRICE_USD is not a sublow candidate.
                allowed, funded_pool = _SUBLOW_PROVIDERS, _apply_band_price_ceiling('sublow', sublow_models)
            elif pin_applied and pick_provider:
                allowed = (pick_provider,)
                funded_pool = _apply_band_price_ceiling(
                    band, list(pick_models))
            else:
                allowed, funded_pool = None, []
            if allowed and \
                    (prev.get('provider') or '') not in allowed:
                funded_pool = sorted(
                    funded_pool,
                    key=lambda m: float(m.get('price') or 0))
                for candidate in funded_pool[:8]:
                    if await asyncio.to_thread(
                            _verify_model_works_sync, candidate['id'],
                            candidate.get('provider') or pick_provider):
                        picked = candidate
                        print(f'[model-tiers] {band}: funding directive -- '
                              f'no scored {pick_provider} candidate holds '
                              f'the bar; picked the cheapest verified '
                              f"listing {candidate['id']}", flush=True)
                        break
        if picked is None:
            # Fail-closed (2026-11-25): the old path handed the band to the
            # Jev classifier here, whose pick carries NO evaluation score.
            # Ungrounded picks are how one corrupt score row (a Time-per-Task
            # 63.8 read as 638) hijacked the low/mid bands overnight: the
            # corrupt row emptied the qualifier list, the classifier picked
            # whatever looked plausible, and the tier row trusted it. A band
            # whose whole policy is score-grounded has no basis to pick when
            # no scored candidate qualifies -- keep the previous pick (its
            # row still dials) and say why, exactly like the floor path.
            print(f'[model-tiers] {band}: no qualified scored candidate '
                  '(scores may be corrupt or below the quality bar); keeping '
                  'the previous pick', flush=True)
            continue
        if picked is None:
            print(f'[model-tiers] no working candidate found for {band} band after 3 attempts')
            continue
        if picked is not None:
            _conflict = _band_pick_conflict(band, picked['id'], chosen)
            if _conflict:
                # Tier-distinct rule: this band resolved onto a model already
                # taken by a band it must differ from (cheapest-value pressure
                # collapsing two rungs onto one model). Walk the same
                # value-ranked qualifiers and take the best allowed one,
                # live-verified like every pick; none allowed -> keep the
                # previous pick (fail-closed, same as the floor path).
                _ranked = _best_value_qualifiers_sync(
                    candidate_pool, scores, BAND_QUALITY_FLOOR_GAP.get(band),
                    min_score=BAND_MIN_SCORE.get(band) if scores else None)
                _alt = None
                for _cand in _tier_walk_order(_ranked, band):
                    if _cand['id'] == picked['id']:
                        continue
                    if _band_pick_conflict(band, _cand['id'], chosen):
                        continue
                    if await asyncio.to_thread(_verify_model_works_sync,
                                               _cand['id'],
                                               _cand.get('provider') or pick_provider):
                        _alt = _cand
                        break
                if _alt is not None:
                    print(f'[model-tiers] {band}: {_conflict} already holds '
                          f'{picked["id"]}; tier-distinct rule moved the pick '
                          f'to {_alt["id"]}', flush=True)
                    picked = _alt
                    cheapest_qual = None
                else:
                    print(f'[model-tiers] {band}: no non-conflicting candidate '
                          f'available; keeping the previous pick '
                          f'(tier-distinct rule)', flush=True)
                    continue
            _attach_latency_audit(picked, cheapest_qual)
        chosen[band] = picked
        fallbacks[band] = _tier_fallback_candidates(
            band, candidate_pool, scores if picked else {}, picked)

    # Vision is a separate axis entirely, not part of the low/mid/high cost
    # ladder -- it's gated on a real, catalog-verifiable capability
    # (architecture.input_modalities includes 'image') that a coding/chat/
    # judgment benchmark says nothing about, so it needs its own candidate
    # pool. not just "cheapest that technically
    # supports images" either -- same real MMMU vision-benchmark grounding
    # and same value policy (_best_value_pick) as every other band, so a
    # vision model that's cheap but bad at actually reading a screenshot
    # doesn't win just for being cheap.
    vision_pool = pools['vision']
    vision_scores = {r['model_id']: r['score'] for r in all_benchmark_rows if r['benchmark'] == 'MMMU'}
    vision_pick = await _best_value_pick(vision_pool, vision_scores, band='vision',
                                         provider=pick_provider)
    if vision_pick is None and vision_pool:
        # Same fallback the cost bands use: MMMU is player-entered (the
        # catalog carries no image-comprehension metric), so when no MMMU
        # score is on file the score-grounded pick is empty and the band
        # must still resolve -- pick from the vision-capable shortlist with
        # the Jev classifier and live-verify (up to 3 attempts) rather than
        # leaving the tier stale. Once the player enters real MMMU scores,
        # _best_value_pick takes over and the score-grounded policy is
        # restored.
        shortlist = sorted(vision_pool, key=lambda m: m['price'])[:25]
        candidates = [{'id': m['id'], 'provider': m.get('provider'),
                       'description': f"{m['name']} -- ${m['price']:.3f}/M tokens"} for m in shortlist]
        try:
            data = await asyncio.to_thread(
                _call_openrouter_decision_sync, _jev_model(),
                {'messages': [], 'signals': {}},
                {'choice': {'type': 'choice', 'instructions': 'Picking the vision model tier for a small think tank simulation: a model that can reliably read a real screenshot (a player upload or a live-URL screenshot) as text. Reading what is actually in the image is the whole job -- it must describe the visible content, not just name the file. The candidate that best fits that job wins.', 'criteria': {c['id']: c['description'] for c in candidates}}},
            )
            pick_id = _jev_choice(data)[0]
        except Exception:
            pick_id = None
        ranked = [m for m in shortlist if m['id'] == pick_id] + [m for m in shortlist if m['id'] != pick_id]
        for candidate in ranked[:3]:
            if await asyncio.to_thread(_verify_model_works_sync,
                                       candidate['id'],
                                       candidate.get('provider') or pick_provider):
                vision_pick = candidate
                break
    if vision_pick:
        _vquals = _best_value_qualifiers_sync(vision_pool, vision_scores)
        _attach_latency_audit(vision_pick, _vquals[0] if _vquals else None)
        chosen['vision'] = vision_pick
    else:
        print('[model-tiers] no working vision-capable candidate found after fallback')

    with _db() as conn:
        _ensure_tier_fallbacks_table(conn)
        for band, m in chosen.items():
            # The pick's own dial provider (cheapest cross-provider listing)
            # when annotated; the registry pick provider otherwise.
            row_provider = m.get('provider') or pick_provider
            conn.execute(
                'INSERT INTO model_tiers (band, slug, name, price_per_m, provider, chosen_at) VALUES (?, ?, ?, ?, ?, ?) '
                'ON CONFLICT(band) DO UPDATE SET slug=excluded.slug, name=excluded.name, price_per_m=excluded.price_per_m, provider=excluded.provider, chosen_at=excluded.chosen_at',
                (band, m['id'], m['name'], m['price'], row_provider, time.time()),
            )
            conn.execute('DELETE FROM model_tier_fallbacks WHERE band = ?', (band,))
            for _rank, _fb in enumerate(fallbacks.get(band, []), 1):
                conn.execute(
                    'INSERT INTO model_tier_fallbacks (band, rank, slug, name, price_per_m, provider, chosen_at) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?)',
                    (band, _rank, _fb['id'], _fb['name'], _fb['price'],
                     _fb.get('provider') or row_provider, time.time()),
                )
            # Daily price/score log: look up the benchmark score the pick was
            # grounded on (first metric in the band's chain that has a score
            # for this model) and write today's row. Same-day re-runs update
            # the row in place (PK log_date+band) so it always reflects the
            # latest pick -- EXCEPT logged_at, which marks WHEN THE CURRENT
            # PICK FIRST APPEARED, not the last write: a same-slug re-run keeps
            # the original timestamp so the row's age is the value window's age
            # (read by get_tier_value_windows). A slug change resets it.
            _score, _bench = None, None
            for _b in BAND_BENCHMARK.get(band, ()):
                for _r in all_benchmark_rows:
                    if _r['model_id'] == m['id'] and _r['benchmark'] == _b:
                        _score, _bench = _r['score'], _b
                        break
                if _score is not None:
                    break
            # BP-63 audit columns ride the pick's own audit stamp: latency
            # median + sample count only when a usable median exists, and
            # speed_picked only when the pick is strictly pricier than the
            # cheapest in-floor qualifier (i.e. speed decided the order).
            _lat_ms, _lat_n, _speed = m.get('_latencyAudit') or (None, None, False)
            conn.execute(
                'INSERT INTO tier_daily_log (log_date, band, slug, name, price_per_m, benchmark, score, provider, logged_at, '
                'median_latency_ms, latency_samples, speed_picked) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) '
                'ON CONFLICT(log_date, band) DO UPDATE SET slug=excluded.slug, name=excluded.name, '
                'price_per_m=excluded.price_per_m, benchmark=excluded.benchmark, score=excluded.score, '
                'provider=excluded.provider, '
                'median_latency_ms=excluded.median_latency_ms, latency_samples=excluded.latency_samples, '
                'speed_picked=excluded.speed_picked, '
                'logged_at=CASE WHEN tier_daily_log.slug = excluded.slug '
                'THEN tier_daily_log.logged_at ELSE excluded.logged_at END',
                (time.strftime('%Y-%m-%d', time.gmtime()), band, m['id'], m['name'], m['price'], _bench, _score,
                 row_provider, time.time(),
                 _lat_ms, _lat_n, int(bool(_speed))),
            )
    log_action(None, 'model_tiers_refreshed', {band: m['id'] for band, m in chosen.items()})
    return chosen


def get_cached_model_tiers():
    with _db() as conn:
        rows = conn.execute(
            'SELECT band, slug, name, price_per_m, provider FROM model_tiers').fetchall()
    return {band: {'slug': slug, 'name': name, 'price': price, 'provider': provider}
            for band, slug, name, price, provider in rows}


def get_tier_daily_log(band=None, days=30):
    """Read the daily tier price/score history. Optional band filter;
    returns at most `days` days back (most recent first). Each row:
    {log_date, band, slug, name, price_per_m, benchmark, score}."""
    with _db() as conn:
        if band:
            rows = conn.execute(
                'SELECT log_date, band, slug, name, price_per_m, benchmark, score '
                'FROM tier_daily_log WHERE band = ? ORDER BY log_date DESC LIMIT ?',
                (band, days),
            ).fetchall()
        else:
            rows = conn.execute(
                'SELECT log_date, band, slug, name, price_per_m, benchmark, score '
                'FROM tier_daily_log ORDER BY log_date DESC LIMIT ?',
                (days * 6,),  # ~6 bands per day
            ).fetchall()
    return [
        {'log_date': r[0], 'band': r[1], 'slug': r[2], 'name': r[3],
         'price_per_m': r[4], 'benchmark': r[5], 'score': r[6]}
        for r in rows
    ]


def get_catalog_price_history(model_id=None, days=30):
    """Read the full-catalog daily price history. Optional model_id filter;
    returns at most `days` days back (most recent first). Each row:
    {log_date, model_id, price_per_m}."""
    with _db() as conn:
        if model_id:
            rows = conn.execute(
                'SELECT log_date, model_id, price_per_m FROM catalog_price_daily '
                'WHERE model_id = ? ORDER BY log_date DESC LIMIT ?',
                (model_id, days),
            ).fetchall()
        else:
            rows = conn.execute(
                'SELECT log_date, model_id, price_per_m FROM catalog_price_daily '
                'ORDER BY log_date DESC, price_per_m ASC LIMIT ?',
                (days * 50,),
            ).fetchall()
    return [{'log_date': r[0], 'model_id': r[1], 'price_per_m': r[2]} for r in rows]


def tier_value_ratios():
    """Per-band value ratio: today's (score / price_per_m) divided by the
    band's trailing 7-day median value (excluding today). >1.0 means today's
    pick is a stronger value than usual (cheap day for that band); <1.0
    means weaker (expensive day). Bands with fewer than 2 history days
    return 1.0 (neutral -- not enough data to judge). History rows count
    ONLY on the same benchmark as today's pick: the band benchmark is an
    ordered chain, so an instrument switch (coding led by kingbench4 from
    2026-11-29, coding_index before) changes the score scale, and mixing
    scales would report a fake value jump until the new benchmark builds
    its own history. Read by the sim's assignment loop to throttle
    non-urgent work in contracted bands."""
    today = time.strftime('%Y-%m-%d', time.gmtime())
    with _db() as conn:
        rows = conn.execute(
            'SELECT band, log_date, price_per_m, score, benchmark FROM tier_daily_log '
            'WHERE score IS NOT NULL AND price_per_m > 0 '
            'ORDER BY log_date DESC'
        ).fetchall()
    by_band = {}
    for band, log_date, price, score, benchmark in rows:
        by_band.setdefault(band, []).append((log_date, price, score, benchmark))
    ratios = {}
    for band, entries in by_band.items():
        today_bench = next(b for d, p, s, b in entries if d == today)
        today_vals = [(p, s) for d, p, s, b in entries if d == today]
        history = [(p, s) for d, p, s, b in entries
                   if d != today and b == today_bench]
        if not today_vals or len(history) < 2:
            ratios[band] = 1.0
            continue
        today_price, today_score = today_vals[0]
        today_value = today_score / today_price
        hist_values = sorted(s / p for p, s in history)
        n = len(hist_values)
        median = hist_values[n // 2] if n % 2 else (hist_values[n // 2 - 1] + hist_values[n // 2]) / 2
        ratios[band] = today_value / median if median > 0 else 1.0
    return ratios


def get_tier_value_windows():
    """Per-band value snapshot for the operator/player: the band's current
    score-per-dollar ratio vs its trailing 7-day median (tier_value_ratios),
    plus HOW LONG the current pick has been held (tier_daily_log.logged_at for
    today's row, which only advances when the slug changes). A ratio >= 1.3 on
    a freshly-changed pick is a cheap-value window the tank is riding. The
    operator would NOT otherwise see this -- only the resulting pick. Read-only."""
    ratios = tier_value_ratios()
    today = time.strftime('%Y-%m-%d', time.gmtime())
    now = time.time()
    with _db() as conn:
        rows = conn.execute(
            'SELECT band, slug, price_per_m, logged_at FROM tier_daily_log WHERE log_date = ?',
            (today,)).fetchall()
    windows = {}
    for band, slug, price, logged_at in rows:
        since = logged_at or now
        windows[band] = {
            'slug': slug,
            'price_per_m': price,
            'sinceTs': since,
            'sinceAgeS': max(0.0, now - since),
            'valueRatio': ratios.get(band, 1.0),
        }
    return {'ratios': ratios, 'windows': windows}


# Read-only board/status GETs must NOT wake a dormant tank: the browser polls
# state/health/sim continuously, and an open tab would otherwise defeat
# sleep-not-die dormancy (each poll would flip it awake). Pure telemetry
# (device check-in) is likewise non-waking -- it must land while asleep. Waking
# is reserved for anything that produces work, writes state, or is an explicit
# player command (non-GET), plus /api/escalation/resolve -- a GET that MUTATES
# (the player approving a pending escalation must wake the tank so the grant
# actually lands and the egress proxy refreshes). The one exception: pure
# telemetry writes (device check-in) are exempted separately, below.
_NON_WAKING_READS_BASE = {
    '/api/state', '/api/health', '/api/health/alerts', '/api/sim/status',
    '/api/sim/agents', '/api/activity', '/api/activity/summary', '/api/decisions',
    '/api/reviews', '/api/backlog', '/api/rooms', '/api/teams', '/api/library',
    '/api/library/search', '/api/library/file', '/api/library/passport',
    '/api/agent-files', '/api/agent-files/read', '/api/model-tiers',
    '/api/model-benchmark-scores', '/api/jev/model', '/api/jev/calibration',
    '/api/intent/sprints', '/api/intent/issues', '/api/intent/products',
    '/api/intent/wiki', '/api/passport/verify', '/api/player-inbox',
    '/api/pipelines', '/api/keys/credentials', '/api/sandbox-backups',
    '/api/shadow', '/', '/index.html',
}
# Kernel-safe set plus any operator additions from endpoint_policy.json.
_NON_WAKING_READS = set(_NON_WAKING_READS_BASE) | NON_WAKING_READS_EXTRA
# Pure telemetry that may WRITE while dormant WITHOUT waking the tank. Kept
# separate from the GET-only _NON_WAKING_READS and checked by _should_wake
# BEFORE the method test: the device check-in is a POST, but a phone Shortcut
# must never keep the think tank awake. Check-ins still land while asleep
# (the endpoint itself is not gated on _dormant()).
_NON_WAKING_WRITES_BASE = {'/api/device/checkin', '/a2a'}
_NON_WAKING_WRITES = set(_NON_WAKING_WRITES_BASE) | NON_WAKING_WRITES_EXTRA


def _should_wake(request):
    """True when a request should flip a dormant tank back awake: any write
    (non-GET) outside the telemetry set, or any GET outside the read-only
    board/status/telemetry set."""
    path = request.url.path
    if path in _NON_WAKING_READS and request.method == 'GET':
        return False
    if path in _NON_WAKING_WRITES:
        return False
    if request.method != 'GET':
        return True
    if path.startswith('/api/escalation/') and path != '/api/escalation/resolve':
        return False
    return True


def _selfedit_remediation_exempt(request):
    """True when this request is in-window remediation traffic that must
    NOT wake a dormant tank (see no_store). Narrow on purpose: only
    /api/selfedit/* paths, only while a remediation session is actually
    open (fired window + failing rows), and only when the caller proves a
    real agent key for the identity it names."""
    if not request.url.path.startswith('/api/selfedit/'):
        return False
    try:
        active = _selfedit.remediation_window()
    except Exception:
        return False
    if not active or request.headers.get('X-Dormancy-Window') != active:
        return False
    agent_id = request.headers.get('X-Dormancy-Agent') or ''
    if not agent_id or not verify_agent_key(
            agent_id, request.headers.get('X-Agent-Key')):
        return False
    log_action(agent_id, 'selfedit_remediation_traffic',
               {'window': active, 'path': request.url.path}, authorized=True)
    return True


def _selfedit_fix_headers(agent_id):
    """Slot headers the executor attaches to selfedit traffic while an
    in-window remediation session is open; the wake exemption
    (_selfedit_remediation_exempt) validates the same pair. Without an
    open session these calls still work, they just wake the tank if it is
    dormant like any other write."""
    try:
        active = _selfedit.remediation_window()
    except Exception:
        active = None
    if not active:
        return None
    return {'X-Dormancy-Window': active, 'X-Dormancy-Agent': agent_id or ''}


def _selfedit_validation_exempt(request):
    """True when this request is change-request VALIDATION traffic: a fired
    window holds for its validator's push decision, and the validator MUST be
    able to reach the selfedit endpoints without waking the tank (a wake
    would not undo the applied edits, but it disturbs the quiet slot the
    player approved). Narrow on purpose: /api/selfedit/* paths only, only
    while a window actually awaits validation, only the window's own
    validator, with a verified agent key."""
    if not request.url.path.startswith('/api/selfedit/'):
        return False
    try:
        active = _selfedit.validation_window()
    except Exception:
        return False
    if not active or request.headers.get('X-Dormancy-Window') != active:
        return False
    agent_id = request.headers.get('X-Dormancy-Agent') or ''
    if not agent_id or not verify_agent_key(
            agent_id, request.headers.get('X-Agent-Key')):
        return False
    if agent_id != _selfedit.window_validator(active):
        return False
    log_action(agent_id, 'selfedit_validation_traffic',
               {'window': active, 'path': request.url.path}, authorized=True)
    return True


def _selfedit_validate_headers(agent_id):
    """Slot headers for validator traffic while a fired window holds for
    validation; _selfedit_validation_exempt validates the same pair. Without
    a holding window these calls work normally (and wake the tank)."""
    try:
        active = _selfedit.validation_window()
    except Exception:
        active = None
    if not active:
        return None
    return {'X-Dormancy-Window': active, 'X-Dormancy-Agent': agent_id or ''}


_fired_quiet_cache = {'at': 0.0, 'window': None}


def _selfedit_fired_window_quiet():
    """True while a FIRED dormancy window covers now: the quiet slot the
    approval chain scheduled is exactly when apply_pass needs the tank to
    STAY dormant, so no request may wake it (2026-11-14: a waking poller
    oscillated wake/set-dormant through the whole noon slot, apply_pass
    never got a quiet second, and the window closed unsuccessful with the
    splice unapplied). The operator's explicit Telegram wake command runs in
    its own poller and bypasses this middleware entirely -- it stays the
    escape hatch. Cached ten seconds so the hot path stays cheap."""
    now = time.time()
    if now - _fired_quiet_cache['at'] < 10.0:
        return bool(_fired_quiet_cache['window'])
    try:
        _fired_quiet_cache['window'] = _selfedit._active_window_id()
        _fired_quiet_cache['at'] = now
    except Exception:
        _fired_quiet_cache['window'] = None
        _fired_quiet_cache['at'] = now
    return bool(_fired_quiet_cache['window'])


@app.middleware('http')
async def no_store(request: Request, call_next):
    # Local dev server for actively-edited files -- a cached stale
    # response is strictly worse than no caching at all. Bit us hard
    # mid-session already: a browser served a stale script from disk
    # cache without even a network round-trip, surviving a hard
    # navigation and a fresh tab.
    global _LAST_REQUEST_TIME
    # Read-only replica (2026-11-01): refuse every mutating method before
    # any handler runs. Session cookies minted by the primary verify here
    # (sessions live in the shared store), but login itself is a write, so
    # the replica only accepts an existing cookie.
    if READ_ONLY_MODE and request.method not in ('GET', 'HEAD', 'OPTIONS'):
        return JSONResponse(
            {'error': 'read-only replica: writes are served by the primary'},
            status_code=405)
    _LAST_REQUEST_TIME = time.time()
    # Wake-on-request (sleep-not-die): the first request to reach a DORMANT
    # server flips the think tank back awake BEFORE the handler runs, so the
    # admin/browser request that resumes activity does so on an already-warm
    # server. Read-only board/status GETs and pure telemetry do NOT wake
    # (see _NON_WAKING_READS) -- an open tab must not defeat dormancy.
    if _dormant() and _should_wake(request):
        if (_selfedit_remediation_exempt(request)
                or _selfedit_validation_exempt(request)):
            # An open change-window remediation session: the responsible
            # agents MUST be able to reach the fix endpoints (and read their
            # mail) without waking the tank, since a wake exits the quiet
            # window their fixes are happening inside. Narrow by path,
            # remediation state, and verified agent identity.
            # Same for a fired window that HOLDS for its validator's push
            # decision (two-agent change requests): the validator must
            # review and approve/deny without disturbing the quiet slot
            # the player approved.
            pass
        elif _selfedit_fired_window_quiet():
            # Any other traffic inside a fired window: serve it without
            # waking (2026-11-14). A wake here would undo the dormancy the
            # window exists to provide -- apply_pass only runs while
            # dormant -- and a waking poller can starve the whole slot.
            pass
        else:
            _set_dormant(False)
            print(f'[idle] wake request from {request.client.host if request.client else "?"} -- think tank resumed', flush=True)
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    return response


# DENY-BY-DEFAULT auth. Every route requires a real logged-in session (or a
# valid agent key) UNLESS it appears in this explicit public list. The old
# shape was the inverse -- a protected-prefix allowlist -- and it decayed the
# way those always do: a NEW route was public until someone remembered to add
# it, and forgetting was silent because tests inject sessions, so nothing
# failed. Here forgetting is loud: the route just 401s until it is deliberately
# classified, and tests/test_auth_surface.py pins the list below so an
# accidental public addition fails CI.
#
# What stays public, and why:
#   - the login surface ('/', '/index.html', '/login', '/logout') -- must
#     work before any session exists
#   - open UI reads the unauthenticated shell uses (rooms, teams, backlog,
#     templates, avatars)
#   - routes that enforce their OWN credential in the handler: session-only
#     (_require_player_session / verify_session), operator gates
#     (_operator_gate), agent-key checks, or their own token header (device
#     key, SMS forward secret, sublow/jev grant, the per-escalation resolve
#     token). Their handler gate IS the access control; the middleware must
#     not double-gate or break them, so they are listed here.
#
# Everything else is protected by default with no listing required: state,
# log, decide, browse, execute, curl, pipeline, library, intent, keys,
# player-email, player-inbox, budget, health, sim, model tiers, tier value
# windows, escalation status, review/escalate, sandbox-*, evidence, coverage,
# policy, and the rest. /api/player-email/credential is the historical
# example of why the default must be CLOSED rather than open: its own handler
# only rejects a caller who SELF-IDENTIFIES as an agent, so under the old
# missing-prefix shape a request carrying no credentials at all reached it
# and silently overwrote the player's real Gmail app-password.
AUTH_PUBLIC_PATHS = (
    # NOTE: the login surface '/' and '/index.html' are NOT listed here --
    # they are handled by exact match inside _is_public_path, because a
    # startswith entry of '/' would match every path and disable the gate.
    '/login', '/logout',                                # login surface
    '/api/rooms', '/api/teams', '/api/backlog',         # open UI reads
    '/api/templates', '/api/avatar',
    '/api/escalation/resolve',                          # its own per-escalation token gate
    '/api/chat',                                        # session OR agent key, in-handler
    '/api/pair/',                                       # pairing mode: player session OR PAIR_KEY, in-handler (431_pair_service)
    '/api/mail', '/api/reports', '/api/download',
    '/api/file-grants', '/api/app-grants',
    '/api/device/checkin',                              # X-Device-Key
    '/api/device/',                                     # call-home devices (427_device_bridge): register/status/request want an operator session, poll/results want X-Device-Token, agent/observe wants an agent key -- every handler gates itself
    '/api/webhook/',                                    # X-Webhook-Key (external watchers, any channel)
    '/api/villages/',                                   # village heartbeat: X-Parent-Token, in-handler (194)
    '/api/villages-self/',                              # village move-in: X-Parent-Token, in-handler (196)
    '/api/admin/move-team-to-village',                  # admin key OR parent token, in-handler (196)
    '/api/admin/return-village-cards',                  # admin key OR parent token, in-handler (196)
    '/api/admin/send-visitor',                          # admin key OR parent token, in-handler (197)
    '/api/visit-requests',                              # agent key, in-handler (198): agents ask to visit
    '/api/task-budget', '/api/budget', '/api/env/reload',
    '/api/ais', '/api/market', '/api/rss', '/api/ws',
    '/api/data-sources', '/api/credentials',
    '/api/sms',                                         # incl. inbound (X-SMS-Forward-Secret)
    '/api/habit-link',                                  # browser extension: X-Habit-Link-Token, in-handler (199); toggle/summary stay operator-gated in-handler
    '/api/experiments',                                 # incl. inference (grant token)
    '/api/rule-proposals', '/api/success-proposals',
    # A2A Agent Card is public metadata (no secrets); the /a2a endpoint itself
    # still requires a player session or a director/admin key.
    '/.well-known/agent-card.json', '/.well-known/agent.json',
    # MCP edge (440_mcp_edge.py): the login middleware's session cookie has no
    # meaning for MCP clients, so the path is public HERE and self-guards with
    # a bearer token -- fail closed when THINK_TANK_MCP_TOKEN is unset (503).
    '/mcp',
    # Enterprise page shell: public HTML only. Its data endpoints stay
    # operator-only and enforce auth in their own handlers.
    '/admin/enterprise',
)
# Static assets the login shell needs before any session exists. This
# extension allowlist is what stops world/*.py, grants.json, api_services.json,
# sandbox_egress_grants.json, and the whole tests/ tree from being fetched by
# an anonymous GET -- the same class of exposure that once served
# .secret_keys/edek.key unauthenticated (the key was moved instead of the
# mount being closed; this closes the class). A path that is not a listed
# asset extension falls through to the session requirement.
AUTH_PUBLIC_STATIC_EXTENSIONS = ('.js', '.css', '.html', '.png', '.jpg', '.jpeg',
                                 '.gif', '.svg', '.ico', '.webp', '.woff', '.woff2', '.map')


def _is_public_path(path):
    # Exact match first: '/' must never be a startswith entry (it would match
    # every path and disable the whole gate). Prefix entries below are chosen
    # so over-matching only ever lands on routes that self-guard in-handler
    # (e.g. '/api/rooms' also covers '/api/rooms/{room}/purpose', which
    # requires an agent key in its own handler).
    if path in ('/', '/index.html'):
        return True
    if any(path.startswith(p) for p in AUTH_PUBLIC_PATHS):
        return True
    ext = os.path.splitext(urllib.parse.urlparse(path).path)[1].lower()
    return ext in AUTH_PUBLIC_STATIC_EXTENSIONS


def _valid_agent_key_presented(presented_key):
    # Reverse lookup: does this bearer key belong to any real agent? The
    # server's own content executors (and other agent-loopback paths) call
    # protected endpoints with ONLY an X-Agent-Key -- no session cookie, since
    # a loopback isn't a browser. Those must authenticate as the agent rather
    # than be bounced here. A key that matches nothing stays rejected. This is
    # the same "a valid agent key IS a credential" rule the /api/chat handler
    # already applies, just centralized for every protected route.
    if not presented_key:
        return False
    with _db() as conn:
        row = conn.execute('SELECT agent_id FROM agent_keys WHERE secret_key = ?',
                           (presented_key,)).fetchone()
    return row is not None


def _valid_theo_ask_credential(request):
    # A granted Theo key (ask 3) is a bearer credential, but a
    # SCOPED one: it opens /api/theo/ask and no other door. The
    # registry verifies hash, revocation, and expiry together --
    # the same check the ask route itself runs -- so a revoked or
    # expired key stops passing the door too. Every other protected
    # route still requires a player session or a real agent key:
    # a brand bot holding a Theo key cannot read the rest of the
    # think tank, and a Theo key is never accepted as a sim agent
    # identity anywhere else.
    if request.url.path != '/api/theo/ask':
        return False
    presented = request.headers.get('X-Agent-Key')
    if not presented or _KEY_REGISTRY is None:
        return False
    return _KEY_REGISTRY.verify(presented) is not None


# Player-authored work trust (Fix B). Three endpoints -- /api/browse,
# /api/browser-act, /api/download -- let a host that a PLAYER-authored task
# explicitly named skip the Jev gate, the same way the domain allowlist does.
# That trust used to ride in a caller-set body boolean (`workContextTrusted`),
# so any agent could set it and launder its OWN authored text (naming any URL)
# past Jev. The trust anchor is now server-side: the executor that read
# `task.playerAuthored` off the STORED task mints a one-time nonce here and
# hands it to the endpoint, which redeems it against this same in-memory
# ledger. The agent's own model call never sees or mints the nonce.
_WORK_TRUST_TTL_MS = 30 * 60 * 1000
_work_trust_nonces: dict = {}  # nonce -> expires_at (ms)


def _mint_work_trust_nonce():
    """Server-side: prove a work-context bypass is backed by a stored
    player-authored task. Only the executors (server code) call this, after
    reading task['playerAuthored'] from the real task -- never an agent's
    request body. Returns an opaque nonce redeemable exactly once."""
    nonce = secrets.token_hex(16)
    now = int(time.time() * 1000)
    # opportunistic GC so the ledger can't grow without bound
    for k in [k for k, exp in _work_trust_nonces.items() if exp <= now]:
        _work_trust_nonces.pop(k, None)
    _work_trust_nonces[nonce] = now + _WORK_TRUST_TTL_MS
    return nonce


def _redeem_work_trust_nonce(nonce):
    """True (and consume) when the nonce is a live, server-minted token for a
    player-authored task. Anything absent, expired, or replayed is False."""
    if not nonce or not isinstance(nonce, str):
        return False
    exp = _work_trust_nonces.pop(nonce, None)
    return bool(exp and exp > int(time.time() * 1000))


def _work_trust_from_body(body):
    """Resolve the work-context trust for a request body. Only a redeemed
    server-minted nonce can be trusted -- the legacy `workContextTrusted`
    boolean is ignored (kept in the payload for older callers, but it no
    longer grants the bypass)."""
    return _redeem_work_trust_nonce(body.get('workTrustNonce'))


def _a2a_bearer_agent(request):
    """A2A clients send `Authorization: Bearer <agent key>`; accept that only
    on /a2a so the rest of the surface keeps its existing auth rules."""
    if request.url.path != '/a2a':
        return False
    auth = (request.headers.get('Authorization') or '').strip()
    if not auth.lower().startswith('bearer '):
        return False
    return _valid_agent_key_presented(auth[7:].strip())


@app.middleware('http')
async def require_login(request: Request, call_next):
    if not _is_public_path(request.url.path):
        if not verify_session(request.cookies.get(SESSION_COOKIE_NAME)) \
                and not _valid_agent_key_presented(request.headers.get('X-Agent-Key')) \
                and not _a2a_bearer_agent(request) \
                and not _valid_theo_ask_credential(request):
            return JSONResponse({'error': 'Unauthorized -- please log in'}, status_code=401)
    return await call_next(request)


@app.post('/save')
async def save_collision(request: Request):
    try:
        data = await request.json()
        if not ('grid' in data and 'cols' in data and 'rows' in data):
            raise ValueError('collision grid needs grid, cols and rows')
    except Exception as e:
        return PlainTextResponse(str(e), status_code=400)
    with open(os.path.join(ROOT, 'collision_grid.json'), 'w') as f:
        json.dump(data, f)
    log_action(None, 'save_collision_grid')
    return PlainTextResponse('saved')


@app.post('/save-doors')
async def save_doors(request: Request):
    try:
        data = await request.json()
        for building, d in data.items():
            if not {'x', 'y', 'w', 'h'} <= d.keys():
                raise ValueError(f'{building} needs x, y, w and h')
    except Exception as e:
        return PlainTextResponse(str(e), status_code=400)
    with open(os.path.join(ROOT, 'door_triggers.json'), 'w') as f:
        json.dump(data, f, indent=2)
    log_action(None, 'save_door_triggers')
    return PlainTextResponse('saved')


_STATE_CACHE = {'version': None, 'data': None, 'text': None,
                'text_session': None, 'at': 0.0}
_STATE_CACHE_LOCK = threading.RLock()
_STATE_REBUILD_MIN_GAP_S = 60.0


def _state_session_text_locked(cache):
    """Build (once per version) the agentKeys-carrying response text for
    session callers. Lock held (RLock: pick() may re-enter from inside the
    rebuild block)."""
    if cache['text_session'] is None and cache['data'] is not None:
        sess = dict(cache['data'])
        agent_keys = {}
        for def_ in sess.get('agentRoster', []):
            agent_id = def_.get('id')
            if agent_id:
                agent_keys[agent_id] = get_or_create_agent_key(agent_id)
        sess['agentKeys'] = agent_keys
        cache['text_session'] = json.dumps(
            sess, ensure_ascii=False, allow_nan=False,
            separators=(',', ':'))
    return cache['text_session']


def _state_cache_version():
    """Cheap version triple for the /api/state response cache: the kv blob's
    updated_at plus the archive's row count and newest row. (2026-11-15)
    /api/state used to re-read kv_state and merge every task_archive blob
    PER REQUEST -- at ~23k archived tasks that parsed ~3 GB of JSON and
    re-serialized a ~190 MB response per console poll, and RSS climbed
    ~2 GB/minute into the OOM killer once the operator's console tab
    started polling the VM tank (tracemalloc caught the giant
    json.dumps strings live). The cache serves pre-serialized bytes until
    the version moves, and rebuilds at most once a minute however fast
    the sim saves, so bursty saves cannot bring the churn back."""
    try:
        with _db() as conn:
            row = conn.execute(
                'SELECT updated_at FROM kv_state WHERE id = 1').fetchone()
            arch = conn.execute(
                'SELECT COUNT(*), COALESCE(MAX(updated_at), 0) '
                'FROM task_archive').fetchone()
        if row is None:
            return None
        return (row[0], arch[0], arch[1])
    except Exception:
        return None


def _state_response_bytes(session):
    """(text, cold) for /api/state. text is the pre-serialized response for
    this caller kind (session callers get the agentKeys variant, built once
    per version -- the keys are stable get_or_create values). cold means an
    empty database: the caller runs the legacy seed path. Stale-but-recent
    views are served while inside the rebuild gap."""
    version = _state_cache_version()
    if version is None:
        return None, 'cold'
    cache = _STATE_CACHE

    def pick():
        if not session:
            return cache['text']
        with _STATE_CACHE_LOCK:
            return _state_session_text_locked(cache)

    if version == cache['version'] and cache['text'] is not None:
        return pick(), None
    rebuild_due = (time.time() - cache['at'] >= _STATE_REBUILD_MIN_GAP_S
                   or cache['text'] is None)
    if not rebuild_due:
        return pick(), None
    with _STATE_CACHE_LOCK:
        if version == cache['version'] and cache['text'] is not None:
            return pick(), None
        if (time.time() - cache['at'] < _STATE_REBUILD_MIN_GAP_S
                and cache['text'] is not None):
            return pick(), None
        # The gap timer advances BEFORE the build: a failing rebuild must
        # still throttle the next attempt, or every poll would re-merge
        # the whole archive while the DB is unhappy.
        cache['at'] = time.time()
        data = get_state_from_db(archive_merge='alias')
        if data is None:
            return None, 'cold'
        if _heal_agent_identity(data) and not READ_ONLY_MODE:
            save_state_to_db(data)
        base = {k: v for k, v in data.items() if k != 'agentKeys'}
        cache['text'] = json.dumps(base, ensure_ascii=False,
                                   allow_nan=False, separators=(',', ':'))
        cache['text_session'] = None
        cache['data'] = data
        cache['version'] = version
        if session:
            _state_session_text_locked(cache)
        return pick(), None


@app.get('/api/state')
async def get_state(request: Request):
    # A genuinely empty database gets the server-owned default roster
    # seeded here (see _seed_default_roster) so the client never has to
    # generate or hardcode a single agent name -- cold start and warm
    # start both read names from the DB.
    session = bool(verify_session(request.cookies.get(SESSION_COOKIE_NAME)))
    text, cold = _state_response_bytes(session)
    if not cold and text is not None:
        return Response(content=text, media_type='application/json')
    data = get_state_from_db(archive_merge='alias')
    if data is None:
        _seed_default_roster()
        data = get_state_from_db(archive_merge='alias')
    if data is None:
        return JSONResponse(None)
    # Close the race a per-tick-only heal leaves open: a stale client tab's
    # autosave can re-break identity fields in the window between two sim
    # ticks, and a NEW page load landing in exactly that window would adopt
    # the broken snapshot into its own in-memory AGENTS for its whole
    # session (a full re-GET never happens again after boot -- only position
    # deltas do). Healing synchronously on every read guarantees no client
    # ever sees a broken record, regardless of tick timing.
    if _heal_agent_identity(data):
        if READ_ONLY_MODE:
            # The replica cannot persist the heal; serve the healed view.
            # The primary's own per-tick heal persists the same fix.
            pass
        else:
            save_state_to_db(data)
    # Per-agent keys ride along with state ONLY for the player's browser (a
    # real session), where the client uses them for attribution tags on
    # browse/execute/pipeline calls. An agent-key-authenticated caller (a
    # content executor loopback) must NOT be handed every other agent's key:
    # those keys gate key-authenticated endpoints, and a hostile agent would
    # read all of them, mint its own, and impersonate anyone.
    if session:
        agent_keys = {}
        for def_ in data.get('agentRoster', []):
            agent_id = def_.get('id')
            if agent_id:
                agent_keys[agent_id] = get_or_create_agent_key(agent_id)
        data['agentKeys'] = agent_keys
    return JSONResponse(data)
