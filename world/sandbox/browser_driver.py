#!/usr/bin/env python3
"""browser_act driver -- the ONLY browser capability an agent can reach from
inside the Work Room sandbox (/api/browser-act). A fixed, deterministic set of
playwright ops; no free-form JS is ever passed through.

This script runs INSIDE the sandbox container (baked at /opt/browser_driver.py),
so all of its network traffic rides the same internal SANDBOX_NETWORK + egress
allowlist proxy that any agent script already rides -- a page it cannot reach
through that proxy is a page it cannot load, full stop. The endpoint gates the
action (Jev) before this even runs; this script only carries out one already-
approved op.

Wire format (one JSON document):
  action:  {"op", "url", "selector", "value", "viewport", "timeoutMs",
            "workDir", "profileDir", "screenshotPath", "maxText"}
  result:  {"ok", "op", "url", "title", "text", "fields", "links",
            "screenshot", "error"}

Sessions persist across calls via `profileDir` (persistent context user data):
cookies/localStorage survive across browser_act calls inside the same sandbox,
so a logged-in session persists exactly like a human's browser profile would.

Exit code is always 0 -- the result JSON carries ok/error. A nonzero exit would
mean the harness itself died, which the endpoint reports as a sandbox failure.
"""
import json
import os
import random
import re
import sys
import time
import traceback
import unicodedata
import urllib.parse

from browser_cf import (  # noqa: E402,F401
    CF_FRAME_URL, CF_MAX_SOLVE_ATTEMPTS, CF_POLL_DEADLINE_S, CF_CLEAR_TIMEOUT_S,
    _cf_mode, _cf_challenge_type, _cf_frame, _cf_cleared, _wait_cf_cleared,
    _cf_wait_idle, _element_box, _click_point, _click_cf_box, _solve_cloudflare,
    _autosolve,
)


OPS = ('goto', 'read', 'fill', 'fill_many', 'login', 'click', 'submit',
       'screenshot', 'captcha_act', 'flow', 'verify')
MAX_TEXT = int(os.environ.get('BROWSER_ACT_MAX_TEXT', '16000'))
MAX_FIELDS = 40
MAX_ELEMENTS = 80   # the numbered interactive-element table (see _element_table)
ELEMENT_NAME_CAP = 60
MAX_LINKS = 40
_DRIVER_FORK = 'playwright'  # set by run(): patchright when its import wins

# Hard read-only backstop for the player-vetted social hosts. The server
# already refuses these ops, but the driver is the last place that sees the
# REAL current page URL (an omitted url must not turn into a bypass).
READ_ONLY_SOCIAL_HOSTS = (
    'facebook.com', 'www.facebook.com', 'm.facebook.com', 'mbasic.facebook.com',
    'instagram.com', 'www.instagram.com',
)


def _is_social_host(host):
    host = (host or '').strip().lower().rstrip('.')
    return any(host == h or host.endswith('.' + h) for h in READ_ONLY_SOCIAL_HOSTS)


def _social_host(url):
    try:
        from urllib.parse import urlparse
        return urlparse(url or '').hostname or ''
    except Exception:
        return ''


def _is_login_path(url):
    try:
        from urllib.parse import urlparse
        path = (urlparse(url or '').path or '/').lower()
    except Exception:
        return False
    return any(marker in path for marker in
               ('/login', '/accounts/login', '/checkpoint', '/challenge'))


def _social_write_guard(op, url):
    if not _is_social_host(_social_host(url)):
        return None
    if op in ('fill', 'fill_many', 'click', 'submit', 'captcha_act'):
        return ('read-only social policy: fill, click, and submit are disabled on '
                'this host; use op=login once on a login page, then only '
                'goto/read/screenshot')
    if op == 'login' and not _is_login_path(url):
        return 'read-only social policy: op=login is allowed only on a login path'
    return None


def _try_click(page, selector, timeout=2500):
    """Click the first matching element only if it is actually visible and
    enabled. Facebook renders a hidden/disabled input[type=submit] alongside
    its real button, so a blind click on the submit selector burns 30s."""
    try:
        loc = page.locator(selector).first
        loc.wait_for(state='visible', timeout=timeout)
        if not loc.is_enabled():
            return False
        loc.click(timeout=timeout)
        return True
    except Exception:
        return False


def _settle(page, ms):
    page.wait_for_timeout(ms)


# --- Numbered element table (pattern from freefall's elements.py) ---------
# Every state read carries a numbered table of the page's interactive
# elements: {n, role, name, value, enabled, rect, path}. `path` is a
# deterministic structural XPath, so the driver can RE-RESOLVE element #N
# without mutating the page (no data attributes an anti-bot script could
# see) and verify its role+name right before acting -- the freefall
# "stale_target" refusal. The endpoint turns op=click/fill element:N into
# selector+elementExpect by looking the entry up in the table it stored
# from the agent's previous result (serve_parts 130 _ELEMENT_TABLES).

# Shared JS: one description function for both the table build and the
# pre-act identity check, so the two can never drift apart.
_TT_DESC_JS = """
(el) => {
  const tag = el.tagName.toLowerCase();
  const type = (el.getAttribute('type') || '').toLowerCase();
  let role = (el.getAttribute('role') || '').toLowerCase();
  if (!role) {
    if (tag === 'a' && el.hasAttribute('href')) role = 'link';
    else if (tag === 'button' || (tag === 'input' && (type === 'submit' || type === 'button'))) role = 'button';
    else if (tag === 'input' && type === 'checkbox') role = 'checkbox';
    else if (tag === 'input' && type === 'radio') role = 'radio';
    else if (tag === 'select') role = 'combobox';
    else if (tag === 'input' && type === 'range') role = 'slider';
    else if (tag === 'textarea' || tag === 'input' || el.isContentEditable) role = 'textbox';
    else if (tag === 'summary') role = 'summary';
    else role = tag;
  }
  const name = (el.getAttribute('aria-label')
    || (el.textContent || '').trim()
    || el.getAttribute('placeholder')
    || el.getAttribute('title')
    || el.getAttribute('alt')
    || '');
  const value = (tag === 'input' && !['submit', 'button', 'checkbox', 'radio', 'file'].includes(type))
    ? (el.value || '') : '';
  return {role: role, name: name, value: value, disabled: !!el.disabled};
}
"""

_TT_PATH_JS = """
(el) => {
  const parts = [];
  let node = el;
  while (node && node.nodeType === 1 && node !== document.documentElement) {
    let idx = 1;
    for (let sib = node.previousElementSibling; sib; sib = sib.previousElementSibling) {
      if (sib.tagName === node.tagName) idx++;
    }
    parts.unshift(node.tagName.toLowerCase() + '[' + idx + ']');
    node = node.parentElement;
  }
  return '/html/' + parts.join('/');
}
"""

_TT_ELEMENT_TABLE_JS = """
/* tt-elements */
() => {
  const desc = %s;
  const path = %s;
  const sel = 'a[href],button,input:not([type=hidden]),textarea,select,'
    + '[role=button],[role=link],[role=checkbox],[role=radio],[role=tab],'
    + '[role=switch],[role=menuitem],[role=combobox],[contenteditable=true],summary';
  const out = [];
  for (const el of document.querySelectorAll(sel)) {
    if (out.length >= %d) break;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) continue;
    const s = getComputedStyle(el);
    if (s.visibility === 'hidden' || s.display === 'none') continue;
    const d = desc(el);
    d.n = out.length + 1;
    d.path = path(el);
    d.rect = [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)];
    out.push(d);
  }
  return out;
}
""" % (_TT_DESC_JS, _TT_PATH_JS, MAX_ELEMENTS)

_TT_IDENTITY_JS = "/* tt-identity */\n(el) => (%s)(el)" % _TT_DESC_JS


def _tt_clean_text(v):
    """One line of printable text, capped (freefall's _clean_text discipline):
    format characters (zero-width space, soft hyphen, direction marks) are
    dropped rather than spaced, so 'Se\\u200bnd' reads as Send and names match
    across table build and pre-act verification."""
    if not isinstance(v, str):
        return None
    if not v.isprintable():
        v = ''.join(c if c.isprintable() or unicodedata.category(c) != 'Cf' else ''
                    for c in v)
    return ' '.join(v.split())[:ELEMENT_NAME_CAP] or None


def _element_table(page):
    """The numbered interactive-element table for the current page. Empty on
    any failure: a broken table must never break the state read."""
    try:
        raw = page.evaluate(_TT_ELEMENT_TABLE_JS) or []
    except Exception:
        return []
    out = []
    if not isinstance(raw, list):
        return []
    for el in raw:
        if not isinstance(el, dict):
            continue
        n = el.get('n')
        path = el.get('path')
        if not isinstance(n, int) or n < 1 or not isinstance(path, str) or not path:
            continue
        entry = {
            'n': n,
            'role': str(el.get('role') or '')[:40],
            'name': _tt_clean_text(el.get('name')) or '',
            'path': path[:500],
            'rect': el.get('rect') if isinstance(el.get('rect'), list) else None,
        }
        value = _tt_clean_text(el.get('value'))
        if value:
            entry['value'] = value
        if el.get('disabled'):
            entry['enabled'] = False
        out.append(entry)
    return out


def _element_identity(page, locator):
    """Role/name of the element a locator currently points at, using the same
    description function the table build used. Empty dict on failure."""
    try:
        raw = locator.evaluate(_TT_IDENTITY_JS)
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    return {'role': str(raw.get('role') or ''), 'name': raw.get('name') or '',
            'value': raw.get('value') or ''}


def _stale_element(page, action):
    """The freefall stale-target refusal for element-addressed ops: re-check
    the element's role+name RIGHT BEFORE acting and refuse when the page has
    changed under the agent. Returns the refusal reason, or None when fresh."""
    expect = action.get('elementExpect')
    selector = action.get('selector') or ''
    if not isinstance(expect, dict) or not selector.startswith('xpath='):
        return None
    loc = page.locator(selector).first
    try:
        loc.wait_for(state='attached', timeout=4000)
    except Exception:
        return 'element is gone from the page (stale target: re-read the page for a fresh table)'
    actual = _element_identity(page, loc)
    exp_role = str(expect.get('role') or '').strip().lower()
    exp_name = _tt_clean_text(expect.get('name')) or ''
    act_role = str(actual.get('role') or '').strip().lower()
    act_name = _tt_clean_text(actual.get('name')) or ''
    if exp_role and act_role != exp_role:
        return (f'stale target: element changed role (expected {exp_role!r}, '
                f'found {act_role or "nothing"}); re-read the page for a fresh table')
    if exp_name and act_name != exp_name:
        return (f'stale target: element changed (expected name {exp_name!r}, '
                f'found {act_name!r}); re-read the page for a fresh table')
    return None


def _clocked_result(page, action, ctx, op, nav_response, clocks, t_run,
                    extra=None, ok=True):
    """The shared result builder: page state + screenshot with the per-op
    clocks attached (the freefall six-clocks idea, adapted to one op = one
    browser run: navMs covers navigation + settle, actMs the op itself,
    stateMs/shotMs the evidence collection)."""
    _t = time.monotonic()
    state = _state(page, action, response=nav_response)
    clocks['stateMs'] = round((time.monotonic() - _t) * 1000, 1)
    _t = time.monotonic()
    shot = _maybe_shot(ctx, page, action)
    clocks['shotMs'] = round((time.monotonic() - _t) * 1000, 1)
    clocks['totalMs'] = round((time.monotonic() - t_run) * 1000, 1)
    out = {'ok': ok, 'op': op, 'clocks': {k: v for k, v in clocks.items()
                                         if v is not None}}
    if extra:
        out.update(extra)
    out['screenshot'] = shot
    out.update(state)
    return out


def _stale_result(page, action, ctx, op, clocks, t_run, reason):
    """A refused element-addressed op: the agent gets the fresh state AND a
    fresh element table in the same round trip, so retrying is one step."""
    return _clocked_result(page, action, ctx, op, None, clocks, t_run,
                           extra={'error': reason, 'staleTarget': True}, ok=False)


def _captcha_state(page):
    """Detect visible CAPTCHA widgets and the text field they guard.

    This never solves anything. It marks candidates with a stable data
    attribute so the endpoint can hand a selector to the broker without
    guessing at site-specific markup.
    """
    try:
        return page.evaluate("""() => {
          const visible = (el) => {
            try {
              const r = el.getBoundingClientRect();
              const s = getComputedStyle(el);
              return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
            } catch (e) { return false; }
          };
          const nodes = Array.from(document.querySelectorAll('iframe,div,img,input,textarea'));
          const out = [];
          let idx = 0;
          for (const el of nodes) {
            const tag = el.tagName.toLowerCase();
            const src = (el.getAttribute('src') || '').toLowerCase();
            const id = (el.id || '').toLowerCase();
            const name = (el.getAttribute('name') || '').toLowerCase();
            const cls = (el.className || '').toString().toLowerCase();
            const ph = (el.getAttribute('placeholder') || '').toLowerCase();
            const aria = (el.getAttribute('aria-label') || '').toLowerCase();
            const text = [src, id, name, cls, ph, aria].join(' ');
            let kind = '';
            if (src.includes('recaptcha') || text.includes('g-recaptcha')) kind = 'recaptcha';
            else if (src.includes('hcaptcha') || text.includes('h-captcha')) kind = 'hcaptcha';
            else if (src.includes('turnstile') || text.includes('cf-turnstile')) kind = 'turnstile';
            else if (src.includes('arkose') || text.includes('funcaptcha')) kind = 'arkose';
            else if (src.includes('friendlycaptcha') || text.includes('frc-captcha') || text.includes('friendly captcha')) kind = 'friendlycaptcha';
            else if (src.includes('awswaf') || text.includes('aws-waf') || text.includes('aws captcha')) kind = 'awswaf';
            else if (text.includes('captcha') || text.includes('verify you are human') || text.includes('security check')) {
              if (tag === 'input' || tag === 'textarea') kind = 'input';
              else if (tag === 'img') kind = 'image';
              else kind = 'container';
            }
            if (!kind || !visible(el)) continue;
            const rect = el.getBoundingClientRect();
            const interactive = ['recaptcha', 'hcaptcha', 'turnstile', 'arkose', 'friendlycaptcha', 'awswaf'].includes(kind);
            if (interactive && (rect.width < 180 || rect.height < 70)) continue;
            if (kind === 'recaptcha' && src.includes('/anchor')) continue;
            const key = 'tt-captcha-' + (idx++);
            el.setAttribute('data-tt-captcha', key);
            out.push({
              kind: kind,
              tag: tag,
              selector: '[data-tt-captcha="' + key + '"]',
              id: id,
              name: name,
              src: src.slice(0, 200),
              text: (el.innerText || '').trim().slice(0, 120),
              rect: {x: rect.x, y: rect.y, width: rect.width, height: rect.height},
            });
          }
          for (const rec of out) {
            if (rec.tag === 'input' || rec.tag === 'textarea') continue;
            const base = document.querySelector(rec.selector);
            if (!base) continue;
            const scope = base.parentElement || document;
            const inp = scope.querySelector('input:not([type=hidden]):not([type=submit]), textarea');
            if (inp && visible(inp)) {
              const key = 'tt-captcha-input-' + (idx++);
              inp.setAttribute('data-tt-captcha-input', key);
              rec.inputSelector = '[data-tt-captcha-input="' + key + '"]';
            }
          }
          return out.slice(0, 5);
        }""") or []
    except Exception:
        return []


def _challenge_state(page):
    """Detect a WAF / bot-challenge interstitial, not just a CAPTCHA widget.

    A Cloudflare "Just a moment", an Akamai "Access Denied" reference block,
    a PerimeterX hold page, a DataDome verify page, or an Imperva/Incapsula
    refusal usually carries NO CAPTCHA form, so `_captcha_state` returns
    empty and the caller would otherwise treat it as a normal short page and
    keep retrying. This only reports what the page says; it never attempts
    to pass the challenge. Callers should stop and surface it.
    """
    try:
        found = page.evaluate("""() => {
          const text = ((document.body && document.body.innerText) || '').toLowerCase();
          const title = (document.title || '').toLowerCase();
          const html = (document.documentElement && document.documentElement.innerHTML || '').toLowerCase();
          const hit = (vendor, marker) => ({vendor: vendor, marker: marker});
          if (html.includes('cf-challenge') || html.includes('challenge-platform')
              || title.includes('just a moment') || title.includes('attention required')
              || text.includes('checking your browser') || text.includes('enable javascript and cookies to continue')
              || text.includes('verify you are human') && html.includes('cloudflare')) {
            return hit('cloudflare', 'challenge platform');
          }
          if (html.includes('incapsula') || html.includes('_incapsula_resource')
              || text.includes('request unsuccessful. incapsula')) {
            return hit('imperva', 'incapsula resource');
          }
          if (html.includes('px-captcha') || html.includes('_pxhd') || text.includes('press & hold')) {
            return hit('perimeterx', 'px-captcha');
          }
          if (html.includes('datadome') || html.includes('geo.captcha-delivery')) {
            return hit('datadome', 'datadome script');
          }
          if (html.includes('awswaf') || text.includes('your request was blocked')) {
            return hit('aws-waf', 'waf token');
          }
          if ((title.includes('access denied') || text.includes('access denied'))
              && (text.includes('reference #') || html.includes('errors.edgesuite.net'))) {
            return hit('akamai', 'reference block');
          }
          if (title.includes('too many requests') || text.includes('too many requests')) {
            return hit('rate-limit', 'too many requests');
          }
          return null;
        }""")
    except Exception:
        return None
    if isinstance(found, dict) and found.get('vendor'):
        return {'vendor': str(found['vendor'])[:40], 'marker': str(found.get('marker') or '')[:80]}
    return None



def _state(page, action, response=None, max_text=None):
    """Page state plus an optional Cloudflare-solve report. A solved challenge
    stops the page being reported as a WAF block and drops the stale widget
    list so the endpoint does not open a relay request for it."""
    solver = _autosolve(page, action)
    if max_text is None:
        max_text = int(action.get('maxText') or MAX_TEXT)
    state = _page_state(page, int(max_text), response=response)
    state['driverFork'] = _DRIVER_FORK
    if solver:
        state['captchaSolver'] = solver
        if solver.get('solved'):
            state['blocked'] = False
            state['challenge'] = None
            state['captchas'] = []
            state['captchaSolved'] = True
    return state


def _data_routes(page):
    """Public JSON/RSS/Atom alternates the page advertises.

    Discovery aid, not a workaround: when a site already exposes a data route,
    calling it is both cheaper and less hostile than driving its DOM.
    """
    try:
        found = page.evaluate("""() => {
          const out = [];
          const push = (type, href, title) => {
            if (!href || out.length >= 10) return;
            if (out.some(r => r.href === href)) return;
            out.push({type: type || '', href: href, title: (title || '').slice(0, 80)});
          };
          for (const l of document.querySelectorAll('link[rel~="alternate"], link[type="application/json"], link[type*="rss"], link[type*="atom"]')) {
            const t = (l.getAttribute('type') || '').toLowerCase();
            if (t.includes('json') || t.includes('rss') || t.includes('atom') || t.includes('xml')) {
              push(t, l.href, l.getAttribute('title'));
            }
          }
          for (const a of document.querySelectorAll('a[href]')) {
            const href = (a.getAttribute('href') || '').toLowerCase();
            if (href.endsWith('.json') || href.endsWith('.rss') || href.endsWith('.atom')) {
              push('', a.href, (a.textContent || '').trim());
            }
          }
          return out;
        }""")
    except Exception:
        return []
    if not isinstance(found, list):
        return []
    return [r for r in found if isinstance(r, dict) and r.get('href')][:10]


def _real_identity(page):
    """Report the browser's actual identity instead of a pinned string.

    The UA is read back from the running browser, so it carries the real
    Chromium build. Locale and timezone are the launch values, which come
    from the host (see _launch) rather than a fixed claim.
    """
    ua = ''
    lang = ''
    tz = ''
    try:
        ua = page.evaluate("navigator.userAgent") or ''
    except Exception:
        ua = ''
    try:
        lang = page.evaluate("navigator.language") or ''
    except Exception:
        lang = ''
    try:
        tz = page.evaluate(
            "Intl.DateTimeFormat().resolvedOptions().timeZone") or ''
    except Exception:
        tz = ''
    headless = os.environ.get('BROWSER_HEADLESS', '0') == '1'
    return {
        'userAgent': str(ua)[:300] if isinstance(ua, str) else '',
        'language': str(lang)[:40] if isinstance(lang, str) else '',
        'timezone': str(tz)[:80] if isinstance(tz, str) else '',
        'headless': headless,
        'userAgentOverridden': bool(os.environ.get('BROWSER_USER_AGENT')),
    }


_LOCALE_RE = re.compile(r'^[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*$')
_TZ_RE = re.compile(r'^[A-Za-z0-9_+\-/]{1,64}$')


def _host_locale():
    """The host's locale as a BCP-47 tag, or '' when the host has none.

    Not a spoof: taking the locale from the environment instead of asserting
    en-US keeps the browser consistent with the machine it runs on.
    """
    for key in ('LC_ALL', 'LC_MESSAGES', 'LANG'):
        raw = (os.environ.get(key) or '').strip()
        if not raw or raw in ('C', 'POSIX'):
            continue
        raw = raw.split('.', 1)[0].split('@', 1)[0]
        tag = raw.replace('_', '-')
        if _LOCALE_RE.match(tag):
            return tag
    return ''


def _host_timezone():
    """The host's IANA timezone, or '' when it cannot be determined."""
    tz = (os.environ.get('TZ') or '').strip().lstrip(':')
    if tz and _TZ_RE.match(tz):
        return tz
    try:
        with open('/etc/timezone', 'r') as f:
            tz = f.read().strip()
        if tz and _TZ_RE.match(tz):
            return tz
    except OSError:
        pass
    try:
        target = os.path.realpath('/etc/localtime')
        if 'zoneinfo/' in target:
            tz = target.split('zoneinfo/', 1)[1]
            if _TZ_RE.match(tz):
                return tz
    except OSError:
        pass
    return ''


def _apply_safari_cookies(ctx, profile_dir):
    """Re-apply the host-side Safari cookie seed to this persistent profile."""
    path = os.path.join(profile_dir, 'safari-cookies.json')
    if not os.path.isfile(path):
        return
    try:
        with open(path) as stream:
            cookies = json.load(stream)
        if isinstance(cookies, list) and cookies:
            ctx.add_cookies(cookies)
    except (OSError, ValueError, TypeError):
        pass


def _page_state(page, max_text, response=None):
    """Snapshot of the live page: url/title, visible text, interactive form
    fields, links. Truncated so a huge page can't blow the sandbox stdout cap.

    `response` is the Playwright response for the navigation that produced
    this page (when there was one). Its status and Retry-After are reported so
    the endpoint can tell a 403/429 block from a rendered page and pace
    itself instead of re-requesting."""
    try:
        url = page.url
    except Exception:
        url = ''
    try:
        title = page.title() or ''
    except Exception:
        title = ''
    text = ''
    try:
        text = page.evaluate('document.body ? document.body.innerText : ""') or ''
    except Exception:
        text = ''
    if not text.strip():
        # Facebook's app shell keeps the visible feed out of body.innerText on
        # some builds even though each post is a real div[role=article]. Read
        # those article nodes instead of falling back to body.textContent,
        # which would dump megabytes of bootstrap scripts.
        try:
            text = page.evaluate(
                "Array.from(document.querySelectorAll('div[role=article]'))"
                ".map(a => a.innerText || '').filter(Boolean).join('\\n\\n')") or ''
        except Exception:
            text = ''
    text = text[:max_text]
    fields = []
    try:
        fields = page.evaluate(
            "Array.from(document.querySelectorAll('input,select,textarea,button,[role=button]')).slice(0, %d).map(el => {"
            "const r = el.getBoundingClientRect(); const s = getComputedStyle(el);"
            "const visible = r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';"
            "return {"
            "tag: el.tagName.toLowerCase(),"
            "type: el.getAttribute('type') || '',"
            "role: el.getAttribute('role') || '',"
            "name: el.getAttribute('name') || '',"
            "id: el.id || '',"
            "placeholder: el.getAttribute('placeholder') || '',"
            "ariaLabel: el.getAttribute('aria-label') || '',"
            "visible: visible,"
            "disabled: !!el.disabled,"
            "text: (el.textContent || '').trim().slice(0, 80),"
            "valueLength: (el.value || '').length,"
            "outer: (el.outerHTML || '').slice(0, 500)"
            "};})" % MAX_FIELDS
        ) or []
    except Exception:
        fields = []
    links = []
    try:
        links = page.evaluate(
            "Array.from(document.querySelectorAll('a[href]')).slice(0, %d)"
            ".map(a => ({text: (a.textContent || '').trim().slice(0, 100), href: a.href}))" % MAX_LINKS
        ) or []
    except Exception:
        links = []
    status = None
    retry_after = None
    if response is not None:
        try:
            status = response.status
        except Exception:
            status = None
        try:
            retry_after = response.headers.get('retry-after')
        except Exception:
            retry_after = None
    challenge = _challenge_state(page)
    return {'url': url, 'title': title[:200], 'text': text, 'fields': fields, 'links': links,
            'elements': _element_table(page),
            'captchas': _captcha_state(page),
            'challenge': challenge,
            'blocked': bool(challenge),
            'status': status,
            'retryAfter': retry_after,
            'dataRoutes': _data_routes(page),
            'identity': _real_identity(page)}


def _launch_cdp(playwright, action):
    """Attach to the already-running session Chromium (BROWSER_CDP_URL).

    Returns (None, page): the endpoint owns the browser, so run() must not
    close the context. This is what lets the player and the agent share one
    page during a takeover."""
    browser = playwright.chromium.connect_over_cdp(
        os.environ['BROWSER_CDP_URL'].strip())
    contexts = list(getattr(browser, 'contexts', []) or [])
    ctx = contexts[0] if contexts else browser.new_context()
    pages = list(getattr(ctx, 'pages', []) or [])
    page = pages[0] if pages else ctx.new_page()
    return None, page


def _launch(playwright, action):
    if (os.environ.get('BROWSER_CDP_URL') or '').strip():
        return _launch_cdp(playwright, action)
    args = ['--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
            '--disable-blink-features=AutomationControlled', '--no-first-run',
            '--no-default-browser-check']
    # The sandbox network is INTERNAL (no route out at all); the ONLY way to
    # the internet is the egress allowlist proxy (see serve.ensure_sandbox_networking
    # + sandbox_proxy.py). Chromium ignores http_proxy/http_proxy env vars by
    # default, so the proxy must be passed explicitly as --proxy-server or the
    # browser has no way out and every goto fails with a network error.
    proxy = os.environ.get('BROWSER_PROXY_URL') or os.environ.get('https_proxy') or os.environ.get('http_proxy') or ''
    if proxy:
        proxy = proxy.replace('https://', 'http://').replace('HTTP://', 'http://')
        if proxy.startswith('http://'):
            args.append(f'--proxy-server={proxy}')
    profile_dir = action.get('profileDir') or '/workspace/.browser-profile'
    viewport = action.get('viewport') or '1280x900'
    try:
        w, h = str(viewport.split('x')[0]), str(viewport.split('x')[1])
        vp = {'width': int(w), 'height': int(h)}
    except Exception:
        vp = {'width': 1280, 'height': 900}
    # Identity is NOT pinned to a made-up string. The browser runs headful
    # under Xvfb by default, so its own UA already names the real Chromium
    # build; passing a frozen "Chrome/131" override only creates a mismatch
    # between the UA and everything else the browser reports. An operator can
    # still pin a UA deliberately with BROWSER_USER_AGENT, and the result's
    # `identity.userAgentOverridden` says so. Locale/timezone come from the
    # host when it has them, otherwise the browser default is used.
    launch_kwargs = {
        'headless': os.environ.get('BROWSER_HEADLESS', '0') == '1',
        'args': args, 'viewport': vp, 'accept_downloads': False,
    }
    pinned_ua = (os.environ.get('BROWSER_USER_AGENT') or '').strip()
    if pinned_ua:
        launch_kwargs['user_agent'] = pinned_ua
    host_locale = _host_locale()
    if host_locale:
        launch_kwargs['locale'] = host_locale
    host_tz = _host_timezone()
    if host_tz:
        launch_kwargs['timezone_id'] = host_tz
    ctx = playwright.chromium.launch_persistent_context(profile_dir, **launch_kwargs)
    _apply_safari_cookies(ctx, profile_dir)
    try:
        ctx.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
    except Exception:
        pass
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    return ctx, page


def _import_driver_fork():
    """Import-time fork selection, shared by the run() fast path above. The
    patchright fork removes stock Playwright's CDP automation tells; its
    chromium build is patched separately, so it lives in its own
    PLAYWRIGHT_BROWSERS_PATH. Any patchright import failure falls back to
    stock playwright at the baked /opt/ms-playwright path; when THAT is
    missing too, the caller's error contract applies (a None entry for
    'playwright.sync_api' in sys.modules means deliberately unavailable)."""
    if sys.modules.get('playwright.sync_api') is None and 'playwright.sync_api' in sys.modules:
        raise RuntimeError('deliberately unavailable (caller preloaded None)')
    try:
        os.environ['PLAYWRIGHT_BROWSERS_PATH'] = '/opt/ms-playwright-patchright'
        from patchright.sync_api import sync_playwright as sync_playwright_fn
        return sync_playwright_fn, 'patchright'
    except Exception:
        pass
    _saved = os.environ.get('PLAYWRIGHT_BROWSERS_PATH')
    os.environ['PLAYWRIGHT_BROWSERS_PATH'] = '/opt/ms-playwright'
    try:
        from playwright.sync_api import sync_playwright as sync_playwright_fn  # noqa: F811
        return sync_playwright_fn, 'playwright'
    except Exception as e:
        if _saved is None:
            os.environ.pop('PLAYWRIGHT_BROWSERS_PATH', None)
        else:
            os.environ['PLAYWRIGHT_BROWSERS_PATH'] = _saved
        raise RuntimeError(
            f'playwright not available in sandbox image: {e}') from e


def run(action):
    op = action.get('op')
    if op not in OPS:
        return {'ok': False, 'op': op, 'error': f'unknown op {op!r}; expected one of {", ".join(OPS)}'}
    # Validate required params BEFORE launching a browser -- a missing arg
    # should fail fast with a clear message, not after a wasted chromium boot.
    if op == 'goto' and not action.get('url'):
        return {'ok': False, 'op': op, 'error': 'goto requires url'}
    if op == 'fill' and not action.get('selector'):
        return {'ok': False, 'op': op, 'error': 'fill requires selector'}
    if op == 'fill_many' and not action.get('fields'):
        return {'ok': False, 'op': op, 'error': 'fill_many requires fields (list of {selector, value})'}
    if op == 'login' and not action.get('fields'):
        return {'ok': False, 'op': op, 'error': 'login requires fields (list of {selector, value})'}
    if op == 'click' and not action.get('selector'):
        return {'ok': False, 'op': op, 'error': 'click requires selector'}
    if op == 'captcha_act':
        clicks = action.get('clicks')
        if clicks is None:
            clicks = []
        if not isinstance(clicks, list) or len(clicks) > 12:
            return {'ok': False, 'op': op,
                    'error': 'captcha_act requires clicks (a list of up to 12 {x, y})'}
        for point in clicks:
            if not isinstance(point, dict):
                return {'ok': False, 'op': op,
                        'error': 'each captcha_act click must be an {x, y} object'}
            try:
                x, y = float(point.get('x')), float(point.get('y'))
            except (TypeError, ValueError):
                return {'ok': False, 'op': op,
                        'error': 'captcha_act click coordinates must be numbers'}
            if not (0 <= x <= 20000 and 0 <= y <= 20000):
                return {'ok': False, 'op': op,
                        'error': 'captcha_act click coordinates are out of range'}
    timeout_ms = int(action.get('timeoutMs') or 30000)
    # Patchright first (2026-11-21): the patched Playwright fork removes the
    # CDP Runtime.enable / console / isolated-world tells stock Playwright
    # leaks. Importing it changes NOTHING else -- every call below is the
    # identical playwright API -- except the browsers dir: patchright's
    # chromium build is patched separately, so it lives in its own
    # PLAYWRIGHT_BROWSERS_PATH. Any import failure falls back to stock
    # playwright at the inherited path, so the sandbox never hard-breaks on
    # a partial install. _DRIVER_FORK is stamped into every _state() result
    # so an operator can see which fork ran.
    global _DRIVER_FORK
    # Fork selection (2026-11-21): patchright first, stock playwright as
    # fallback. A preloaded 'playwright.sync_api' entry in sys.modules wins
    # FIRST -- that is the injection point the integration-test fakes (and
    # any embedder who has already chosen a fork) use. A None entry there
    # means playwright is deliberately unavailable, so the error contract
    # below applies. In production neither module is preloaded, so the
    # import order decides: patchright at its own baked browsers path, stock
    # playwright on any patchright import failure.
    _sync_playwright = None
    _preloaded = sys.modules.get('playwright.sync_api')
    if _preloaded is not None and hasattr(_preloaded, 'sync_playwright'):
        _sync_playwright = _preloaded.sync_playwright
        _DRIVER_FORK = 'playwright'
    if _sync_playwright is None:
        try:
            _sync_playwright, _DRIVER_FORK = _import_driver_fork()
        except Exception as e:
            return {'ok': False, 'op': op,
                    'error': f'playwright not available in sandbox image: {e}'}
    try:
        with _sync_playwright() as p:
            ctx, page = _launch(p, action)
            if ctx is not None:
                ctx._think_tank_driver_fork = _DRIVER_FORK
            try:
                # Every op that carries a url navigates there first. Without
                # this, fill/click/submit/read each open a blank page (the
                # persistent profile restores cookies but not the page itself),
                # so a fill would time out waiting for a selector that was
                # never on screen. goto is the only op that skips this -- it IS
                # the navigation.
                nav_response = None
                clocks = {'navMs': None, 'actMs': None, 'stateMs': None,
                          'shotMs': None, 'elementTableMs': None}
                _t_run = time.monotonic()
                if op == 'login' and action.get('loginEntryUrl'):
                    entry_url = action['loginEntryUrl']
                    entry_parsed = urllib.parse.urlparse(entry_url)
                    target_host = (urllib.parse.urlparse(action.get('url') or '').hostname or '').lower()
                    entry_host = (entry_parsed.hostname or '').lower()
                    social_sibling = (
                        (entry_host == 'facebook.com' or entry_host.endswith('.facebook.com'))
                        and (target_host == 'facebook.com' or target_host.endswith('.facebook.com'))
                    ) or (
                        (entry_host == 'instagram.com' or entry_host.endswith('.instagram.com'))
                        and (target_host == 'instagram.com' or target_host.endswith('.instagram.com'))
                    )
                    same_site = bool(entry_host and target_host and (
                        entry_host == target_host or entry_host.endswith('.' + target_host)
                        or target_host.endswith('.' + entry_host) or social_sibling))
                    if (entry_parsed.scheme not in ('http', 'https') or not same_site
                            or entry_parsed.username or entry_parsed.password):
                        return {'ok': False, 'op': op, 'url': action.get('url'),
                                'error': 'loginEntryUrl must be http(s) on the same site as url'}
                    # Arrive the way a person does: open the site root, move
                    # the pointer, click its Log in link, then fill the form.
                    # This gives the request a real referer and navigation
                    # chain instead of a cold direct hit on /login.
                    nav_response = page.goto(action['loginEntryUrl'], timeout=timeout_ms,
                                             wait_until='domcontentloaded')
                    _settle(page, 2500)
                    page.mouse.move(160 + random.randint(0, 260),
                                    180 + random.randint(0, 160))
                    page.wait_for_timeout(250 + random.randint(0, 400))
                    try:
                        link = page.get_by_role('link', name=re.compile('log in', re.I)).first
                        link.wait_for(state='visible', timeout=8000)
                        box = link.bounding_box()
                        if box:
                            page.mouse.move(box['x'] + box['width'] / 2,
                                            box['y'] + box['height'] / 2)
                            page.wait_for_timeout(200 + random.randint(0, 300))
                        link.click(timeout=8000)
                    except Exception:
                        pass
                    _settle(page, 2500)
                    if not _is_login_path(page.url):
                        nav_response = page.goto(action.get('url'), timeout=timeout_ms,
                                                 wait_until='domcontentloaded')
                        _settle(page, 2500)
                elif op != 'goto' and op != 'captcha_act' and action.get('url'):
                    nav_response = page.goto(action.get('url'), timeout=timeout_ms,
                                             wait_until='domcontentloaded')
                    _settle(page, 2500)
                social_error = _social_write_guard(op, page.url)
                if social_error:
                    return {'ok': False, 'op': op, 'url': page.url,
                            'error': social_error,
                            'socialReadOnly': True}
                if op == 'goto':
                    _t = time.monotonic()
                    nav_response = page.goto(action.get('url'), timeout=timeout_ms,
                                             wait_until='domcontentloaded')
                    _settle(page, 2500)
                    clocks['navMs'] = round((time.monotonic() - _t) * 1000, 1)
                    return _clocked_result(page, action, ctx, op, nav_response,
                                           clocks, _t_run)
                if op == 'read':
                    return _clocked_result(page, action, ctx, op, nav_response,
                                           clocks, _t_run)
                if op == 'verify':
                    # Read-only: the endpoint runs the bounded expectation
                    # check against the returned state on the decisions
                    # model; the driver only collects the evidence.
                    return _clocked_result(page, action, ctx, op, nav_response,
                                           clocks, _t_run)
                if op == 'fill':
                    stale = _stale_element(page, action)
                    if stale:
                        return _stale_result(page, action, ctx, op, clocks, _t_run, stale)
                    _t = time.monotonic()
                    page.fill(action.get('selector'), action.get('value') or '', timeout=timeout_ms)
                    _settle(page, 500)
                    clocks['actMs'] = round((time.monotonic() - _t) * 1000, 1)
                    return _clocked_result(page, action, ctx, op, nav_response,
                                           clocks, _t_run)
                if op == 'fill_many':
                    fields = action.get('fields', [])
                    stale = None
                    for f in fields:
                        stale = _stale_element(page, {**action, 'selector': f['selector'],
                                                      'elementExpect': f.get('elementExpect')})
                        if stale:
                            break
                    if stale:
                        return _stale_result(page, action, ctx, op, clocks, _t_run, stale)
                    _t = time.monotonic()
                    for f in fields:
                        page.locator(f['selector']).first.wait_for(state='visible', timeout=timeout_ms)
                        page.fill(f['selector'], f.get('value') or '', timeout=timeout_ms)
                    _settle(page, 500)
                    clocks['actMs'] = round((time.monotonic() - _t) * 1000, 1)
                    return _clocked_result(page, action, ctx, op, nav_response,
                                           clocks, _t_run)
                if op == 'login':
                    fields = action.get('fields', [])
                    filled_lengths = []
                    # Some sites keep the password form behind a toggle/tab
                    # (ideabrowser.com: "Sign in with Password" opens the
                    # email+password inputs; the default tab is a magic-link
                    # form whose email input stays hidden). One op per run
                    # means the login op itself must open that form first,
                    # else the first field never becomes visible.
                    pre_click = str(action.get('preClickSelector') or '').strip()
                    if pre_click:
                        try:
                            page.click(pre_click, timeout=timeout_ms)
                            _settle(page, 2500)
                        except Exception:
                            pass
                    # Small, human-looking pointer and scroll activity before
                    # touching the form. A cold programmatic fill at 0ms is a
                    # strong automation signal even in a headful browser.
                    page.mouse.move(220 + random.randint(0, 240),
                                    220 + random.randint(0, 180))
                    page.wait_for_timeout(250 + random.randint(0, 350))
                    page.mouse.wheel(0, random.randint(70, 180))
                    page.wait_for_timeout(300 + random.randint(0, 450))
                    for f in fields:
                        loc = page.locator(f['selector']).first
                        try:
                            loc.wait_for(state='visible', timeout=min(timeout_ms, 8000))
                        except Exception:
                            # Duplicate markup: the same placeholder often
                            # exists in a hidden alt form (ideabrowser keeps
                            # a magic-link twin of the email input). Prefer
                            # the visible instance before giving up.
                            loc = page.locator(f['selector']).locator('visible=true').first
                            loc.wait_for(state='visible', timeout=timeout_ms)
                        # Type real key events, not just set .value: Facebook's
                        # login form is React-controlled and its submit control
                        # stays inert when the synthetic input event is skipped.
                        try:
                            loc.click(timeout=timeout_ms)
                            loc.fill('', timeout=timeout_ms)
                            loc.press_sequentially(f.get('value') or '',
                                                   delay=35 + random.randint(0, 45),
                                                   timeout=timeout_ms)
                        except Exception:
                            loc.fill(f.get('value') or '', timeout=timeout_ms)
                        page.wait_for_timeout(180 + random.randint(0, 320))
                        try:
                            filled_lengths.append(len(loc.input_value()))
                        except Exception:
                            filled_lengths.append(-1)
                    # Blur the password field to fire validation, then pause.
                    try:
                        page.keyboard.press('Tab')
                    except Exception:
                        pass
                    _settle(page, 800 + random.randint(0, 700))
                    before = page.url
                    submit_used = ''
                    # Press Enter in the last filled field (usually password).
                    # This targets the form even when the visible submit button
                    # is a div/role=button and a hidden input[type=submit] exists.
                    if fields:
                        try:
                            page.locator(fields[-1]['selector']).first.press('Enter', timeout=5000)
                            submit_used = 'enter'
                        except Exception:
                            page.keyboard.press('Enter')
                            submit_used = 'enter-global'
                    _settle(page, 3000)
                    if page.url == before:
                        # Prefer the accessible submit control. Facebook's real
                        # button is often a div[role=button] named "Log in",
                        # while input[type=submit] is hidden/disabled.
                        try:
                            page.get_by_role('button', name=re.compile('log in', re.I)).first.click(timeout=8000)
                            submit_used = 'role:button:log-in'
                            _settle(page, 3000)
                        except Exception:
                            candidates = [action.get('submitSelector'),
                                          'form button[type=submit]', 'form [role=button]',
                                          'form input[type=submit]',
                                          'button[type=submit]', 'div[role=button]:has-text("Log in")',
                                          'input[type=submit]']
                            for sel in candidates:
                                if sel and _try_click(page, sel):
                                    submit_used = sel
                                    _settle(page, 3000)
                                    break
                    if page.url == before:
                        # Last resort: submit the real form, not a visual
                        # wrapper. Facebook's visible "Log in" is a
                        # div[role=button] that may not trigger onSubmit.
                        try:
                            submitted = page.evaluate(
                                """() => {
                                    const f = document.querySelector('form');
                                    if (!f) return false;
                                    if (f.requestSubmit) { f.requestSubmit(); }
                                    else { f.submit(); }
                                    return true;
                                }""")
                            if submitted:
                                submit_used = (submit_used + '+form-submit').strip('+')
                                _settle(page, 4000)
                        except Exception:
                            pass
                    state = _state(page, action)
                    return {'ok': True, 'op': op, 'submitUsed': submit_used,
                            'filledFieldLengths': filled_lengths,
                            'urlAfterSubmit': page.url,
                            'screenshot': _maybe_shot(ctx, page, action), **state}
                if op == 'click':
                    stale = _stale_element(page, action)
                    if stale:
                        return _stale_result(page, action, ctx, op, clocks, _t_run, stale)
                    _t = time.monotonic()
                    page.click(action.get('selector'), timeout=timeout_ms)
                    _settle(page, 2500)
                    clocks['actMs'] = round((time.monotonic() - _t) * 1000, 1)
                    return _clocked_result(page, action, ctx, op, nav_response,
                                           clocks, _t_run)
                if op == 'flow':
                    # Federated OAuth dances (2026-11-19): a bounded sequence
                    # of selector clicks inside ONE browser session, because
                    # an act is one browser run and a redirect dance cannot
                    # survive between acts. Each step waits for the network
                    # to settle; `optional` steps skip instead of failing
                    # (the consent screen may or may not appear). Gated
                    # server-side: only ever reachable with a session grant.
                    steps = action.get('flow') or []
                    if not isinstance(steps, list) or not (1 <= len(steps) <= 5):
                        return {'ok': False, 'op': op,
                                'error': 'flow requires 1..5 steps of {selector, optional?}'}
                    visited = []
                    for idx, step in enumerate(steps):
                        if not isinstance(step, dict) or not str(step.get('selector') or '').strip():
                            return {'ok': False, 'op': op,
                                    'error': f'flow step {idx} needs a selector'}
                        sel = str(step.get('selector'))
                        optional = bool(step.get('optional'))
                        try:
                            page.click(sel, timeout=timeout_ms if not optional else 6000)
                            _settle(page, 2500)
                            visited.append({'step': idx, 'clicked': True,
                                            'url': page.url[:400]})
                        except Exception as exc:
                            if optional:
                                visited.append({'step': idx, 'clicked': False,
                                                'skipped': str(exc)[:120]})
                                continue
                            return {'ok': False, 'op': op, 'error': f'flow step {idx} failed: {exc}'[:300],
                                    'visited': visited}
                    state = _state(page, action)
                    return {'ok': True, 'op': op, 'visited': visited,
                            'screenshot': _maybe_shot(ctx, page, action), **state}
                if op == 'submit':
                    stale = _stale_element(page, action)
                    if stale:
                        return _stale_result(page, action, ctx, op, clocks, _t_run, stale)
                    _t = time.monotonic()
                    selector = action.get('selector') or ''
                    try:
                        if selector:
                            page.click(selector, timeout=timeout_ms)
                        else:
                            page.locator('button[type=submit], input[type=submit]').first.click(timeout=timeout_ms)
                    except Exception:
                        page.keyboard.press('Enter')
                    _settle(page, 3000)
                    clocks['actMs'] = round((time.monotonic() - _t) * 1000, 1)
                    return _clocked_result(page, action, ctx, op, nav_response,
                                           clocks, _t_run)
                if op == 'captcha_act':
                    clicks = action.get('clicks') or []
                    for point in clicks:
                        _click_point(page, float(point['x']), float(point['y']))
                        page.wait_for_timeout(random.randint(180, 420))
                    text = str(action.get('text') or '')
                    input_selector = str(action.get('inputSelector') or '')
                    if text and input_selector:
                        page.fill(input_selector, text, timeout=timeout_ms)
                        _settle(page, 300)
                    submit_selector = str(action.get('submitSelector') or '')
                    if submit_selector and action.get('submit', True):
                        _try_click(page, submit_selector, timeout=5000)
                    elif text:
                        try:
                            page.keyboard.press('Enter')
                        except Exception:
                            pass
                    _settle(page, int(action.get('waitMs') or 1500))
                    state = _state(page, action, max_text=MAX_TEXT)
                    return {'ok': True, 'op': op, 'screenshot': _maybe_shot(ctx, page, action),
                            'clicksSent': len(clicks), **state}
                if op == 'screenshot':
                    return {'ok': True, 'op': op, 'screenshot': _maybe_shot(ctx, page, action),
                            **_state(page, action, max_text=0)}
                return {'ok': False, 'op': op, 'error': f'unhandled op {op!r}'}  # pragma: no cover
            except Exception as e:
                # A selector timeout on a CAPTCHA page must still return the
                # page state, or the endpoint cannot see the challenge and
                # relay it to the owner.
                state = {}
                try:
                    state = _state(page, action)
                except Exception:
                    pass
                return {'ok': False, 'op': op, 'error': f'{type(e).__name__}: {e}',
                        'trace': traceback.format_exc(limit=4)[-1200:], **state}
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass
    except Exception as e:
        tb = traceback.format_exc(limit=4)
        return {'ok': False, 'op': op, 'error': f'{type(e).__name__}: {e}', 'trace': tb[-1200:]}


def _maybe_shot(ctx, page, action):
    path = action.get('screenshotPath')
    if not path:
        return None
    try:
        page.screenshot(path=path)
        return os.path.basename(path)
    except Exception as e:
        return f'__screenshot_failed__: {e}'


def main(argv):
    action = {}
    try:
        if len(argv) > 1 and argv[1]:
            with open(argv[1], 'r') as f:
                action = json.load(f)
        else:
            action = json.loads(sys.stdin.read())
    except Exception:
        action = {}
    result = run(action or {})
    sys.stdout.write(json.dumps(result))
    # Also persist to the result file (if one was given) so the endpoint can
    # read the full result back from the mounted /workspace instead of relying
    # on stdout alone -- stdout can be truncated by the sandbox capture cap.
    result_path = (action or {}).get('resultPath')
    if result_path:
        try:
            with open(result_path, 'w') as f:
                json.dump(result, f)
        except Exception:
            pass
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
