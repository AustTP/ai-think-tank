"""Secrets never enter the transcript (OpenBot discipline, 2026-12-01).

The durable trails -- action_log details, the decision tape's prompt/raw,
confirmation proposals' stored args -- must record THAT a secret was present
and how long it was, never what it said. `redact()` replaces every
secret-shaped match with ``[REDACTED:TYPE:lenN]`` (N = the original value's
character count); `redact_deep()` walks a JSON-shaped object and redacts every
string leaf. Pure stdlib, no I/O, safe to call on the hot path.

The pattern set is the migrated memory-write filter (agents/memory.py kept
its own `[REDACTED:TYPE]` shape for persisted memory) plus the tank's own
marketplace key prefixes (MartLLM ull_, Deeprelay deeprelay_live_, Nous
sk-nous-) and PEM private-key blocks. Redaction is fail-closed at the call
sites: a redaction error drops the value, it never leaks through.
"""
import re

SECRET_PATTERNS = (
    # Marketplace / provider key prefixes first -- most specific wins over
    # the generic bearer/api-key labels that would otherwise consume them.
    ('MARTLLM_KEY', re.compile(r"\bull_[A-Za-z0-9]{20,}\b")),
    ('DEEPRELAY_KEY', re.compile(r"\bdeeprelay_live_[A-Za-z0-9]{16,}\b")),
    ('NOUS_KEY', re.compile(r"\bsk-nous-[A-Za-z0-9]{16,}\b")),
    ('JWT', re.compile(r"eyJ[a-zA-Z0-9_-]+\.eyJ[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+")),
    ('GIT_TOKEN', re.compile(r"\b(ghp_|gho_|ghu_|ghs_|ghr_|glpat-)[a-zA-Z0-9_]{20,}\b")),
    ('AWS_KEY', re.compile(r"\b(AKIA|ASIA)[A-Z0-9]{12,20}\b")),
    ('DAPI_TOKEN', re.compile(r"\bdapi[a-f0-9]{32,}\b", re.IGNORECASE)),
    # Labeled credential statements before the bare-token catch-alls: a
    # labeled form reports its LABEL (the memory filter's historical shape);
    # a bare key with no label falls through to its token-shape pattern.
    ('PASSWORD_STATEMENT', re.compile(
        r"\b(my\s+)?password\s*(is|was|:)\s*[\"']?[\w@#$%^&*!]+[\"']?", re.IGNORECASE)),
    ('API_KEY', re.compile(
        r"\b(api[\s_-]?key|apikey|api[\s_-]?token)\s*(:|=|is)\s+[\"']?[a-zA-Z0-9_\-]{16,}[\"']?",
        re.IGNORECASE)),
    ('BEARER_TOKEN', re.compile(r"\bbearer\s+[a-zA-Z0-9_\-\.]+", re.IGNORECASE)),
    ('SECRET', re.compile(
        r"\b(secret|credential|private[_-]?key)\s*(:|=|is)\s*[\"']?[^\s\"']{8,}[\"']?",
        re.IGNORECASE)),
    ('CONN_STRING', re.compile(r"(password|pwd|passwd)\s*=\s*[^\s;]+", re.IGNORECASE)),
    ('SK_KEY', re.compile(
        r"\bsk-(?:or-v1|proj|ant|live|test|svcacct)-[A-Za-z0-9_\-]{16,}\b")),
    ('PRIVATE_KEY_BLOCK', re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----")),
)


def redact(text, with_length=True):
    """Scrub secret-shaped values from one string. Each match becomes
    ``[REDACTED:TYPE]`` or ``[REDACTED:TYPE:lenN]`` -- the length records how
    big the secret was, never its content. Non-string input passes through
    unchanged."""
    if not isinstance(text, str):
        return text
    out = text
    for name, pattern in SECRET_PATTERNS:
        def _sub(match, _name=name):
            n = len(match.group(0))
            return f'[REDACTED:{_name}:len{n}]' if with_length else f'[REDACTED:{_name}]'
        out = pattern.sub(_sub, out)
    return out


def redact_deep(obj, with_length=True):
    """Redact every string leaf of a JSON-shaped object in place (dicts/lists
    are rebuilt; keys are untouched). Returns the redacted structure."""
    if isinstance(obj, str):
        return redact(obj, with_length)
    if isinstance(obj, dict):
        return {k: redact_deep(v, with_length) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        rebuilt = [redact_deep(v, with_length) for v in obj]
        return type(obj)(rebuilt) if isinstance(obj, tuple) else rebuilt
    return obj
