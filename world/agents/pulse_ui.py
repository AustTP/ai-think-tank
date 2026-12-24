"""Player-facing Ops page: pulse desk and team work board."""

PULSE_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Tank Ops</title>
<style>
:root{--bg:#0b0f14;--panel:#121922;--line:#223042;--text:#d7e2ef;--muted:#7f93a8;--accent:#57d1c9;--warn:#f2b84b;--bad:#ff7b72;--good:#76d275}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.4 ui-monospace,SFMono-Regular,Menlo,monospace}
header{display:flex;align-items:center;gap:14px;padding:14px 20px;border-bottom:1px solid var(--line);position:sticky;top:0;background:rgba(11,15,20,.94);backdrop-filter:blur(6px);z-index:5}
h1{font-size:16px;letter-spacing:.14em;margin:0;color:var(--accent);font-weight:600}
.sub{color:var(--muted);font-size:12px}
header .spacer{flex:1}
button,a.btn{background:#16222f;color:var(--text);border:1px solid var(--line);border-radius:6px;padding:7px 11px;font:inherit;text-decoration:none;cursor:pointer}
button:hover,a.btn:hover{border-color:var(--accent)}
main{padding:18px 20px 40px;max-width:1400px;margin:0 auto}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:16px}
section{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:14px}
h2{font-size:12px;letter-spacing:.12em;color:var(--muted);margin:0 0 10px;text-transform:uppercase}
pre{white-space:pre-wrap;background:#0c131b;border:1px solid var(--line);border-radius:6px;padding:10px;color:var(--text);font-size:12px;margin:0 0 12px;max-height:220px;overflow:auto}
.card{border:1px solid var(--line);border-radius:6px;padding:10px;margin:0 0 8px;background:#0e1620}
.card .top{display:flex;gap:8px;align-items:baseline;justify-content:space-between}
.card .title{font-weight:600;overflow:hidden;text-overflow:ellipsis}
.badge{font-size:11px;border:1px solid var(--line);border-radius:99px;padding:2px 7px;color:var(--muted);white-space:nowrap}
.badge.open{color:var(--accent);border-color:#2b5a58}
.badge.done{color:var(--good);border-color:#2f5a35}
.badge.bad{color:var(--bad);border-color:#5a2f2f}
.meta{color:var(--muted);font-size:12px;margin-top:4px;display:flex;gap:12px;flex-wrap:wrap}
.grouptoggle{display:inline-flex;align-items:center;gap:6px;color:var(--muted);font-size:12px}
.grouptoggle button{padding:5px 9px;font-size:12px}
.grouptoggle button.on{color:var(--accent);border-color:#2b5a58}
.group{margin:0 0 16px}
.group-h{display:flex;gap:10px;align-items:baseline;margin:0 0 8px}
.group-h b{font-size:12px;letter-spacing:.12em;color:var(--muted);text-transform:uppercase}
.event{border-left:2px solid var(--line);padding:4px 0 4px 8px;margin:0 0 6px;color:var(--muted);font-size:12px}
.event b{color:var(--text)}
.trace{border-left:2px solid var(--line);padding:6px 0 6px 10px;margin:0 0 8px}
.trace .top{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}
.trace .kind{font-size:11px;border:1px solid var(--line);border-radius:99px;padding:1px 6px;color:var(--muted);text-transform:uppercase;letter-spacing:.06em}
.trace .kind.action{color:var(--accent);border-color:#2b5a58}
.trace .kind.thought{color:var(--warn);border-color:#5a4a2f}
.trace .kind.decision{color:var(--good);border-color:#2f5a35}
.trace .summary{color:var(--muted);font-size:12px;white-space:pre-wrap;margin-top:3px}
.trace .detail{color:var(--muted);font-size:11px;white-space:pre-wrap;margin-top:3px;max-height:120px;overflow:auto}
.empty{color:var(--muted);font-size:12px}
.err{color:var(--bad)}
footer{color:var(--muted);font-size:11px;margin-top:18px}
.syncdot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-left:2px}
.syncdot.green{background:#76d275;box-shadow:0 0 5px #76d275}
.syncdot.amber{background:#f2b84b;box-shadow:0 0 5px #f2b84b}
.syncdot.red{background:#ff7b72;box-shadow:0 0 6px #ff7b72}
.roster-row{display:flex;align-items:center;gap:8px;padding:6px 8px;border:1px solid var(--line);border-radius:6px;margin:0 0 6px;background:#0e1620;cursor:pointer}
.roster-row:hover{border-color:var(--accent)}
.roster-row img{width:28px;height:28px;border-radius:6px;background:#0c131b;flex:0 0 28px}
.roster-nopic{width:28px;height:28px;border-radius:6px;flex:0 0 28px;background:#16222f;display:flex;align-items:center;justify-content:center;color:var(--muted);font-size:12px}
.roster-row .ri{flex:1;min-width:0}
.roster-row .ri .n{font-weight:600;display:flex;gap:6px;align-items:baseline}
.roster-row .ri .r{color:var(--muted);font-size:11px}
.roster-row .ri .m{color:var(--muted);font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.roster-row.busy .n{color:var(--warn)}
.roster-chip{display:inline-block;width:8px;height:8px;border-radius:50%;flex:0 0 8px}
.roster-drawer{border:1px solid var(--accent);border-radius:8px;padding:12px;margin:10px 0;background:#0e1620}
.roster-drawer .hd{display:flex;gap:10px;align-items:center;margin-bottom:8px}
.roster-drawer img.big{width:96px;height:96px;border-radius:8px;background:#0c131b}
.roster-drawer .big-nopic{width:96px;height:96px;border-radius:8px;background:#16222f;display:flex;align-items:center;justify-content:center;font-size:28px;color:var(--muted)}
.roster-drawer .m{color:var(--muted);font-size:12px;margin-top:6px}
.roster-drawer .cols{display:flex;gap:14px}
.roster-drawer .cols>div{flex:1;min-width:0}
</style></head><body>
<header>
  <h1>TANK OPS</h1><span class="sub">pulse desk / team work board</span>
  <span class="spacer"></span>
  <button id="refresh">Refresh</button>
  <a class="btn" href="/">World</a>
</header>
<main>
  <div id="error" class="err"></div>
  <div class="grid">
    <section>
      <h2>Pulse brief</h2>
      <pre id="brief">Loading...</pre>
      <h2>Watches</h2>
      <div id="watches" class="empty">Loading...</div>
      <h2>Recent events</h2>
      <div id="events" class="empty">Loading...</div>
    </section>
    <section>
      <h2>Failure surface</h2>
      <div class="meta" style="margin-bottom:10px">what the village scan sees, windowed by freshness (24h)</div>
      <div id="failsurf" class="empty">Loading...</div>
    </section>
    <section>
      <h2>Work board</h2>
      <div class="meta" style="margin-bottom:10px">
        <span class="grouptoggle">Group by:
          <button id="groupTeam" class="on" data-group="team">Team</button>
          <button id="groupProject" data-group="project">Project</button>
        </span>
        <select id="boardTeam" style="min-width:140px;background:#0c131b;color:inherit;border:1px solid var(--line);border-radius:6px;padding:6px 8px;font:inherit"></select>
        <input id="boardProject" placeholder="project" autocomplete="off"
               style="flex:1;min-width:120px;background:#0c131b;color:inherit;border:1px solid var(--line);border-radius:6px;padding:6px 8px;font:inherit">
      </div>
      <div id="board" class="empty">Loading...</div>
    </section>
    <section>
      <h2>Agent roster</h2>
      <div class="meta" style="margin-bottom:10px">
        <select id="rosterTeam" style="min-width:140px;background:#0c131b;color:inherit;border:1px solid var(--line);border-radius:6px;padding:6px 8px;font:inherit"></select>
        <input id="rosterSearch" placeholder="search" autocomplete="off"
               style="flex:1;min-width:120px;background:#0c131b;color:inherit;border:1px solid var(--line);border-radius:6px;padding:6px 8px;font:inherit">
      </div>
      <div id="roster" class="empty">Loading...</div>
    </section>
    <section>
      <h2>Browser sessions</h2>
      <div class="meta" style="margin-bottom:10px">
        <input id="sessAgent" placeholder="agent id" autocomplete="off"
               style="flex:1;min-width:120px;background:#0c131b;color:inherit;border:1px solid var(--line);border-radius:6px;padding:6px 8px;font:inherit">
        <button id="sessStart">Start session</button>
      </div>
      <div id="sessions" class="empty">Loading...</div>
      <div class="meta" style="margin-top:10px">Takeover opens the live browser in a new tab. Hand back before the agent continues.</div>
    </section>
  </div>
  <section style="margin-top:16px">
    <h2>Agent traces</h2>
    <div class="meta" style="margin-bottom:10px">
      <select id="traceAgent" style="min-width:240px;background:#0c131b;color:inherit;border:1px solid var(--line);border-radius:6px;padding:6px 8px;font:inherit"></select>
      <button id="traceRefresh">Load trace</button>
      <label style="color:var(--muted)"><input id="traceAuto" type="checkbox" checked> auto</label>
    </div>
    <div id="traceMeta" class="meta"></div>
    <div id="traces" class="empty">Loading agents...</div>
  </section>
  <footer id="stamp"></footer>
</main>
<script>
const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; };
function card(top, title, meta, badgeText, badgeClass) {
  const c = el('div','card');
  const t = el('div','top'); t.appendChild(el('div','title',title));
  if (badgeText) t.appendChild(el('span','badge '+(badgeClass||''),badgeText));
  c.appendChild(t);
  if (meta) c.appendChild(el('div','meta',meta));
  return c;
}
function renderPulse(data) {
  $('brief').textContent = data.brief || 'No brief.';
  const w = $('watches'); w.textContent = '';
  if (!data.watches || !data.watches.length) { w.className='empty'; w.textContent='No watches yet. Ask an agent to create one with pulse_watch.'; }
  else {
    w.className='';
    data.watches.forEach(x => {
      const age = x.lastSeenTs ? Math.max(0, Math.round((Date.now()-x.lastSeenTs)/60000))+'m ago' : 'no events yet';
      w.appendChild(card(null, x.label, 'source '+x.source+(x.match ? ' / match "'+x.match+'"' : '')+' / '+age, 'watch', 'open'));
    });
  }
  const e = $('events'); e.textContent = '';
  if (!data.events || !data.events.length) { e.className='empty'; e.textContent='No matched events yet.'; }
  else {
    e.className='';
    data.events.slice(0,40).forEach(x => {
      const row = el('div','event');
      row.appendChild(el('b',null,x.label+' '));
      row.appendChild(document.createTextNode(x.summary+'  '));
      row.appendChild(el('span',null,new Date(x.ts).toLocaleString()));
      e.appendChild(row);
    });
  }
}
let boardTasks = [];
let boardMode = 'team';
let boardTeam = '';
let boardProject = '';
function boardCard(t) {
  const meta = [t.teamId && ('team '+t.teamId), t.assignedTo && ('owner '+t.assignedTo), t.projectLabel && ('project '+t.projectLabel), 'budget $'+(t.budgetUsd||0), 'spent $'+(t.spentUsd||0)].filter(Boolean).join(' / ');
  const c = card(null, t.title, meta, t.status, t.status === 'done' ? 'done' : 'open');
  if (t.reportPath) c.appendChild(el('div','meta', 'report '+t.reportPath+(t.artifactExists ? ' (on disk)' : ' (missing)')));
  return c;
}
function boardGroups(tasks, mode, teamFilter, projectFilter) {
  const proj = (projectFilter || '').trim().toLowerCase();
  const rows = (tasks || []).filter(t => {
    if (teamFilter && (t.teamId || '') !== teamFilter) return false;
    if (proj) {
      const label = (t.projectLabel || '').toLowerCase();
      const title = (t.title || '').toLowerCase();
      if (label.indexOf(proj) < 0 && title.indexOf(proj) < 0) return false;
    }
    return true;
  });
  const order = [];
  const byKey = {};
  rows.forEach(t => {
    const key = mode === 'team' ? (t.teamId || '') : (t.projectLabel || '');
    if (!(key in byKey)) {
      byKey[key] = {key: key, label: mode === 'team' ? (key || 'Unassigned') : (key || '(no project)'), open: 0, done: 0, latest: 0, tasks: []};
      order.push(byKey[key]);
    }
    const g = byKey[key];
    const st = t.status || '';
    if (st === 'done') g.done += 1;
    else if (st !== 'cancelled' && st !== 'abandoned') g.open += 1;
    const ts = t.updatedAt || 0;
    if (ts > g.latest) g.latest = ts;
    g.tasks.push(t);
  });
  order.sort((a, b) => {
    const au = mode === 'team' && a.key === '';
    const bu = mode === 'team' && b.key === '';
    if (au !== bu) return au ? 1 : -1;
    return b.latest - a.latest;
  });
  return order;
}
function renderBoardSections() {
  const b = $('board'); b.textContent = '';
  if (!boardTasks.length) { b.className='empty'; b.textContent='No cards.'; return; }
  const groups = boardGroups(boardTasks, boardMode, boardTeam, boardProject);
  if (!groups.length) { b.className='empty'; b.textContent='No cards match the filters.'; return; }
  b.className='';
  groups.forEach(g => {
    const sec = el('div', 'group');
    sec.setAttribute('data-group', boardMode);
    sec.setAttribute('data-key', g.key || (boardMode === 'team' ? 'unassigned' : 'none'));
    const head = el('div', 'group-h');
    head.appendChild(el('b', null, g.label));
    head.appendChild(el('span', 'badge', g.open + ' open / ' + g.done + ' done'));
    // Team-rollup extras (Meta Factory steal, 2026-11-23): live spend counter
    // and a sync dot. Green = pipeline healthy; amber = blocked cards;
    // red = a repair loop stopped on this team inside 24h.
    if (boardMode === 'team' && boardTeamStats[g.key || 'unassigned']) {
      const s = boardTeamStats[g.key || 'unassigned'];
      const dot = el('span', 'syncdot ' + (s.sync || 'green'), '');
      dot.title = 'sync ' + (s.sync || 'green') + ' (' + (s.blocked || 0) + ' blocked)';
      head.appendChild(dot);
      head.appendChild(el('span', 'badge', 'open-spend $' + (s.spendOpenUsd || 0).toFixed(4) + ' / total $' + (s.spendTotalUsd || 0).toFixed(4)));
    }
    sec.appendChild(head);
    g.tasks.forEach(t => sec.appendChild(boardCard(t)));
    b.appendChild(sec);
  });
}
let boardTeamStats = {};
let rosterRows = [];
let openAgent = null;
const ORIENTATIONS = ['front', 'left', 'right', 'back'];
async function loadRoster() {
  try {
    const data = await getJSON('/api/team-roster');
    rosterRows = data.agents || [];
    renderRosterFilters();
    renderRoster();
  } catch (e) { $('roster').className='empty'; $('roster').textContent = e.message; }
}
function renderRosterFilters() {
  const sel = $('rosterTeam');
  const keep = sel.value;
  const teams = [];
  rosterRows.forEach(r => { if (r.teamId && teams.indexOf(r.teamId) < 0) teams.push(r.teamId); });
  teams.sort();
  sel.textContent = '';
  const all = el('option', null, 'All teams'); all.value = ''; sel.appendChild(all);
  teams.forEach(t => { const o = el('option', null, t); o.value = t; sel.appendChild(o); });
  if (keep && teams.indexOf(keep) >= 0) sel.value = keep;
}
function rosterVisual(r, big) {
  const wrap = el('div', big ? 'big-nopic' : 'roster-nopic');
  wrap.textContent = (r.name || '?').slice(0, 1).toUpperCase();
  if (!r.hasAvatar) return wrap;
  const img = el('img');
  img.src = '/api/avatar/' + encodeURIComponent(r.id) + '/front.png';
  img.alt = r.name || r.id;
  return img;
}
function renderRoster() {
  const box = $('roster');
  box.className = '';
  box.textContent = '';
  if (openAgent) {
    const a = rosterRows.find(r => r.id === openAgent);
    if (a) box.appendChild(agentDrawer(a));
  }
  const teamF = $('rosterTeam').value;
  const q = ($('rosterSearch').value || '').trim().toLowerCase();
  const rows = rosterRows.filter(r => {
    if (teamF && r.teamId !== teamF) return false;
    if (q && (r.name + ' ' + r.role + ' ' + r.mission + ' ' + r.id).toLowerCase().indexOf(q) < 0) return false;
    return true;
  });
  if (!rows.length) { const d = el('div','empty','No agents match.'); d.style.marginTop='8px'; box.appendChild(d); return; }
  const frag = document.createDocumentFragment();
  rows.forEach(r => {
    const row = el('div', 'roster-row' + (r.busy ? ' busy' : ''));
    row.appendChild(rosterVisual(r, false));
    if (r.color) { const c = el('span', 'roster-chip'); c.style.background = r.color; row.appendChild(c); }
    const ri = el('div', 'ri');
    const n = el('div', 'n');
    n.appendChild(el('span', null, r.name || r.id));
    n.appendChild(el('span', 'r', r.role || ''));
    ri.appendChild(n);
    if (r.mission) ri.appendChild(el('div', 'm', r.mission));
    row.appendChild(ri);
    row.onclick = () => { openAgent = (openAgent === r.id) ? null : r.id; renderRoster(); };
    frag.appendChild(row);
  });
  box.appendChild(frag);
}
function agentDrawer(a) {
  const d = el('div', 'roster-drawer');
  const hd = el('div', 'hd');
  hd.appendChild(rosterVisual(a, true));
  const hi = el('div');
  hi.appendChild(el('div', 'n', a.name || a.id));
  hi.appendChild(el('div', 'r', (a.role || '') + (a.teamId ? ' / team ' + a.teamId : '') + (a.busy ? ' / busy' : ' / idle')));
  hd.appendChild(hi);
  d.appendChild(hd);
  const av = el('div', 'meta', 'Avatar: ' + (a.hasAvatar ? 'generated' : 'none yet (generate_agent_avatar tools exist)'));
  d.appendChild(av);
  if (a.mission) {
    const m = el('div', 'm', a.mission);
    d.appendChild(m);
  }
  const notes = el('div', 'meta');
  const link = el('a', 'btn', 'Open trace');
  link.href = '#';
  link.onclick = (ev) => {
    ev.preventDefault();
    const sel = $('traceAgent');
    const keep = traceAgentId;
    loadAgents().then(() => {
      if (keep) sel.value = keep;
      sel.value = a.id; loadTrace();
      window.scrollTo({top: document.body.scrollHeight, behavior: 'smooth'});
    });
  };
  notes.appendChild(link);
  d.appendChild(notes);
  return d;
}
function renderBoard(data) {
  boardTasks = data.tasks || [];
  boardTeamStats = {};
  (data.teams || []).forEach(x => { boardTeamStats[x.teamId] = x; });
  const teams = [];
  boardTasks.forEach(t => { const id = t.teamId || ''; if (id && teams.indexOf(id) < 0) teams.push(id); });
  teams.sort();
  const sel = $('boardTeam');
  const keep = boardTeam;
  sel.textContent = '';
  const all = el('option', null, 'All teams'); all.value = ''; sel.appendChild(all);
  teams.forEach(id => { const o = el('option', null, id); o.value = id; sel.appendChild(o); });
  if (keep && teams.indexOf(keep) >= 0) sel.value = keep; else { sel.value = ''; boardTeam = ''; }
  renderBoardSections();
}
async function getJSON(url) {
  const r = await fetch(url, {credentials:'same-origin'});
  if (r.status === 401) throw new Error('Session expired. Sign in at /.');
  if (!r.ok) throw new Error('Request failed: '+r.status);
  return r.json();
}
async function postJSON(url, body) {
  const r = await fetch(url, {method:'POST', credentials:'same-origin',
    headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
  let data = {};
  try { data = await r.json(); } catch (e) {}
  if (!r.ok) throw new Error(data.error || ('Request failed: '+r.status));
  return data;
}
function sessRow(s) {
  const c = el('div','card');
  const t = el('div','top');
  t.appendChild(el('div','title', s.agentId));
  const badge = s.takeover ? 'takeover' : s.status;
  t.appendChild(el('span','badge '+(s.takeover ? 'bad' : (s.status === 'running' ? 'done' : '')), badge));
  c.appendChild(t);
  const age = Math.max(0, Math.round((Date.now()-(s.lastUsed||s.startedAt))/60000));
  c.appendChild(el('div','meta', 'idle '+age+'m / port '+s.port));
  const row = el('div','meta');
  const mk = (label, fn, cls) => { const b = el('button', cls, label); b.onclick = fn; row.appendChild(b); };
  mk('Take over', async () => {
    try {
      await postJSON('/api/browser-session/takeover', {agentId:s.agentId});
      window.open('/api/browser-session/view?token='+encodeURIComponent(s.token), '_blank');
      loadSessions();
    } catch(e) { alert(e.message); }
  });
  if (s.takeover) mk('Hand back', async () => { try { await postJSON('/api/browser-session/handback', {agentId:s.agentId}); loadSessions(); } catch(e) { alert(e.message); } });
  mk('Stop', async () => { try { await postJSON('/api/browser-session/stop', {agentId:s.agentId}); loadSessions(); } catch(e) { alert(e.message); } });
  c.appendChild(row);
  return c;
}
async function loadSessions() {
  const box = $('sessions');
  try {
    const data = await getJSON('/api/browser-session/list');
    box.textContent = '';
    if (!data.sessions || !data.sessions.length) { box.className='empty'; box.textContent='No sessions.'; return; }
    box.className='';
    data.sessions.forEach(s => box.appendChild(sessRow(s)));
  } catch (e) { box.className='empty'; box.textContent = e.message; }
}
let traceAgentId = '';
let traceTimer = null;
function traceRow(x) {
  const row = el('div','trace');
  const top = el('div','top');
  top.appendChild(el('span','kind '+(x.kind||''), x.kind||'event'));
  top.appendChild(el('b',null,x.action||x.tool||'event'));
  if (x.tool) top.appendChild(el('span','badge',x.tool));
  if (x.confidence !== undefined && x.confidence !== null) top.appendChild(el('span','badge','conf '+x.confidence));
  top.appendChild(el('span','badge', new Date(x.ts*1000).toLocaleString()));
  row.appendChild(top);
  if (x.taskId) row.appendChild(el('div','meta','task '+x.taskId));
  if (x.summary) row.appendChild(el('div','summary',x.summary));
  if (x.text && x.text !== x.summary) row.appendChild(el('div','detail',x.text));
  else if (x.details) row.appendChild(el('div','detail', typeof x.details === 'string' ? x.details : JSON.stringify(x.details)));
  return row;
}
async function loadAgents() {
  const select = $('traceAgent');
  try {
    const data = await getJSON('/api/ops/agents');
    const agents = data.agents || [];
    const keep = traceAgentId || select.value || (agents[0] && agents[0].id) || '';
    select.textContent = '';
    agents.forEach(a => {
      const opt = el('option', null, a.id+' / '+a.role+(a.busy ? ' / busy' : ''));
      opt.value = a.id;
      select.appendChild(opt);
    });
    if (keep && agents.some(a => a.id === keep)) select.value = keep;
    traceAgentId = select.value;
    if (!agents.length) { $('traces').className='empty'; $('traces').textContent='No agents.'; }
  } catch (e) { $('traces').className='empty'; $('traces').textContent = e.message; }
}
async function loadTrace() {
  const id = ($('traceAgent').value || '').trim();
  if (!id) return;
  traceAgentId = id;
  const box = $('traces');
  try {
    const data = await getJSON('/api/ops/agents/'+encodeURIComponent(id)+'/trace?limit=150');
    box.textContent = '';
    const events = data.events || [];
    $('traceMeta').textContent = id+' / '+events.length+' events / newest first';
    if (!events.length) { box.className='empty'; box.textContent='No trace yet.'; return; }
    box.className='';
    events.forEach(x => box.appendChild(traceRow(x)));
  } catch (e) { box.className='empty'; box.textContent = e.message; }
}
async function loadFailSurface() {
  const box = $('failsurf');
  box.textContent = '';
  try {
    const d = await getJSON('/api/ops/failures?hours=24');
    let any = (d.executeBlocks && d.executeBlocks.length) ||
              d.classifierUnavailable || d.failedActions ||
              (d.healthAlerts && d.healthAlerts.length);
    if (!any) { box.className='empty'; box.textContent = 'Surface is clean over 12h — that is a real result.'; return; }
    box.className='';
    const head = el('div','meta');
    head.appendChild(el('span','badge','failed actions: '+(d.failedActions||0)));
    head.appendChild(el('span','badge','classifier unavailable: '+(d.classifierUnavailable||0)));
    box.appendChild(head);
    (d.executeBlocks||[]).forEach(b => {
      const row = el('div','event');
      row.appendChild(el('b',null,'x'+b.count));
      row.appendChild(el('div','detail',b.pattern));
      box.appendChild(row);
    });
    (d.healthAlerts||[]).forEach(a => {
      const row = el('div','event');
      row.appendChild(el('b',null,(a.severity||'?')+' · '+(a.category||'?')+' · '+a.ageHours+'h ago'));
      row.appendChild(el('div','detail',String(a.message||'').slice(0,220)));
      box.appendChild(row);
    });
  } catch (e) {
    box.className='empty';
    box.textContent = (e && e.message) ? e.message : 'failure surface unavailable';
  }
}
async function refresh() {
  $('error').textContent='';
  try {
    const [p, b] = await Promise.all([
      getJSON('/api/pulse/overview'),
      getJSON('/api/project-board?status=all&limit=60')
    ]);
    renderPulse(p); renderBoard(b);
    $('stamp').textContent = 'Updated '+new Date().toLocaleString();
  } catch (e) { $('error').textContent = e.message; }
  await loadSessions();
  await loadAgents();
  await loadRoster();
  await loadTrace();
  await loadFailSurface();
}
$('sessStart').addEventListener('click', async () => {
  const agentId = ($('sessAgent').value || '').trim();
  if (!agentId) { $('sessAgent').focus(); return; }
  try {
    await postJSON('/api/browser-session/start', {agentId});
    $('sessAgent').value=''; loadSessions();
  } catch (e) { alert(e.message); }
});
function setBoardMode(mode) {
  boardMode = mode;
  $('groupTeam').classList.toggle('on', mode === 'team');
  $('groupProject').classList.toggle('on', mode === 'project');
  renderBoardSections();
}
$('groupTeam').addEventListener('click', () => setBoardMode('team'));
$('groupProject').addEventListener('click', () => setBoardMode('project'));
$('boardTeam').addEventListener('change', () => { boardTeam = $('boardTeam').value; renderBoardSections(); });
$('boardProject').addEventListener('input', () => { boardProject = $('boardProject').value; renderBoardSections(); });
$('refresh').addEventListener('click', refresh);
$('traceRefresh').addEventListener('click', loadTrace);
$('traceAgent').addEventListener('change', loadTrace);
$('traceAuto').addEventListener('change', () => {
  if (traceTimer) { clearInterval(traceTimer); traceTimer = null; }
  if ($('traceAuto').checked) traceTimer = setInterval(loadTrace, 10000);
});
$('rosterTeam').addEventListener('change', renderRoster);
$('rosterSearch').addEventListener('input', renderRoster);
refresh();
setInterval(refresh, 30000);
traceTimer = setInterval(loadTrace, 10000);
</script>
</body></html>"""
