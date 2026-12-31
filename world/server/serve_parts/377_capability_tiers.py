# ---------------------------------------------------------------------------
# The capability wall (operator, 2026-12-30). New lanes (finance, personal
# operations, real-world coordination) must run inside a declared trust
# tier, and nothing runs the operator has not named. The ladder is
# read -> prepare -> execute; tier 3 (real sends, real orders, real
# messages) is never reachable by agents in v1 -- promoting a capability
# is an operator env edit, not an agent decision. The repo-work two-rung
# approval is the template for how that changes later.
_CAPABILITY_TIER_ORDER = ('read', 'prepare', 'execute')


def _capability_config():
    """TANK_CAPABILITIES env JSON: {"name": "tier"} or
    {"name": {"tier": ..., "note": ...}}. Malformed input yields {} (fail
    closed: an unparseable config disables everything, never the reverse).
    """
    raw = (_load_env().get('TANK_CAPABILITIES') or '').strip()
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    out = {}
    for name, spec in (data or {}).items():
        name = str(name).strip()
        if not name:
            continue
        tier = spec.get('tier') if isinstance(spec, dict) else spec
        tier = str(tier or '').strip().lower()
        if tier not in _CAPABILITY_TIER_ORDER:
            continue
        entry = {'tier': tier}
        if isinstance(spec, dict) and isinstance(spec.get('note'), str):
            entry['note'] = spec['note'][:200]
        out[name] = entry
    return out


def _capability_tier(name):
    """The configured tier for a capability, or None when it is not
    enabled at all (the default for every unnamed capability)."""
    entry = _capability_config().get(str(name or '').strip())
    if not entry:
        return None
    return entry['tier']


def _capability_allowed(name, required):
    """True only when the capability is enabled AND its configured tier
    covers the requested one (read < prepare < execute)."""
    configured = _capability_tier(name)
    if not configured or not required:
        return False
    required = str(required).strip().lower()
    if required not in _CAPABILITY_TIER_ORDER:
        return False
    return (_CAPABILITY_TIER_ORDER.index(configured)
            >= _CAPABILITY_TIER_ORDER.index(required))


@app.get('/api/capabilities')
async def capabilities_list(request: Request):
    """Read-only view of the capability wall (operator-gated). Agents can
    read this surface to know what they may attempt; only the operator's
    env changes it."""
    authed, _actor = _operator_gate(request)
    if not authed:
        return JSONResponse({'error': 'Unauthorized'}, status_code=401)
    return JSONResponse({'ok': True, 'capabilities': _capability_config(),
                         'tiers': list(_CAPABILITY_TIER_ORDER),
                         'note': 'configured via TANK_CAPABILITIES env '
                                 'only; unnamed capabilities are disabled'})