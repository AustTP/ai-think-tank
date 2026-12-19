# Weekly forecast (operator decision, 2026-11-13): every Friday 20:00
# America/New_York, the tank sends the owner one Telegram digest --
#
#   SPEND      the trailing-7-day burn forecast per service, the
#              per-provider caps, the JEV/MPP lanes, and this week's
#              tier price moves. The same numbers the Bank shows, but
#              delivered on a cadence instead of on demand -- the
#              OpenRouter blowout was visible weeks early in exactly
#              these numbers.
#   WORLD CLOCK which continents and major countries are awake or asleep
#              right now (population-weighted), plus the major exchange
#              sessions. This is the money-timing lens: at 20:00 ET
#              Friday, Europe is asleep, Oceania/Asia are in their
#              Saturday, and the only always-open market is crypto.
#   REVENUE    dormant by design -- the tank has no inbound ledger yet.
#              The section activates the moment one exists; until then
#              it says so, so the owner never mistakes absence for zero.
#   FUNDING    the month-end funding readout (operator, 2026-11-29): each
#              dialing provider's trailing monthly spend, its projected
#              next-month spend and share of the model budget, the top-up
#              it actually needs (prepaid/promo credit subtracted where
#              probeable), and a value readout -- points per $/M for each
#              band's live pick, so the owner can see WHERE the value sits
#              across the five accounts before wiring money.
#
# A report is not an action: the loop is read-only (DB reads + one Telegram
# push), so it needs no change-window. Scheduling is zone-aware
# (America/New_York) so DST can never drift the fire time.
import json
import math as _math
import time
import urllib.request
import zoneinfo as _zoneinfo
from datetime import datetime as _datetime, timedelta as _timedelta

_FORECAST_CREDITS_TTL_S = 300
_STRAITLY_CREDITS_CACHE = {'at': 0.0, 'data': None}


def _straitly_account_credits():
    """Live GET api.straitly.ai/api/v1/credits -- the operator's prepaid
    balance on the Straitly account (2026-11-13: they fund it once, ~$99,
    and expect it to last the month; the digest should SHOW that number,
    not just the monthly cap). Same fail-closed contract as the OpenRouter
    probe: None on any failure, so the digest omits the line rather than
    showing stale or fabricated numbers."""
    key = (_load_env().get('STRAITLY_API_KEY') or '').strip()
    if not key:
        return None
    now = time.time()
    cached = _STRAITLY_CREDITS_CACHE
    if cached['data'] is not None and (now - cached['at']) < _FORECAST_CREDITS_TTL_S:
        return cached['data']
    try:
        req = urllib.request.Request(
            'https://api.straitly.ai/api/v1/credits',
            headers={'Authorization': f'Bearer {key}',
                     'User-Agent': 'AIThinkTankAgent/1.0'})
        with urllib.request.urlopen(req, timeout=10) as resp:  # nosec B310 -- fixed Straitly API host
            data = json.loads(resp.read().decode('utf-8', errors='replace')) \
                .get('data') or {}
        total_credits = float(data.get('total_credits') or 0)
        total_usage = float(data.get('total_usage') or 0)
        result = {'totalCredits': total_credits, 'totalUsage': total_usage,
                  'remaining': max(0.0, total_credits - total_usage)}
        cached['at'] = now
        cached['data'] = result
        return result
    except Exception:
        return None


FORECAST_TZ = 'America/New_York'
WEEKLY_FORECAST_LOCAL_HOUR = 20      # 8:00 pm Eastern, Fridays
WEEKLY_FORECAST_WEEKDAY = 4          # Monday=0 ... Friday=4

# Population in millions (approximate, rounded) -- the weights for the
# awake/asleep share. Tracked population is ~5.0B; the digest says so
# rather than pretending world coverage.
_WORLD_CLOCK = (
    # (continent, country, tz, population_m)
    ('Asia', 'China', 'Asia/Shanghai', 1412),
    ('Asia', 'India', 'Asia/Kolkata', 1428),
    ('Asia', 'Indonesia', 'Asia/Jakarta', 277),
    ('Asia', 'Pakistan', 'Asia/Karachi', 240),
    ('Asia', 'Bangladesh', 'Asia/Dhaka', 173),
    ('Asia', 'Japan', 'Asia/Tokyo', 124),
    ('Asia', 'Philippines', 'Asia/Manila', 117),
    ('Asia', 'Vietnam', 'Asia/Ho_Chi_Minh', 99),
    ('Asia', 'Thailand', 'Asia/Bangkok', 72),
    ('Asia', 'Turkey', 'Asia/Istanbul', 85),
    ('Asia', 'South Korea', 'Asia/Seoul', 52),
    ('Asia', 'Saudi Arabia', 'Asia/Riyadh', 36),
    ('Europe', 'Russia', 'Europe/Moscow', 144),
    ('Europe', 'UK', 'Europe/London', 68),
    ('Europe', 'Germany', 'Europe/Berlin', 84),
    ('Europe', 'France', 'Europe/Paris', 65),
    ('Europe', 'Italy', 'Europe/Rome', 59),
    ('Europe', 'Spain', 'Europe/Madrid', 48),
    ('Europe', 'Poland', 'Europe/Warsaw', 37),
    ('Europe', 'Netherlands', 'Europe/Amsterdam', 18),
    ('Africa', 'Nigeria', 'Africa/Lagos', 224),
    ('Africa', 'Ethiopia', 'Africa/Addis_Ababa', 126),
    ('Africa', 'Egypt', 'Africa/Cairo', 113),
    ('Africa', 'DR Congo', 'Africa/Kinshasa', 102),
    ('Africa', 'South Africa', 'Africa/Johannesburg', 60),
    ('Africa', 'Kenya', 'Africa/Nairobi', 55),
    ('Americas', 'US East', 'America/New_York', 260),
    ('Americas', 'Mexico', 'America/Mexico_City', 128),
    ('Americas', 'Brazil', 'America/Sao_Paulo', 216),
    ('Americas', 'US West', 'America/Los_Angeles', 55),
    ('Americas', 'Colombia', 'America/Bogota', 52),
    ('Americas', 'Argentina', 'America/Argentina/Buenos_Aires', 46),
    ('Americas', 'Canada', 'America/Toronto', 40),
    ('Oceania', 'Australia', 'Australia/Sydney', 26),
    ('Oceania', 'New Zealand', 'Pacific/Auckland', 5),
)

# Major exchange sessions: (name, tz, open_min, close_min) in exchange-local
# minutes-from-midnight, weekdays only. Approximate windows; the digest says
# "approx" for the lunch-split venues. Crypto is 24/7 and always shown open.
_EXCHANGES = (
    ('NYSE', 'America/New_York', 9 * 60 + 30, 16 * 60),
    ('LSE', 'Europe/London', 8 * 60, 16 * 60 + 30),
    ('XETRA', 'Europe/Berlin', 9 * 60, 17 * 60 + 30),
    ('TSE', 'Asia/Tokyo', 9 * 60, 15 * 60),
    ('SSE', 'Asia/Shanghai', 9 * 60 + 30, 15 * 60),
)


def _awake_view(now=None):
    """Who is awake right now: per (continent, country) local time, the
    awake flag (07:00-23:00 local), the weekend flag (Sat/Sun locally),
    and the population-weighted share. `now` is UTC; None = wall clock."""
    now = now or _datetime.now(_zoneinfo.ZoneInfo('UTC'))
    if now.tzinfo is None:
        now = now.replace(tzinfo=_zoneinfo.ZoneInfo('UTC'))
    total = 0.0
    awake = 0.0
    rows = []
    for continent, country, tzname, pop_m in _WORLD_CLOCK:
        try:
            local = now.astimezone(_zoneinfo.ZoneInfo(tzname))
        except Exception:
            continue
        is_awake = 7 <= local.hour < 23
        is_weekend = local.weekday() >= 5
        total += pop_m
        if is_awake:
            awake += pop_m
        rows.append({'continent': continent, 'country': country,
                     'tz': tzname, 'popM': pop_m,
                     'local': local.strftime('%H:%M %a'),
                     'awake': is_awake, 'weekend': is_weekend})
    share = round(awake / total, 2) if total else None
    return {'rows': rows, 'awakeShare': share,
            'trackedPopM': round(total), 'awakePopM': round(awake)}


def _sessions_view(now=None):
    """The major exchange sessions at `now`: open/closed per venue, plus
    crypto's always-open line. Weekends are closed for every listed venue."""
    now = now or _datetime.now(_zoneinfo.ZoneInfo('UTC'))
    if now.tzinfo is None:
        now = now.replace(tzinfo=_zoneinfo.ZoneInfo('UTC'))
    out = []
    for name, tzname, open_min, close_min in _EXCHANGES:
        try:
            local = now.astimezone(_zoneinfo.ZoneInfo(tzname))
        except Exception:
            continue
        minutes = local.hour * 60 + local.minute
        open_now = local.weekday() < 5 and open_min <= minutes < close_min
        out.append({'name': name, 'open': open_now,
                    'local': local.strftime('%H:%M %a')})
    return {'venues': out, 'crypto': True}


def _next_weekly_run(now=None):
    """The next Friday 20:00 America/New_York STRICTLY after `now` (UTC or
    naive-UTC). Zone-aware: the local 20:00 target is materialized through
    ZoneInfo, so DST never drifts the fire time."""
    now = now or _datetime.now(_zoneinfo.ZoneInfo('UTC'))
    if now.tzinfo is None:
        now = now.replace(tzinfo=_zoneinfo.ZoneInfo('UTC'))
    tz = _zoneinfo.ZoneInfo(FORECAST_TZ)
    local = now.astimezone(tz)
    candidate = local.replace(hour=WEEKLY_FORECAST_LOCAL_HOUR, minute=0,
                              second=0, microsecond=0)
    days_ahead = (WEEKLY_FORECAST_WEEKDAY - candidate.weekday()) % 7
    candidate += _timedelta(days=days_ahead)
    if candidate <= local:
        candidate += _timedelta(days=7)
    return candidate


async def _weekly_forecast_loop():
    while True:
        try:
            target = _next_weekly_run()
            await asyncio.sleep(max(1.0, (target - _datetime.now(
                _zoneinfo.ZoneInfo('UTC'))).total_seconds()))
            await asyncio.to_thread(_send_weekly_forecast)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            import traceback
            print(f'[weekly-forecast] loop error: {e}\n{traceback.format_exc()}',
                  flush=True)
            await asyncio.sleep(600)


def _funding_bucket_month_slice(bucket, month):
    """One ledger bucket's spend inside a 'YYYY-MM' window, from its byDay
    ('YYYY-MM-DD') or byMonth ('YYYY-MM') series. A bucket with neither
    series predates the series and reads as 0.0 -- never guessed from its
    lifetime `used` total."""
    if not isinstance(bucket, dict):
        return 0.0
    total = 0.0
    for series in (bucket.get('byDay'), bucket.get('byMonth')):
        for key, value in (series or {}).items():
            if isinstance(key, str) and key.startswith(month):
                total += float(value or 0)
    return total


def _funding_provider_month_spend(ledger, provider, month):
    """One dialing provider's spend inside a 'YYYY-MM' window. Every
    non-default provider reads its own __provider__/ rollup byMonth series;
    the DEFAULT transport's provider (today OpenRouter) uses the same
    subtraction chain as _provider_month_used_for_cap, month-parameterized:
    tracked service lanes minus the non-OpenRouter vendor keys minus the
    JEV/MPP decision lanes minus every other provider's rollup."""
    import serve as _serve
    if provider != _serve.DEFAULT_DIALING_PROVIDER:
        return _funding_bucket_month_slice(
            ledger.get(_provider_spend_key(provider)), month)
    # The reserved lane keys live on the bank module (owner of the ledger
    # shape); only some are re-exported into serve's namespace.
    import integrations.bank as _bank
    total = 0.0
    excluded = set(_bank._NON_OPENROUTER_LEDGER_KEYS) | {_serve.APIFY_LEDGER_KEY}
    for key, bucket in ledger.items():
        if key in excluded or not _is_tracked_service_bucket(key, bucket):
            continue
        total += _funding_bucket_month_slice(bucket, month)
    total -= _funding_bucket_month_slice(ledger.get(_bank._JEV_LEDGER_KEY), month)
    total -= _funding_bucket_month_slice(ledger.get(_bank._MPP_LEDGER_KEY), month)
    for other in DIALING_PROVIDERS:
        if other != provider:
            total -= _funding_bucket_month_slice(
                ledger.get(_provider_spend_key(other)), month)
    return round(max(0.0, total), 6)


def _funding_forecast_view(now=None):
    """The month-end funding readout for the dialing providers (operator,
    2026-11-29): for each account, its trailing monthly spend history, a
    NEXT-MONTH projection, its share of the projected model budget, and how
    much top-up the account actually needs given what is still prepaid on
    it. Projection basis: the mean of the up-to-3 most recent COMPLETE
    months from each provider's rollup; a provider with no complete month
    yet (newly onboarded) is projected from its month-to-date scaled to a
    full month. Shares are the deposit split the operator asked for
    (2026-11-29): at the start of the month, each provider's share of the
    projected model budget is the percentage of the month's funding total to
    add to that account (a $50 total at 50% means $25 into that account).
    The top-up column is what the operator actually needs to DEPOSIT at
    month end, given what is still prepaid on the account.

    Read-only: ledger + tier rows + benchmark scores. A read failure
    degrades the section, never the digest."""
    now = now or _datetime.now(_zoneinfo.ZoneInfo('UTC'))
    month = now.strftime('%Y-%m')
    ledger = _spend_ledger_read() or {}
    rows = []
    for provider in DIALING_PROVIDERS:
        complete = {}
        if provider != DEFAULT_DIALING_PROVIDER:
            bucket = (ledger.get(_provider_spend_key(provider)) or {})
            series = bucket.get('byMonth') or {}
            complete = {key: float(value or 0) for key, value in series.items()
                        if isinstance(key, str) and key.startswith('20')
                        and key < month and len(key) == 7}
        else:
            # The default transport's dollars sit in service lanes, so its
            # history is the subtraction chain per month.
            known_months = set()
            for bucket in ledger.values():
                if not isinstance(bucket, dict):
                    continue
                for series in (bucket.get('byDay'), bucket.get('byMonth')):
                    for key in (series or {}):
                        if isinstance(key, str) and key.startswith('20') \
                                and key[:7] < month:
                            known_months.add(key[:7])
            for key in known_months:
                complete[key] = _funding_provider_month_spend(
                    ledger, provider, key)
            complete = {k: v for k, v in complete.items() if v > 0}
        recent = sorted(complete)[-3:]
        history_avg = round(sum(complete[m] for m in recent) / len(recent), 2) \
            if recent else None
        mtd = _provider_month_used_for_cap(ledger, provider)
        if history_avg is not None:
            projection = history_avg
            basis = f'{len(recent)}-month avg'
        else:
            day = now.day
            days_in_month = ((_datetime(now.year + (now.month == 12),
                                        (now.month % 12) + 1, 1)
                              - _timedelta(days=1)).day)
            projection = round(mtd * days_in_month / max(1, day), 2)
            basis = 'mtd-scaled (no complete month yet)'
        rows.append({'name': provider, 'mtd': mtd,
                     'history': complete or None,
                     'projection': projection, 'basis': basis,
                     'cap': _provider_spend_cap(provider),
                     'capped': _provider_cap_exceeded(provider)})
    total_projection = sum(r['projection'] for r in rows)
    for row in rows:
        row['share'] = (row['projection'] / total_projection
                        if total_projection > 0 else None)
    # Top-up column: what the operator actually needs to DEPOSIT at month
    # end, given what the account still holds. OpenRouter and Straitly
    # expose live prepaid balances; nous's cap IS its promo credit (a
    # tripped cap means the promo is spent); every other prepaid account
    # has no probeable balance, so its column stays unknown instead of
    # fabricating a number.
    or_credits = _openrouter_account_credits()
    st_credits = _straitly_account_credits()
    for row in rows:
        name = row['name']
        if name == 'openrouter' and or_credits:
            row['prepaid'] = or_credits['remaining']
        elif name == 'straitly' and st_credits:
            row['prepaid'] = st_credits['remaining']
        elif name == 'nous' and not row['capped']:
            row['prepaid'] = row['cap']
            row['basis'] = 'promo credit live (cap IS the credit)'
        else:
            row['prepaid'] = None
        row['topup'] = (max(0.0, round(row['projection'] - row['prepaid'], 2))
                        if row['prepaid'] is not None else None)
    return {'month': month, 'providers': rows,
            'totalProjection': round(total_projection, 2)}


def _funding_value_view():
    """Where the value sits across the dialing providers (operator,
    2026-11-29): each band's live pick with its primary-benchmark score and
    its $/M price, expressed as points per $/M -- the capability bought per
    dollar at TODAY's catalog prices. Read-only; tiers with no score yet
    are skipped (a price without a capability number is not a value)."""
    with _db() as conn:
        tiers = conn.execute(
            'SELECT band, slug, provider, price_per_m FROM model_tiers '
            'ORDER BY band').fetchall()
    scores = {}
    for row in get_model_benchmark_scores():
        scores.setdefault(row['model_id'], {})[row['benchmark']] = row['score']
    out = []
    for band, slug, provider, price_per_m in tiers:
        price = float(price_per_m or 0)
        if price <= 0:
            continue
        bench = _funding_band_primary_score(slug, band, scores)
        if bench is None:
            continue
        benchmark, score = bench
        out.append({'band': band, 'slug': slug, 'provider': provider,
                    'benchmark': benchmark, 'score': score,
                    'pricePerM': price,
                    'ptsPerDollar': round(score / price, 1)})
    out.sort(key=lambda r: -r['ptsPerDollar'])
    return out


def _funding_band_primary_score(slug, band, scores):
    for benchmark in BAND_BENCHMARK.get(band) or ():
        value = (scores.get(slug) or {}).get(benchmark)
        if value is not None:
            return benchmark, float(value)
    return None


def _funding_invest_view():
    """The invest readout (operator, 2026-11-29): not "where did the money
    go" (that is the allocation view above) but "where SHOULD the next
    month's dollars go". Three signals, all historical:

    1. PICKS OVER TIME -- tier_daily_log holds each band's pick per day
       (16+ days now), with provider and price. The share of days each
       provider's models win a band is the tank's revealed demand for that
       provider's catalog.
    2. VALUE STABILITY -- each band's trailing median pts-per-dollar at
       its pick prices; bands whose value is rising point at providers
       gaining catalog edge.
    3. SCORED SUPPLY -- the model_provider_catalog rows that have at least
       one benchmark score, grouped by provider: how much of the scored
       universe each account can even sell (a provider with a thin scored
       supply can never win a band, no matter how cheap).

    The recommendation orders the accounts by how often the tank actually
    picks their models, weighted by the value stability of the bands they
    win. Balances are NOT consulted here (the top-up column in the
    allocation view handles prepaid); this is the pricing/quality lens
    only.

    Read-only: tier_daily_log + benchmark scores + provider catalog. A
    short history is fine -- percentages degrade, never fabricate."""
    with _db() as conn:
        pick_rows = conn.execute(
            'SELECT log_date, band, slug, price_per_m, benchmark, score, provider '
            'FROM tier_daily_log WHERE provider IS NOT NULL '
            "AND provider != '' ORDER BY log_date").fetchall()
        catalog = conn.execute(
            'SELECT provider, model_id, price_per_m FROM model_provider_catalog '
            'WHERE price_per_m > 0').fetchall()
    scores = {}
    for row in get_model_benchmark_scores():
        scores.setdefault(row['model_id'], set()).update(
            row['benchmark'] for _ in [0])

    # 1) Picks over time: days-won per provider, plus each provider's
    # current best value (best pts-per-dollar ever picked from it).
    day_band_picks = {}
    for log_date, band, slug, price, benchmark, score, provider in pick_rows:
        # One row per band per day: a same-day refresh overwrote the row,
        # so every (day, band) is exactly one pick.
        day_band_picks[(log_date, band)] = (slug, price, benchmark, score,
                                            provider)
    provider_days = {}
    provider_best = {}
    all_days = set()
    for (_day, _band), (slug, price, benchmark, score, provider) \
            in day_band_picks.items():
        all_days.add(_day)
        provider_days.setdefault(provider, set()).add(_day)
        if price and price > 0 and score:
            value = float(score) / float(price)
            if value > provider_best.get(provider, (0,))[0]:
                provider_best[provider] = (value, slug, benchmark)
    total_days = len(all_days)
    pick_share = {}
    for provider, days in provider_days.items():
        pick_share[provider] = (len(days) / total_days if total_days else 0.0)

    # 3) Scored supply: how much of the scored universe each provider sells.
    scored_ids = set(scores)
    catalog_scored = {}
    for provider, model_id, _price in catalog:
        if model_id in scored_ids:
            catalog_scored.setdefault(provider, set()).add(model_id)
    scored_universe = len(scored_ids)
    supply_share = {}
    for provider in provider_days:
        supply_share[provider] = (
            len(catalog_scored.get(provider, set())) / scored_universe
            if scored_universe else 0.0)

    # 2) Value stability: trailing median pts-per-dollar per band (7-day
    # window from the daily log), aggregated to the provider that won each
    # band's median day.
    band_values = {}
    for (log_date, band), (slug, price, benchmark, score, provider) \
            in day_band_picks.items():
        if price and price > 0 and score:
            band_values.setdefault(band, []).append(
                (log_date, provider, float(score) / float(price)))
    band_median_provider = {}
    for band, entries in band_values.items():
        entries.sort()
        recent = entries[-7:]
        recent_values = sorted(v for _, _, v in recent)
        n = len(recent_values)
        if n == 0:
            continue
        median = recent_values[n // 2] if n % 2 else \
            (recent_values[n // 2 - 1] + recent_values[n // 2]) / 2
        if median <= 0:
            continue
        # The provider nearest the median day's value: the band's value
        # centers where its median-priced pick sits.
        _, median_provider, _ = min(
            recent, key=lambda e: abs(e[2] - median))
        band_median_provider[band] = median_provider

    # Recommendation weight: pick-days share (revealed demand) blended
    # with scored-supply share (future capability of the catalog). Equal
    # halves: history says what IS being used, supply says what COULD be.
    out = []
    for provider in sorted(provider_days,
                           key=lambda p: -pick_share.get(p, 0.0)):
        demand = pick_share.get(provider, 0.0)
        supply = supply_share.get(provider, 0.0)
        weight = (demand + supply) / 2 if demand + supply else 0.0
        best = provider_best.get(provider)
        out.append({
            'provider': provider,
            'daysWon': len(provider_days[provider]),
            'totalDays': total_days,
            'pickShare': round(demand, 3),
            'supplyShare': round(supply, 3),
            'weight': round(weight, 3),
            'bands': sorted(b for b, p in band_median_provider.items()
                            if p == provider),
            'bestValue': ({'slug': best[1], 'benchmark': best[2],
                           'ptsPerDollar': round(best[0], 1)} if best else None),
        })
    return {'rows': out, 'scoredUniverse': scored_universe}


def _funding_price_view():
    """The PRICE readout (operator, 2026-11-29): a pure price-sheet view
    with NO pick history and NO scores -- the complement to
    _funding_invest_view, which bakes quality in through the picks. Where
    INVEST answers 'where does value live', PRICE answers 'what do the
    accounts' catalogs charge' from model_provider_catalog alone.

    Three computed signals, all from price_per_m:

    1. BAND PLACEMENT -- the tank's own brackets from model_bands.json
       price_bands (low <0.5, mid <5, high >=5) bucket each provider's
       catalog: how much cheap supply each account sells, what a uniform
       one-call-per-model tour would cost, and where a band's budget
       could even be spent.
    2. GEO-MEAN PRICE -- the typical exp(price) of a provider's sheet,
       log-averaged so a $200 flagship cannot sway a catalog of $0.20
       workers (an arithmetic mean would read openrouter as pricey on the
       back of its own premium tier).
    3. AFFORDABILITY WEIGHT -- weight = 1 / geo_mean, normalized across
       accounts. Cheaper typical catalog, bigger share. This is the
       percentage the operator can compare against the INVEST weights:
       a provider that PRICE rates far above its INVEST weight is one the
       tank is paying a habit premium NOT to use.

    Read-only: model_provider_catalog + price_bands config. Providers
    with no priced rows are omitted; percentages degrade, never
    fabricate."""
    bands_cfg = MODEL_PRICE_BANDS or {'low': (0, 0.5), 'mid': (0.5, 5),
                                      'high': (5, 50)}
    with _db() as conn:
        catalog = conn.execute(
            'SELECT provider, price_per_m FROM model_provider_catalog '
            'WHERE price_per_m > 0').fetchall()
    if not catalog:
        return {'rows': [], 'totalModels': 0}
    band_names = sorted(bands_cfg, key=lambda b: bands_cfg[b][0])
    by_provider = {}
    for provider, price in catalog:
        by_provider.setdefault(provider, []).append(float(price))
    rows = []
    for provider, prices in by_provider.items():
        low_p = [p for p in prices if p < bands_cfg.get('low', (0, 0.5))[1]]
        mid_p = [p for p in prices
                 if bands_cfg.get('mid', (0.5, 5))[0] <= p < bands_cfg.get(
                     'mid', (0.5, 5))[1]]
        geo = _math.exp(sum(_math.log(p) for p in prices) / len(prices))
        rows.append({
            'provider': provider,
            'models': len(prices),
            'lowModels': len(low_p),
            'midModels': len(mid_p),
            'lowTourCost': round(sum(low_p), 2),
            'geoMean': round(geo, 4),
            'affordability': round(1.0 / geo, 4),
        })
    total_aff = sum(r['affordability'] for r in rows) or 1.0
    for r in rows:
        r['weight'] = round(r['affordability'] / total_aff, 3)
    rows.sort(key=lambda r: -r['weight'])
    return {'rows': rows, 'totalModels': len(catalog),
            'bandOrder': band_names}


def _funding_score_value_view():
    """The VALUE readout (operator, 2026-11-29): allocation by evaluation
    score AND price together -- pts-per-dollar over each provider's whole
    scored catalog, no pick history. The missing third lens: INVEST weights
    what the tank uses, PRICE weights what sheets charge, VALUE weights
    what a provider's models actually deliver per dollar.

    Computation, model_provider_catalog x model_benchmark_scores only:
    for every scored model priced > 0, value = score / price on each of
    its benchmark rows. Per provider: the arithmetic MEAN of those values
    is the weight basis (typical delivery, not one lucky model), the
    single best value is shown alongside, and scoredModels counts the
    distinct models behind it (a mean from one model is thin evidence).

    Known limit, stated rather than hidden: mean pts/$ mixes benchmark
    scales (2552 intelligence pts/$ and 538 MMMU pts/$ are not the same
    currency). The best-value column names the benchmark driving each
    provider's weight so the reader can judge that by hand. Weights
    degrade, never fabricate."""
    with _db() as conn:
        catalog = conn.execute(
            'SELECT provider, model_id, price_per_m FROM model_provider_catalog '
            'WHERE price_per_m > 0').fetchall()
        prices = {mid: float(price) for _, mid, price in catalog}
        provider_of = {mid: provider for provider, mid, _ in catalog}
        score_rows = conn.execute(
            'SELECT model_id, benchmark, score FROM model_benchmark_scores '
            'WHERE score IS NOT NULL AND score > 0').fetchall()
    values = {}
    for model_id, benchmark, score in score_rows:
        price = prices.get(model_id)
        if not price or price <= 0:
            continue
        provider = provider_of.get(model_id)
        if not provider:
            continue
        values.setdefault(provider, []).append(
            (float(score) / price, model_id, benchmark))
    if not values:
        return {'rows': [], 'scoredProviders': 0}
    rows = []
    for provider, entries in values.items():
        vals = [v for v, _, _ in entries]
        best = max(entries)
        scored_models = len({mid for _, mid, _ in entries})
        rows.append({
            'provider': provider,
            'scoredModels': scored_models,
            'valueMean': round(sum(vals) / len(vals), 1),
            'bestValue': ({'slug': best[1], 'benchmark': best[2],
                           'ptsPerDollar': round(best[0], 1)} if best else None),
        })
    total = sum(r['valueMean'] for r in rows) or 1.0
    for r in rows:
        r['weight'] = round(r['valueMean'] / total, 3)
    rows.sort(key=lambda r: -r['weight'])
    return {'rows': rows, 'scoredProviders': len(rows)}


def _weekly_forecast_text(now=None):
    """The digest body: spend forecast, world clock, sessions, dormant
    revenue. Pure read -- ledger, tiers, bank budget view."""
    now = now or _datetime.now(_zoneinfo.ZoneInfo('UTC'))
    lines = []
    stamp = now.astimezone(_zoneinfo.ZoneInfo(FORECAST_TZ)) \
        .strftime('%a %Y-%m-%d %H:%M ET')
    lines.append(f'WEEKLY FORECAST -- {stamp}')
    lines.append('')

    # --- SPEND ------------------------------------------------------------
    lines.append('SPEND')
    try:
        # A fresh/restored DB can yield None state -- a digest section
        # degrades, it never kills the whole report. _bank_budget_view
        # RETURNS the services dict (service -> row).
        services = _bank_budget_view(get_state_from_db() or {}) or {}
        rows = sorted(services.values(),
                      key=lambda r: -(r.get('monthUsed') or 0))
        shown = 0
        for row in rows:
            if shown >= 6:
                break
            month = row.get('monthUsed') or 0
            cap = row.get('cap')
            if not month and not cap:
                continue
            piece = f'  {row.get("service")}: ${month:.2f} this month'
            if cap:
                piece += f' / cap ${cap:.2f}'
            days_left = row.get('daysLeft')
            if days_left is not None:
                piece += f' (cap hit ~{days_left:.0f}d)'
            lines.append(piece)
            shown += 1
    except Exception as e:
        lines.append(f'  budget view unavailable: {e}')
    try:
        ledger = _spend_ledger_read() or {}
        # The shared model-router pool is the binding constraint (operator,
        # 2026-11-13): OpenRouter + Straitly draw from ONE monthly budget,
        # no hard half each. Per-router lines show where it went.
        pool_used = _model_pool_month_used(ledger)
        pool_flag = ' TRIPPED' if _model_pool_cap_exceeded() else ''
        lines.append(f'  model pool: ${pool_used:.2f}/${_model_pool_cap():.2f}{pool_flag}')
        for provider in DIALING_PROVIDERS:
            used = _provider_month_used_for_cap(ledger, provider)
            cap = _provider_spend_cap(provider)
            flag = ' TRIPPED' if _provider_cap_exceeded(provider) else ''
            lines.append(f'  {provider}: ${used:.2f}/${cap:.2f}{flag}')
        # Prepaid balances (operator, 2026-11-13): the caps divide the $50
        # monthly budget across the routers, but Straitly is FUNDED once
        # (~$99 prepaid) -- the digest shows what is actually left on each
        # account, not just the monthly allowance. Omitted when the probe
        # fails: never stale, never fabricated.
        or_credits = _openrouter_account_credits()
        if or_credits:
            lines.append(f"  openrouter credits: ${or_credits['remaining']:.2f} prepaid left")
        st_credits = _straitly_account_credits()
        if st_credits:
            lines.append(f"  straitly credits: ${st_credits['remaining']:.2f} prepaid left")
        jev = _service_month_to_date(ledger, '__jev__')
        lines.append(f'  JEV lane: ${jev:.2f}/${float(JEV_SPEND_CAP_USD or 0):.2f}')
        mpp = _service_month_to_date(ledger, _MPP_LEDGER_KEY)
        state = 'on' if _mpp_enabled() else 'off'
        lines.append(f'  MPP treasury: ${mpp:.2f}/${float(MPP_SPEND_CAP_USD or 0):.2f}'
                     f' ({state})')
    except Exception as e:
        lines.append(f'  lanes unavailable: {e}')
    try:
        ratios = tier_value_ratios()
        moving = {b: r for b, r in ratios.items() if r and abs(r - 1.0) >= 0.1}
        if moving:
            named = ', '.join(f'{b} {r:+.0%}' for b, r in sorted(moving.items()))
            lines.append(f'  tier value vs 7d median: {named}')
        else:
            lines.append('  tier value vs 7d median: stable')
    except Exception:
        pass
    lines.append('')

    # --- FUNDING (month-end allocation) ------------------------------------
    lines.append('FUNDING (next-month allocation: % of the month\'s '
                 'funding to add to each account)')
    try:
        view = _funding_forecast_view(now)
        if not any(r['projection'] > 0 for r in view['providers']):
            lines.append('  no model spend on record yet -- nothing to allocate')
        else:
            for row in sorted(view['providers'],
                              key=lambda r: -(r['projection'] or 0)):
                if not (row['projection'] or row['mtd'] or row['history']):
                    continue
                share = (f"{row['share']*100:.2f}".rstrip('0').rstrip('.')
                         if row['share'] is not None else '?')
                piece = (f"  {row['name']}: {share}% of funding "
                         f"(${row['projection']:.2f}/mo proj, {row['basis']}; "
                         f"mtd ${row['mtd']:.2f}")
                if row['history']:
                    hist = ', '.join(f'{m} ${v:.2f}'
                                     for m, v in sorted(row['history'].items()))
                    piece += f'; history {hist}'
                if row['prepaid'] is not None:
                    piece += f"; prepaid ${row['prepaid']:.2f}"
                    if row['topup'] == 0:
                        piece += ' -> no top-up needed'
                    else:
                        piece += f" -> top-up ${row['topup']:.2f}"
                if row['capped']:
                    piece += ' (CAP TRIPPED)'
                lines.append(piece + ')')
        value = _funding_value_view()
        if value:
            lines.append('  value readout (score per $/M at today\'s prices):')
            for r in value:
                lines.append(
                    f"    {r['band']:7s} {r['slug'][:40]:40s} @{r['provider']:<16s}"
                    f" {r['benchmark']} {r['score']:.1f} / ${r['pricePerM']:.2f}/M"
                    f" = {r['ptsPerDollar']:.0f} pts/$")
    except Exception as e:
        lines.append(f'  funding view unavailable: {e}')
    lines.append('')

    # --- INVEST (where the next month's money SHOULD go) --------------------
    lines.append('INVEST (where value lives across the accounts: '
                 'picks-over-time + scored catalog supply)')
    try:
        inv = _funding_invest_view()
        rows = inv['rows']
        if not rows:
            lines.append('  no tier pick history yet -- nothing to weigh')
        else:
            lines.append(f'  ({inv["scoredUniverse"]} scored models; '
                         'weight = pick-share + supply-share, halves)')
            for row in rows:
                bands = ','.join(row['bands']) or '-'
                best = row['bestValue']
                best_s = (f"best {best['slug'][:28]} {best['benchmark']}"
                          f" {best['ptsPerDollar']:.0f} pts/$"
                          if best else 'best n/a')
                lines.append(
                    f"  {row['provider']:<16s} weight {row['weight']:5.1%} "
                    f"(picked {row['daysWon']}/{row['totalDays']} days "
                    f"= {row['pickShare']:5.1%}, "
                    f"scored supply {row['supplyShare']:5.1%}) "
                    f"bands {bands}; {best_s}")
    except Exception as e:
        lines.append(f'  invest view unavailable: {e}')
    lines.append('')

    # --- PRICE (pure price-sheet view, no picks) ---------------------------
    lines.append('PRICE (what the accounts charge: catalog prices only, '
                 'no picks, no scores)')
    try:
        pv = _funding_price_view()
        rows = pv['rows']
        if not rows:
            lines.append('  no priced catalog rows -- nothing to weigh')
        else:
            lines.append(f'  ({pv["totalModels"]} priced models; '
                         'weight = 1 / geo-mean price, normalized)')
            for row in rows:
                lines.append(
                    f"  {row['provider']:<16s} weight {row['weight']:5.1%} "
                    f"({row['models']:3d} models, geo-mean "
                    f"${row['geoMean']:6.3f}/M; low-band "
                    f"{row['lowModels']:3d} models, one-call tour "
                    f"${row['lowTourCost']:6.2f})")
    except Exception as e:
        lines.append(f'  price view unavailable: {e}')
    lines.append('')

    # --- VALUE (score per dollar over the whole scored catalog) ------------
    lines.append('VALUE (evaluation score AND price: mean pts/$ over each '
                 "provider's scored catalog, no picks)")
    try:
        vv = _funding_score_value_view()
        rows = vv['rows']
        if not rows:
            lines.append('  no scored+priced models -- nothing to weigh')
        else:
            for row in rows:
                best = row['bestValue']
                best_s = (f"best {best['slug'][:28]} {best['benchmark']} "
                          f"{best['ptsPerDollar']:.0f} pts/$"
                          if best else 'best n/a')
                lines.append(
                    f"  {row['provider']:<16s} weight {row['weight']:5.1%} "
                    f"({row['scoredModels']:3d} scored models, mean "
                    f"{row['valueMean']:.0f} pts/$); {best_s}")
    except Exception as e:
        lines.append(f'  value view unavailable: {e}')
    lines.append('')

    # --- WORLD CLOCK ------------------------------------------------------
    view = _awake_view(now)
    lines.append('WORLD CLOCK')
    if view['awakeShare'] is not None:
        lines.append(f"  {view['awakeShare']:.0%} of tracked population awake "
                     f"({view['awakePopM']}M/{view['trackedPopM']}M)")
    by_continent = {}
    for row in view['rows']:
        by_continent.setdefault(row['continent'], []).append(row)
    for continent in ('Americas', 'Europe', 'Africa', 'Asia', 'Oceania'):
        entries = by_continent.get(continent) or []
        if not entries:
            continue
        up = [r for r in entries if r['awake']]
        down = [r for r in entries if not r['awake']]

        def _fmt(group):
            wk = [r for r in group if r['weekend']]
            base = ', '.join(f"{r['country']} {r['local']}" for r in group)
            if wk:
                base += f' (weekend: {", ".join(r["country"] for r in wk)})'
            return base

        lines.append(f'  {continent} AWAKE: {_fmt(up)}' if up
                     else f'  {continent} AWAKE: none')
        lines.append(f'  {continent} asleep: {_fmt(down)}' if down
                     else f'  {continent} asleep: none')
    sessions = _sessions_view(now)
    markets = ', '.join(
        f"{v['name']} {'OPEN' if v['open'] else 'closed'} ({v['local']})"
        for v in sessions['venues'])
    lines.append(f'  Sessions: {markets}; crypto open 24/7')
    lines.append('')

    # --- REVENUE (dormant until an inbound ledger exists) ------------------
    lines.append('REVENUE')
    lines.append('  No inbound ledger yet -- dormant. This section activates '
                 'the moment the tank sells anything (e.g. MPP inbound '
                 'receipts).')
    return '\n'.join(lines)


def _send_weekly_forecast(now=None):
    """Build the digest, push it to Telegram, keep the last one in settings
    so a UI surface can read it later, and log the send. Read-only on the
    simulation; the only writes are the audit trail of the report itself."""
    text = _weekly_forecast_text(now)
    try:
        _set_setting('last_weekly_forecast', text)
    except Exception:
        pass
    sent = 0
    try:
        sent = _telegram_send_text_sync(text) or 0
    except Exception as e:
        print(f'[weekly-forecast] telegram push failed: {e}', flush=True)
    try:
        log_action(None, 'weekly_forecast_sent',
                   {'chars': len(text), 'telegramSent': sent})
    except Exception:
        pass
    print(f'[weekly-forecast] digest built ({len(text)} chars, '
          f'telegram sent to {sent} chat(s))', flush=True)
    return text
