

# Supervisor desk tools: delegate, backlog directives, read-only DB/state
# queries, schedules, and budget grants. Split out of
# 070_is_latency_sensitive.py to keep every part under 1,000 lines (all parts
# are exec-ed into one namespace in filename order, so this changes nothing
# at runtime).

import re

DELEGATE_BUDGET_CAP_USD = 0.50
DELEGATE_MAX_OPEN = 3


def _delegate_approved_tools(state, parent_task_id, explicit):
    """Commit-tier approvals for a delegation card: the tools the delegating
    card itself already carries, unioned with any named in the delegate call
    (explicit names first, then inherited, deduped).

    Fix 2026-12-02 (live task-37663): the 2026-11-30 task-36993 fix carried
    only the EXPLICITLY named scope, but the delegate tool's approvedTools
    argument is optional and the model usually leaves it empty -- so the
    delegated conversation lost every commit-tier grant the delegator's own
    card held (`local_file` refused in the delegate conversation although the
    director's card carried it; the report's conclusions rested on weaker
    evidence than the scope demanded). The delegator's card is the authority
    chain here: whatever the player/backlog request granted it flows to the
    scoped check it spawns. allowCommit and the code/review pipeline trust
    are NOT inherited: they belong to the delegating conversation, not the
    delegate.
    """
    if isinstance(explicit, str):
        explicit = [explicit]
    merged = []
    seen = set()
    for t in list(explicit or []):
        t = str(t).strip() if isinstance(t, str) else t
        if t and t not in seen:
            seen.add(t)
            merged.append(t)
    parent = (state.get('tasks') or {}).get(parent_task_id) \
        if parent_task_id else None
    for t in ((parent or {}).get('approvedTools') or []):
        t = str(t).strip() if isinstance(t, str) else t
        if t and t not in seen:
            seen.add(t)
            merged.append(t)
    return merged


def supervisor_delegate(agent_id, title, instructions, task_type='spike',
                        assignee=None, budget_usd=0.10, return_contract='', team=None,
                        parent_task_id=None, approved_tools=None):
    """Queue one scoped investigation for a worker on the caller's own team,
    with a written return contract. The delegation is async (a card): the
    supervisor reads the result on a later turn. Bounded to three open
    delegations and a small budget."""
    state = get_state_from_db() or {}
    if not _is_director_or_admin(state, agent_id):
        return False, {'error': 'only a director or the chief of staff may delegate'}
    is_admin = _is_admin(state, agent_id)
    wanted = str(team or '').strip()
    team_row = supervisor_team_for(state, agent_id)
    if wanted:
        team_row = next((t for t in (state.get('teams') or [])
                         if t.get('id') == wanted or t.get('directorId') == wanted), None)
    if not team_row:
        if is_admin:
            return False, {'error': 'the chief of staff must name a team to delegate to'}
        return False, {'error': 'you do not supervise a team'}
    title = (str(title or '')).strip()
    instructions = (str(instructions or '')).strip()
    if len(title) < 6 or len(instructions) < 12:
        return False, {'error': 'a title and instructions are required'}
    task_type = (task_type or 'spike').strip().lower()
    if not work_types.allowed(task_type, 'directive_allowed'):
        return False, {'error': 'taskType must be spike, research, or code'}
    team_id = (team_row or {}).get('id')
    members = list((team_row or {}).get('members') or [])
    if not assignee:
        try:
            import sim as _sim
            assignee = _sim.on_call_agent(state, team_id, None, int(time.time() * 1000))
        except Exception:
            assignee = members[0] if members else None
    if members and assignee not in members:
        return False, {'error': 'the assignee must be on your team'}
    try:
        budget = float(budget_usd)
    except (TypeError, ValueError):
        return False, {'error': 'budgetUsd must be a number'}
    if not (0 < budget <= DELEGATE_BUDGET_CAP_USD):
        return False, {'error': f'budgetUsd must be between 0 and {DELEGATE_BUDGET_CAP_USD:.2f}'}
    open_count = 0
    for item in (state.get('workQueue') or []):
        if item.get('teamId') == team_id and str(item.get('title') or '').startswith('[DELEGATE]'):
            open_count += 1
    for task in (state.get('tasks') or {}).values():
        if (task.get('teamId') == team_id and str(task.get('title') or '').startswith('[DELEGATE]')
                and task.get('status') not in ('done', 'cancelled', 'abandoned')):
            open_count += 1
    if open_count >= DELEGATE_MAX_OPEN:
        return False, {'error': f'you already have {open_count} open delegations; finish or cancel one first'}
    import sim as _sim
    contract = (str(return_contract or '')).strip() or (
        'Return: what you checked, what you found, the evidence, and the one next action.')
    approved = _delegate_approved_tools(state, parent_task_id, approved_tools)
    _sim.queue_work(state, [{
        'title': f'[DELEGATE] {title}'[:140],
        'room': 'observatory' if task_type == 'research' else 'pressoffice',
        'taskType': task_type,
        'assignedTo': assignee,
        'teamId': team_id,
        'delegatedBy': agent_id,
        'parentTaskId': parent_task_id or None,
        'priority': 'high',
        'budgetUsd': budget,
        'sizeEstimate': 'S',
        'instructions': (f'Delegated by your supervisor ({agent_id}). Scope: {instructions} '
                         f'Return contract: {contract}'),
        # A delegation carries the grants it needs onto the card: the tool
        # loop reads approvedTools, not free-text instructions (live
        # 2026-11-30: task-36993 named local_file /tanklib and was denied).
        # Since 2026-12-02 this is the delegating card's own grants PLUS the
        # explicitly named scope (_delegate_approved_tools) -- the optional
        # tool argument is usually left empty, and an unnamed scope still
        # deserved the authority its delegator already held (task-37663).
        'approvedTools': approved,
    }])
    save_state_to_db(state)
    log_action(agent_id, 'supervisor_delegate',
               {'title': title, 'assignee': assignee, 'taskType': task_type,
                'budgetUsd': budget, 'returnContract': contract[:300],
                'approvedTools': approved}, authorized=True)
    return True, {'ok': True, 'title': title, 'assignee': assignee,
                  'taskType': task_type, 'budgetUsd': budget,
                  'parentTaskId': parent_task_id or None}


def supervisor_backlog_directive(agent_id, team, title, reason,
                                 task_type='task', feature=None, deliverable=None):
    """Chief of staff only: instruct one team's director to put an immediate
    task in that team's backlog. Files a JIRA-style issue (the existing
    backlogRequests intake), marks the request HIGH priority so the groomed
    card is picked first, kicks the team's refinement so it is due on the very
    next pass, and mails the director the issue key. The director/scrum master
    still owns the accept/reject decision; this is a directive to act now, not
    a bypass of refinement."""
    state = _state_begin()
    try:
        if not state:
            return False, {'error': 'state unavailable'}
        if not _is_admin(state, agent_id):
            return False, {'error': 'only the chief of staff may direct the backlog'}
        wanted = str(team or '').strip()
        team_row = next((t for t in (state.get('teams') or [])
                         if t.get('id') == wanted or t.get('directorId') == wanted), None)
        if not team_row:
            return False, {'error': 'name a real team id or its director'}
        title = str(title or '').strip()
        reason = str(reason or '').strip()
        if len(title) < 6 or len(reason) < 12:
            return False, {'error': 'a title and a concrete reason are required'}
        issue_type = str(task_type or 'task').strip().lower()
        if not work_types.allowed(issue_type, 'issue_allowed'):
            return False, {'error': 'taskType must be task, story, spike, or bug'}
        import sim as _sim
        team_id = team_row.get('id')
        issue = _sim.file_issue(
            state, team_id, issue_type, title,
            str(feature or 'chief-of-staff directive').strip(),
            reporter_id=agent_id,
            description=f'CHIEF OF STAFF DIRECTIVE (address immediately): {reason}',
            title=title,
            deliverable=deliverable)
        if not issue:
            return False, {'error': 'could not file the backlog issue'}
        req = next((r for r in (state.get('backlogRequests') or [])
                    if r.get('issueKey') == issue.get('key')), None)
        if req:
            req['priority'] = _sim.WORK_PRIORITY['high']
            req['origin'] = 'chief_of_staff'
            req['directiveBy'] = agent_id
            req['reason'] = ('CHIEF OF STAFF DIRECTIVE, address immediately: '
                             + reason)
        director_id = team_row.get('directorId') or team_row.get('id')
        director = (state.get('agents') or {}).get(director_id)
        if director is not None:
            _sim._append_mailbox(director, {
                'kind': 'chief_directive',
                'about': issue.get('key'),
                'title': f"Chief of staff directive: {title}",
                'text': (f'The chief of staff ({agent_id}) filed {issue.get("key")} '
                         f'for your team and wants it addressed immediately. '
                         f'Reason: {reason}'),
                'createdAt': int(time.time() * 1000),
            })
        save_state_to_db(state)
        log_action(agent_id, 'chief_backlog_directive', {
            'team': team_id, 'director': director_id,
            'issueKey': issue.get('key'), 'title': title[:120],
            'taskType': issue_type, 'deliverable': issue.get('deliverable'),
            'priority': 'high', 'reason': reason[:400],
        }, authorized=True)
        return True, {
            'ok': True, 'issueKey': issue.get('key'), 'team': team_id,
            'director': director_id, 'taskType': issue_type,
            'priority': 'high', 'refinementKicked': True,
        }
    finally:
        _state_abort()


DB_RECORDS_MAX_ROWS = 200
DB_RECORDS_MAX_CELL_CHARS = 4000
DB_RECORDS_DENY_TABLES = frozenset({
    'agent_keys', 'api_services', 'capability_handles', 'external_credentials',
    'temp_access_grants', 'jev_grants', 'sublow_grants', 'tank_account_grants',
    'tank_accounts', 'sessions', 'sms_messages', 'sms_read_grants',
    'kv_state', 'schema_migrations', 'sqlite_sequence',
})
DB_RECORDS_WHERE_OPS = frozenset({'=', '!=', '<', '<=', '>', '>=', 'LIKE'})


def _db_records_cell(value):
    if isinstance(value, str) and len(value) > DB_RECORDS_MAX_CELL_CHARS:
        return value[:DB_RECORDS_MAX_CELL_CHARS] + '…[truncated]'
    if isinstance(value, bytes):
        return f'<{len(value)} bytes>'
    return value


def _db_records_quote(name):
    return '"' + str(name).replace('"', '""') + '"'


def _db_records_columns(conn, table):
    rows = conn.execute(f'PRAGMA table_info({_db_records_quote(table)})').fetchall()
    return [{'name': row[1], 'type': row[2], 'notNull': bool(row[3]),
             'default': row[4], 'primaryKey': bool(row[5])} for row in rows]


def _db_records_table(conn, table):
    name = str(table or '').strip()
    if not name:
        raise ValueError('table is required')
    if name in DB_RECORDS_DENY_TABLES:
        raise ValueError('that table is not exposed to agents')
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,)).fetchone()
    if not row:
        raise ValueError('unknown table')
    return row[0]


def _db_records_where(conn, table, raw):
    columns = {c['name'] for c in _db_records_columns(conn, table)}
    items = []
    if isinstance(raw, dict):
        items = [(str(k), '=', v, None) for k, v in raw.items()]
    elif isinstance(raw, list):
        for entry in raw:
            if not isinstance(entry, dict):
                raise ValueError('where entries must be objects')
            if entry.get('jsonField'):
                # Tooling gap G1 (2026-12-29 auditor pass 13): task grades,
                # status and room live INSIDE the blob JSON, so plain column
                # filters could not check Classes 1/3. A {jsonField, op,
                # value} entry filters on blob->>'field' (PG jsonb cast) /
                # json_extract (SQLite).
                items.append(('__json__:' + str(entry.get('jsonField')),
                              str(entry.get('op') or '=').upper(),
                              entry.get('value'), None))
            else:
                items.append((str(entry.get('column') or ''),
                              str(entry.get('op') or '=').upper(),
                              entry.get('value'),
                              entry.get('cast')))
    elif raw:
        raise ValueError('where must be an object or a list')
    clauses = []
    params = []
    is_pg = False
    try:
        import db_backend as _dbm
        is_pg = _dbm.is_postgres()
    except Exception:
        is_pg = False
    for column, op, value, cast in items:
        if column.startswith('__json__:'):
            if 'blob' not in columns:
                raise ValueError(f'{table!r} has no blob column; jsonField '
                                 'filters only apply to JSON-blob tables')
            field = column[len('__json__:'):]
            if not re.fullmatch(r'[A-Za-z0-9_.-]+', field):
                raise ValueError(f'bad jsonField {field!r}')
            if op not in DB_RECORDS_WHERE_OPS:
                raise ValueError(f'unsupported operator {op!r}')
            # F1 (auditor pass 14): PG's ->> yields TEXT, so binding a raw
            # int/float made PG raise 'operator does not exist: text =
            # integer'. Bind numeric operands through a numeric cast, booleans
            # as the lowercase text jsonb renders, and None as IS (NOT) NULL
            # (= ? never matches SQL NULL on either dialect).
            if value is None:
                if op == '=':
                    null_clause = 'IS NULL'
                elif op == '!=':
                    null_clause = 'IS NOT NULL'
                else:
                    raise ValueError('null jsonField value supports only '
                                     'the = and != operators')
                if is_pg:
                    clauses.append(f"blob::jsonb->>'{field}' {null_clause}")
                else:
                    clauses.append(f"json_extract(blob, '$.{field}') {null_clause}")
                continue
            if is_pg:
                if isinstance(value, bool):
                    clauses.append(f"blob::jsonb->>'{field}' {op} ?")
                    params.append('true' if value else 'false')
                elif isinstance(value, (int, float)) and op != 'LIKE':
                    clauses.append(
                        f"CAST(blob::jsonb->>'{field}' AS numeric) {op} ?")
                    params.append(value)
                else:
                    clauses.append(f"blob::jsonb->>'{field}' {op} ?")
                    params.append(value)
            else:
                clauses.append(f"json_extract(blob, '$.{field}') {op} ?")
                params.append(value)
            continue
        if column not in columns:
            raise ValueError(f'unknown column {column!r}')
        if op not in DB_RECORDS_WHERE_OPS:
            raise ValueError(f'unsupported operator {op!r}')
        # Card A (auditor pass 15): grade_outcomes.grade and other TEXT
        # columns that hold numbers cannot take numeric comparisons on PG
        # ('operator does not exist: text < integer'). An explicit
        # {"cast": "numeric"} casts the column side so below-floor sweeps
        # work; values stay bound as-is.
        if cast:
            if str(cast).lower() not in ('numeric',):
                raise ValueError(f'unsupported cast {cast!r} (numeric only)')
            if is_pg:
                clauses.append(
                    f'CAST({_db_records_quote(column)} AS numeric) {op} ?')
            else:
                clauses.append(
                    f'CAST({_db_records_quote(column)} AS REAL) {op} ?')
        else:
            clauses.append(f'{_db_records_quote(column)} {op} ?')
        params.append(value)
    return ' AND '.join(clauses), params


def _read_records_error_hint(msg):
    """Turn a raw bind/SQL error into one that names the fix (2026-12-29
    auditor pass: an ISO string against an epoch column and a malformed
    where term were the two real first-run errors)."""
    if 'double precision' in msg or 'type numeric' in msg:
        return (msg + " -- hint: timestamp columns (ts, created_at, "
                "updated_at) are epoch numbers; pass an integer epoch like "
                "1798570000, not an ISO string")
    if 'boolean' in msg:
        return (msg + " -- hint: each where entry must be "
                "{column, op, value} comparing one real column; describe the "
                "table first to see valid columns")
    return msg


def read_db_records(agent_id, args):
    """Read-only database access for EVERY agent (the auditor's microscope,
    2026-12-29). Unlike supervisor_db_records (chief-of-staff CRUD), this
    surface has no write path at all: ops are tables/describe/select, the
    secret-table deny-list still applies, selects are parameterized with a
    hard row cap, and every call is audit-logged. The failure taxonomy's
    auditor pass (library/analysis/failure-taxonomy.md) needs exactly this:
    tool_receipts, action_log, task_archive, work_queue -- evidence, not
    state. The sim's single-writer rule is untouched: nothing here mutates."""
    op = str((args or {}).get('op') or 'tables').strip().lower()
    try:
        with _db() as conn:
            conn.row_factory = sqlite3.Row
            if op == 'tables':
                names = [row[0] for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    'ORDER BY name').fetchall()]
                out = []
                for name in names:
                    if name in DB_RECORDS_DENY_TABLES:
                        continue
                    count = conn.execute(
                        f'SELECT COUNT(*) FROM {_db_records_quote(name)}').fetchone()[0]
                    out.append({'table': name, 'rows': count})
                return {'ok': True, 'tables': out}
            table = _db_records_table(conn, (args or {}).get('table'))
            columns = _db_records_columns(conn, table)
            column_names = {c['name'] for c in columns}
            if op == 'describe':
                return {'ok': True, 'table': table, 'columns': columns}
            if op == 'select':
                chosen = (args or {}).get('columns') or ['*']
                if not isinstance(chosen, list) or not chosen:
                    return {'error': 'columns must be a non-empty list'}
                for name in chosen:
                    if name != '*' and name not in column_names:
                        return {'error': f'unknown column {name!r}'}
                where_sql, params = _db_records_where(
                    conn, table, (args or {}).get('where'))
                order_by = (args or {}).get('orderBy')
                if order_by and order_by not in column_names:
                    return {'error': f'unknown orderBy column {order_by!r}'}
                try:
                    limit = int((args or {}).get('limit') or 50)
                except (TypeError, ValueError):
                    limit = 50
                limit = max(1, min(limit, DB_RECORDS_MAX_ROWS))
                sql = ('SELECT ' + ', '.join('*' if name == '*' else _db_records_quote(name)
                                             for name in chosen)
                       + f' FROM {_db_records_quote(table)}')
                if where_sql:
                    sql += ' WHERE ' + where_sql
                if order_by:
                    sql += ' ORDER BY ' + _db_records_quote(order_by)
                    if (args or {}).get('desc'):
                        sql += ' DESC'
                sql += ' LIMIT ?'
                try:
                    fetched = conn.execute(sql, (*params, limit)).fetchall()
                except Exception as exc:
                    # First-run ergonomics (2026-12-29 auditor pass): the two
                    # real errors an agent hit were an ISO string bound to an
                    # epoch column and a non-boolean AND term. Say the fix in
                    # the error instead of making the agent rediscover it.
                    return {'ok': False, 'error': _read_records_error_hint(str(exc))}
                rows = [{k: _db_records_cell(v) for k, v in dict(row).items()}
                        for row in fetched]
                out = {'ok': True, 'table': table, 'rows': rows,
                       'returned': len(rows), 'limit': limit}
                # F2 (auditor pass 14): a full page with no continuation hint
                # looked like the whole table. Say how to sweep the rest.
                if len(rows) == limit:
                    sweep_col = order_by or 'ts'
                    out['pageCapHit'] = True
                    out['continuationHint'] = (
                        'page cap hit; sweep the rest with where '
                        "[{column: '" + sweep_col + "', op: '<', "
                        "value: <last row's " + sweep_col + ">}] and orderBy "
                        + sweep_col + ' (epoch seconds for ts columns)')
                return out
            return {'error': 'read_db_records supports only tables/describe/select '
                             'ops -- it is a read-only surface with no write path'}
    except ValueError as exc:
        return {'error': str(exc)}
    finally:
        try:
            log_action(agent_id, 'read_db_records',
                       {'op': op, 'table': (args or {}).get('table')},
                       authorized=True)
        except Exception:
            pass


def supervisor_db_records(agent_id, args):
    """Chief of staff only: read or modify records in the think tank database.

    A controlled CRUD surface, not arbitrary SQL: table and column names are
    validated against the live schema, values are parameterized, update/delete
    require a non-empty filter, and a hard row cap bounds every read. Secret or
    identity-bearing tables are refused. Every operation is audit-logged. The
    whole-state blob (kv_state) is intentionally excluded; tasks/backlog records
    are changed through the normal state tools so the sim's single writer stays
    authoritative."""
    state = get_state_from_db() or {}
    if not _is_admin(state, agent_id):
        return {'error': 'only the chief of staff may read or modify database records'}
    op = str((args or {}).get('op') or 'tables').strip().lower()
    try:
        with _db() as conn:
            conn.row_factory = sqlite3.Row
            if op == 'tables':
                names = [row[0] for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "ORDER BY name").fetchall()]
                out = []
                for name in names:
                    if name in DB_RECORDS_DENY_TABLES:
                        continue
                    count = conn.execute(
                        f'SELECT COUNT(*) FROM {_db_records_quote(name)}').fetchone()[0]
                    out.append({'table': name, 'rows': count})
                return {'ok': True, 'tables': out}
            table = _db_records_table(conn, (args or {}).get('table'))
            columns = _db_records_columns(conn, table)
            column_names = {c['name'] for c in columns}
            if op == 'describe':
                return {'ok': True, 'table': table, 'columns': columns}
            if op == 'select':
                chosen = (args or {}).get('columns') or ['*']
                if not isinstance(chosen, list) or not chosen:
                    return {'error': 'columns must be a non-empty list'}
                for name in chosen:
                    if name != '*' and name not in column_names:
                        return {'error': f'unknown column {name!r}'}
                where_sql, params = _db_records_where(
                    conn, table, (args or {}).get('where'))
                order_by = (args or {}).get('orderBy')
                if order_by and order_by not in column_names:
                    return {'error': f'unknown orderBy column {order_by!r}'}
                try:
                    limit = int((args or {}).get('limit') or 50)
                except (TypeError, ValueError):
                    limit = 50
                limit = max(1, min(limit, DB_RECORDS_MAX_ROWS))
                sql = ('SELECT ' + ', '.join('*' if name == '*' else _db_records_quote(name)
                                             for name in chosen)
                       + f' FROM {_db_records_quote(table)}')
                if where_sql:
                    sql += ' WHERE ' + where_sql
                if order_by:
                    sql += ' ORDER BY ' + _db_records_quote(order_by)
                    if (args or {}).get('desc'):
                        sql += ' DESC'
                sql += ' LIMIT ?'
                rows = [{k: _db_records_cell(v) for k, v in dict(row).items()}
                        for row in conn.execute(sql, (*params, limit)).fetchall()]
                return {'ok': True, 'table': table, 'rows': rows,
                        'returned': len(rows), 'limit': limit}
            if op in ('insert', 'update', 'delete'):
                values = (args or {}).get('values')
                where_sql, where_params = _db_records_where(
                    conn, table, (args or {}).get('where'))
                if op == 'insert':
                    if not isinstance(values, dict) or not values:
                        return {'error': 'insert requires a non-empty values object'}
                    for name in values:
                        if name not in column_names:
                            return {'error': f'unknown column {name!r}'}
                    cols = list(values)
                    sql = (f'INSERT INTO {_db_records_quote(table)} ('
                           + ', '.join(_db_records_quote(c) for c in cols)
                           + ') VALUES (' + ', '.join('?' for _ in cols) + ')')
                    cur = conn.execute(sql, [values[c] for c in cols])
                    result = {'ok': True, 'table': table, 'inserted': cur.rowcount,
                              'lastRowId': cur.lastrowid}
                else:
                    if not where_sql:
                        return {'error': f'{op} requires a non-empty where filter'}
                    if op == 'delete':
                        cur = conn.execute(
                            f'DELETE FROM {_db_records_quote(table)} WHERE ' + where_sql,
                            where_params)
                        result = {'ok': True, 'table': table, 'deleted': cur.rowcount}
                    else:
                        if not isinstance(values, dict) or not values:
                            return {'error': 'update requires a non-empty values object'}
                        for name in values:
                            if name not in column_names:
                                return {'error': f'unknown column {name!r}'}
                        sets = ', '.join(f'{_db_records_quote(c)} = ?' for c in values)
                        cur = conn.execute(
                            f'UPDATE {_db_records_quote(table)} SET {sets} WHERE ' + where_sql,
                            [*values.values(), *where_params])
                        result = {'ok': True, 'table': table, 'updated': cur.rowcount}
                # Release the write lock before the audit row opens its own
                # connection (a second writer inside the open transaction would
                # block and then roll the whole change back on the error path).
                conn.commit()
                try:
                    log_action(agent_id, 'db_records_write', {
                        'op': op, 'table': table,
                        'columns': sorted((values or {}).keys()),
                        'rowcount': result.get('updated', result.get('deleted',
                                                                   result.get('inserted'))),
                    }, authorized=True)
                except Exception:
                    pass  # the write is already committed; audit is best-effort
                return result
            return {'error': f'unknown op {op!r}; use tables, describe, select, '
                             'insert, update, or delete'}
    except ValueError as exc:
        return {'error': str(exc)}
    except Exception as exc:
        return {'error': f'database records operation failed: {exc}'}


STATE_RECORDS_TOP_LEVEL = frozenset({
    'tasks', 'workQueue', 'backlogRequests', 'issues', 'teams', 'sprints',
    'products', 'features', 'backlog', 'researchTopics', 'retrospectives',
    'governance', 'directorSupervision', 'completionControl',
})
STATE_RECORDS_MAX_VALUE_CHARS = 200_000


def _state_records_stats(state, agent_id, args):
    """The rank-scoped aggregate read behind state_records op='stats'.

    Rank discipline (the reason this op exists): the chief of staff tried to
    satisfy a cross-team supervision report by running sqlite3 against the
    HOST database path from inside his sandbox -- deterministic-blocked, and
    unrunnable even if allowed, because the sandbox has no host filesystem.
    The sanctioned aggregate now lives here, server-side under the state
    lock, with the rank boundary built in:

    - chief of staff: org-wide, or one team via args.teamId.
    - director: forced to their own team -- the aggregate is how a director
      sees their team's tasks/spend without paging through records; other
      teams' numbers stay invisible.
    - worker: refused -- org-level counts are not worker-scope data."""
    from_start = args if args is not None else {}
    scope = (from_start or {}).get('teamId')
    if _is_admin(state, agent_id):
        scope_kind = 'org' if not scope else 'team'
    else:
        team = supervisor_team_for(state, agent_id)
        if not team:
            return {'error': 'stats is chief-of-staff (org-wide) or director '
                             '(own team) scope; workers have no aggregate read'}
        scope, scope_kind = team.get('id'), 'team'  # forced: own team only
    tasks = state.get('tasks') or {}
    teams = state.get('teams') or []
    by_team = {}
    by_status = {}
    total_spend = 0.0
    total_budget = 0.0
    for task in tasks.values():
        if not isinstance(task, dict) or task.get('shadow'):
            continue
        status = str(task.get('status') or 'unknown')
        team_id = task.get('teamId')
        if scope_kind == 'team' and team_id != scope:
            continue
        by_status[status] = by_status.get(status, 0) + 1
        if not team_id:
            continue
        row = by_team.setdefault(team_id, {'teamId': team_id, 'tasksByStatus': {},
                                           'spendUsd': 0.0, 'budgetUsd': 0.0})
        row['tasksByStatus'][status] = row['tasksByStatus'].get(status, 0) + 1
        try:
            row['spendUsd'] += float(task.get('ownSpendUsd') or 0.0)
            total_spend += float(task.get('ownSpendUsd') or 0.0)
        except (TypeError, ValueError):
            pass
        try:
            row['budgetUsd'] += float(task.get('budgetUsd') or 0.0)
            total_budget += float(task.get('budgetUsd') or 0.0)
        except (TypeError, ValueError):
            pass
    names = {t.get('id'): (t.get('name') or '') for t in teams}
    team_rows = []
    for team_id, row in sorted(by_team.items()):
        row['teamName'] = names.get(team_id) or ''
        team_rows.append(row)
    return {
        'ok': True, 'op': 'stats', 'scope': scope_kind,
        'teamId': scope if scope_kind == 'team' else None,
        'tasksByStatus': by_status,
        'totalTasks': sum(by_status.values()),
        'totalSpendUsd': round(total_spend, 4),
        'totalBudgetUsd': round(total_budget, 4),
        'teams': team_rows,
    }


def supervisor_state_records(agent_id, args):
    """Rank-scoped access to live business records in the state blob (tasks,
    backlog requests, issues, teams, sprints, products, features, backlog,
    schedules, retrospectives, governance). op='stats' is the aggregate read:
    chief of staff gets org-wide (or one team via teamId), a director is
    forced to their own team, workers are refused. Everything else
    (path-based get/set/delete) stays chief-of-staff-only, under the state
    lock, so the sim's single writer stays authoritative. The roster, agent
    runtime state, settings, and every underscore-prefixed internal key are
    refused; the SQL tables have their own db_records tool."""
    state = _state_begin()
    try:
        if not state:
            return {'error': 'state unavailable'}
        op = str((args or {}).get('op') or 'collections').strip().lower()
        if op == 'stats':
            # Rank-scoped aggregate read, checked BEFORE the chief-of-staff
            # gate because directors get their own-team view: chief of staff
            # org-wide (or one team via teamId), a director forced to their
            # own team, everyone else refused. _state_records_stats enforces
            # the boundary; this branch never leaks for other ops.
            return _state_records_stats(state, agent_id, args)
        if not _is_admin(state, agent_id):
            return {'error': 'only the chief of staff may read or modify state records'}
        if op == 'collections':
            out = []
            for key in sorted(STATE_RECORDS_TOP_LEVEL):
                value = state.get(key)
                if isinstance(value, dict):
                    out.append({'collection': key, 'type': 'dict', 'count': len(value)})
                elif isinstance(value, list):
                    out.append({'collection': key, 'type': 'list', 'count': len(value)})
            return {'ok': True, 'collections': out}
        path = str((args or {}).get('path') or '').strip().strip('/')
        parts = [p for p in path.split('/') if p]
        if not parts or parts[0] not in STATE_RECORDS_TOP_LEVEL:
            return {'error': 'path must start with an allowed collection: '
                             + ', '.join(sorted(STATE_RECORDS_TOP_LEVEL))}
        if op in ('get', 'set', 'delete') and len(parts) < 2:
            return {'error': 'name a record inside the collection, e.g. tasks/task-1/status'}
        cur = state
        for part in parts[:-1]:
            if isinstance(cur, dict):
                if part not in cur:
                    return {'error': f'path not found at {part!r}'}
                cur = cur[part]
            elif isinstance(cur, list):
                try:
                    cur = cur[int(part)]
                except (ValueError, IndexError):
                    return {'error': f'list index not found at {part!r}'}
            else:
                return {'error': f'cannot traverse into {part!r}'}
        last = parts[-1]
        if op == 'get':
            if isinstance(cur, dict):
                if last not in cur:
                    return {'error': 'path not found'}
                value = cur[last]
            elif isinstance(cur, list):
                try:
                    value = cur[int(last)]
                except (ValueError, IndexError):
                    return {'error': 'list index not found'}
            else:
                return {'error': 'cannot read into a scalar'}
            try:
                encoded = json.dumps(value)
            except (TypeError, ValueError):
                encoded = ''
            if len(encoded) > STATE_RECORDS_MAX_VALUE_CHARS:
                return {'ok': True, 'path': path, 'value': None, 'truncated': True,
                        'note': f'value is {len(encoded)} chars; read a deeper path'}
            return {'ok': True, 'path': path, 'value': value}
        if op == 'set':
            if 'value' not in (args or {}):
                return {'error': 'set requires a value'}
            value = args.get('value')
            try:
                encoded = json.dumps(value)
            except (TypeError, ValueError):
                return {'error': 'value must be JSON-serializable'}
            if len(encoded) > STATE_RECORDS_MAX_VALUE_CHARS:
                return {'error': 'value is too large'}
            if isinstance(cur, dict):
                cur[last] = value
            elif isinstance(cur, list):
                try:
                    cur[int(last)] = value
                except (ValueError, IndexError):
                    return {'error': 'list index not found'}
            else:
                return {'error': 'cannot write into a scalar'}
            save_state_to_db(state)
            log_action(agent_id, 'state_records_set', {
                'path': path, 'valueType': type(value).__name__}, authorized=True)
            return {'ok': True, 'path': path, 'value': value}
        if op == 'delete':
            if isinstance(cur, dict):
                if last not in cur:
                    return {'error': 'path not found'}
                removed = cur.pop(last)
            elif isinstance(cur, list):
                try:
                    removed = cur.pop(int(last))
                except (ValueError, IndexError):
                    return {'error': 'list index not found'}
            else:
                return {'error': 'cannot delete from a scalar'}
            save_state_to_db(state)
            log_action(agent_id, 'state_records_delete', {
                'path': path, 'removedType': type(removed).__name__}, authorized=True)
            return {'ok': True, 'path': path, 'removed': removed}
        return {'error': f'unknown op {op!r}; use collections, get, set, or delete'}
    finally:
        _state_abort()


def supervisor_schedules(agent_id, args):
    """Team-agnostic schedule control for a director: list anything, create for
    themselves, and edit/delete only schedules they created (the chief of staff
    may edit any). Mutations take the state lock and mirror the watchlist."""
    op = (args.get('op') or 'list').strip().lower()
    if op == 'list':
        state = get_state_from_db() or {}
        return {'topics': [{'id': t.get('id'), 'topic': t.get('topic'),
                            'startUrl': t.get('startUrl'),
                            'cadenceMs': t.get('cadenceMs'),
                            'enabled': t.get('enabled', True) is not False,
                            'createdBy': t.get('createdBy'),
                            'lastRunAt': t.get('lastRunAt') or 0}
                           for t in (state.get('researchTopics') or [])]}
    state = _state_begin()
    try:
        if not _is_director_or_admin(state or {}, agent_id):
            return {'error': 'only a director or the chief of staff may change schedules'}
        if op == 'create':
            topic = (args.get('topic') or '').strip()
            url = (args.get('startUrl') or '').strip()
            parsed = urllib.parse.urlparse(url)
            if not topic or parsed.scheme not in ('http', 'https') or not parsed.netloc:
                return {'error': 'topic and a real absolute startUrl are required'}
            try:
                cadence = max(int(args.get('cadenceMs') or 0), 900000)
            except (TypeError, ValueError):
                return {'error': 'cadenceMs must be a number'}
            import sim as _sim
            record = _sim.add_research_topic(state, topic, url, cadence,
                                             created_by=agent_id)
            if not record:
                return {'error': 'could not create schedule'}
            config.note_watchlist_topic(record)
            save_state_to_db(state)
            log_action(agent_id, 'schedule_created', {'topicId': record['id'],
                                                      'topic': topic}, authorized=True)
            return {'ok': True, 'topic': record}
        topic_id = str(args.get('id') or '').strip()
        topics = state.get('researchTopics') or []
        record = next((t for t in topics if t.get('id') == topic_id), None)
        if not record:
            return {'error': 'unknown schedule'}
        if not _is_admin(state, agent_id) and record.get('createdBy') != agent_id:
            return {'error': 'you can only change schedules you created'}
        if op == 'delete':
            state['researchTopics'] = [t for t in topics if t.get('id') != topic_id]
            config.remove_watchlist_topic(record.get('topic'), record.get('startUrl'))
            save_state_to_db(state)
            log_action(agent_id, 'schedule_deleted', {'topicId': topic_id,
                                                      'topic': record.get('topic')}, authorized=True)
            return {'ok': True}
        if op == 'update':
            old = (record.get('topic'), record.get('startUrl'))
            if args.get('topic') is not None:
                record['topic'] = str(args['topic']).strip() or record.get('topic')
            if args.get('startUrl') is not None:
                url = str(args['startUrl']).strip()
                parsed = urllib.parse.urlparse(url)
                if parsed.scheme not in ('http', 'https') or not parsed.netloc:
                    return {'error': 'startUrl must be a real absolute URL'}
                record['startUrl'] = url
            if args.get('cadenceMs') is not None:
                try:
                    record['cadenceMs'] = max(int(args['cadenceMs']), 900000)
                except (TypeError, ValueError):
                    return {'error': 'cadenceMs must be a number'}
            if args.get('enabled') is not None:
                record['enabled'] = args['enabled'] is not False
            config.update_watchlist_topic(old[0], old[1], record)
            save_state_to_db(state)
            log_action(agent_id, 'schedule_updated', {'topicId': topic_id,
                                                      'topic': record.get('topic')}, authorized=True)
            return {'ok': True, 'topic': record}
        return {'error': f'unknown op {op!r}; use list, create, update, or delete'}
    finally:
        _state_abort()


def supervisor_grant_budget(agent_id, task_id, budget_usd, reason=''):
    """The supervisor's ONE write: raise one live card's model-spend ceiling,
    or re-queue a card that closed on budget exhaustion with the higher ceiling.

    Enforced here, not in the prompt:
      - only a director/supervisor (not a worker) may call it;
      - only for a card on the caller's OWN team (the chief of staff may cover
        any team, matching his coordination role);
      - the new ceiling must exceed both the current ceiling and the spend so
        far, and stay under a hard cap;
      - the reason is required and recorded.
    Never touches the database tables, code, or another team's cards.
    """
    state = get_state_from_db() or {}
    actor = str(agent_id or '').strip()
    if not actor:
        return False, {'error': 'unknown supervisor'}
    if not _is_director(state, actor):
        return False, {'error': 'only a supervisor may grant budget'}
    task = (state.get('tasks') or {}).get(str(task_id or ''))
    if not task:
        return False, {'error': 'unknown card id'}
    team = supervisor_team_for(state, actor)
    is_admin = _is_admin(state, actor)
    if not is_admin:
        if not team:
            return False, {'error': 'you do not supervise a team'}
        members = set(team.get('members') or [])
        if task.get('teamId') != team.get('id') and task.get('assignedTo') not in members:
            return False, {'error': 'that card belongs to another team'}
    try:
        new_budget = float(budget_usd)
    except (TypeError, ValueError):
        return False, {'error': 'budgetUsd must be a number'}
    if not (0 < new_budget <= SUPERVISOR_BUDGET_CAP_USD):
        return False, {'error': f'budgetUsd must be between 0 and {SUPERVISOR_BUDGET_CAP_USD:.2f}'}
    note = str(reason or '').strip()
    if len(note) < 12:
        return False, {'error': 'a reason is required: say what the spend bought and why more is justified'}
    current = float(task.get('budgetUsd') or 0)
    spent = float(task.get('ownSpendUsd') or 0)
    if new_budget <= current:
        return False, {'error': f'new ceiling must exceed the current ${current:.2f}'}
    if new_budget <= spent:
        return False, {'error': f'new ceiling must exceed the ${spent:.4f} already spent'}
    status = task.get('status')
    if status in ('done', 'cancelled', 'abandoned'):
        return False, {'error': 'the card is already closed; nothing to fund'}
    grant = {'by': actor, 'at': int(time.time() * 1000),
             'from': current, 'to': new_budget, 'reason': note[:400]}
    if status == 'failed':
        # A card that closed on budget exhaustion is re-opened as a fresh card
        # with the higher ceiling; silently editing the dead task would never
        # put anyone back to work.
        if not (task.get('_budgetExhaustedNotified') or 'budget' in str(task.get('failNote') or '').lower()):
            return False, {'error': 'the card failed for a reason other than budget; file a new card instead'}
        import sim as _sim
        _sim.queue_work(state, [{
            'title': task.get('title') or f"Retry {task.get('id')}",
            'room': task.get('room') or 'pressoffice',
            'taskType': task.get('taskType') or 'code',
            'assignedTo': task.get('assignedTo'),
            'teamId': task.get('teamId'),
            'projectLabel': task.get('projectLabel'),
            'priority': 'high',
            'budgetUsd': new_budget,
            'sizeEstimate': 'S',
            'userStory': task.get('userStory'),
            'acceptanceCriteria': task.get('acceptanceCriteria'),
            'never': task.get('never'),
            'issueKey': task.get('issueKey'),
            'instructions': task.get('instructions'),
        }])
        task['reopenedAt'] = grant['at']
        task['reopenedBudgetUsd'] = new_budget
    task.setdefault('budgetGrants', []).append(grant)
    task['budgetUsd'] = new_budget
    task.pop('_budgetExhaustedNotified', None)
    _sim._notify_budget_granted(state, task, new_budget, actor, note)
    save_state_to_db(state)
    log_action(actor, 'supervisor_budget_grant',
               {'taskId': task.get('id'), 'from': current, 'to': new_budget,
                'spent': spent, 'reopened': status == 'failed', 'reason': note[:300]},
               authorized=True)
    return True, {'ok': True, 'taskId': task.get('id'), 'budgetUsd': new_budget,
                  'spentUsd': spent, 'reopened': status == 'failed'}


def _senior_directors(state):
    # The senior layer: directors (not admins) at the top of the chain -- no
    # `director` of their own, or reporting directly to an admin. The
    # directorless root (Nora) and the top-level team directors reporting to
    # the chief of staff are all stand-ins for the ADMIN on approvals; no
    # single one of them is special.
    roster = state.get('agentRoster', []) if state else []
    admin_ids = {d.get('id') for d in roster if d.get('isAdmin')}
    return [d for d in roster
            if d.get('isDirector') and not d.get('isAdmin')
            and (not d.get('director') or d.get('director') in admin_ids)]


def _senior_director_available(state, d):
    # A senior director can take a delegated review when she is on duty and
    # not busy with a task. Roster rows without a live agent record (cold
    # tests, seeded rosters) count as available -- the delegated review is a
    # model call on the director's behalf, not a task the agent must schedule.
    agents = (state or {}).get('agents') or {}
    a = agents.get((d or {}).get('id'))
    return a is None or (not a.get('busy') and not a.get('offDuty'))


def _senior_most_director_id(state, exclude=None):
    # "Senior-most director" = the director who stands in for the ADMIN to
    # approve/deny on the chief of staff's behalf. The senior layer (see
    # _senior_directors) shares the duty: prefer the first AVAILABLE senior
    # director (on-duty, not busy) in roster order, falling back to the first
    # senior director in roster order when every one is busy or off duty, so a
    # resting-but-present senior can still be routed to. `exclude` skips one
    # senior (used when walking a review chain to the next rung). Returns the
    # agent id, or None if there is no eligible senior director to stand in
    # (in which case escalations just keep waiting for the human, as before).
    for d in _senior_directors(state):
        if d.get('id') in (exclude or ()):
            continue
        if _senior_director_available(state, d):
            return d.get('id')
    for d in _senior_directors(state):
        if d.get('id') not in (exclude or ()):
            return d.get('id')
    return None


def _escalation_review_chain(state, esc):
    """The escalation rungs for one escalation, in hand-up order:
    [(reviewerId, rung), ...]. The requester's own reporting chain is walked
    rung by rung (immediate director first, then her director's director, and
    so on), then the senior layer is asked (available seniors first in roster
    order, then the rest), and the admin (chief of staff) is the final
    internal rung. At village scale this matters: a deep worker's escalation
    first reaches her own subdirector layer, and only an escalation every
    rung of her chain hesitated on climbs toward the senior directors and the
    admin -- the senior layer is not a shortcut past subdirector judgment.
    Chains are computed from live state per pass, so reviewer availability
    shapes the senior-layer order at pickup time; the walk up the reporting
    chain is purely structural (roster order)."""
    if esc is None:
        return []
    roster = {d.get('id'): d for d in (state.get('agentRoster', []) if state else [])}
    admin_ids = {d.get('id') for d in roster.values() if d.get('isAdmin')}
    admin = _admin_agent_id(state)
    requester = esc.get('agentId')
    chain = []
    seen = set()

    def _add(rid, rung):
        if rid and rid not in seen and rid != requester:
            seen.add(rid)
            chain.append((rid, rung))

    # 1. Walk up the requester's reporting chain. Every ancestor below the
    #    senior layer judges from its own vantage point; the walk stops at an
    #    admin (the final rung, added last below) or at the roster root.
    #    Legacy records without an agentId (pre-agent-attribution writes)
    #    skip the walk and go straight to the senior layer, as the old
    #    senior-most-director loop did.
    if requester:
        cur = (roster.get(requester) or {}).get('director')
        while cur and cur in roster and cur != requester and cur not in seen:
            if cur in admin_ids:
                break
            _add(cur, 'immediate')
            cur = (roster.get(cur) or {}).get('director')
    # 2. The senior layer stands in for the admin on approvals. Prefer
    #    available seniors so a resting senior does not gate a chain an
    #    on-duty senior could resolve now; roster order breaks ties.
    for d in _senior_directors(state):
        if _senior_director_available(state, d):
            _add(d.get('id'), 'senior')
    for d in _senior_directors(state):
        _add(d.get('id'), 'senior')
    # 3. The chief of staff is the last internal rung before the owner.
    _add(admin, 'admin')
    return chain


def supervisor_activity_log(agent_id, args):
    """Rank-scoped READ-ONLY query over the agent's own action_log history
    (2026-12-17, atel-derived). Every tool call is already logged, but the
    query surface (`db_records`/`state_records`) was chief-of-staff-only, so
    a worker asking "what did I just do / what keeps failing" had no
    deterministic answer and re-derived it by memory. ops:

    - timeline (default): newest rows first, bounded (limit 1-200, default
      50), optional action filter and literal details search, id<beforeId
      paging.
    - summary: counts by action since windowHours ago (default 24, max 168).

    A caller reads only its OWN rows; only the chief of staff may pass
    agentId to read someone else's. Parameterized SQL, no writes, no
    secrets tables -- action_log is the same surface the action history
    view already renders for the player."""
    args = args or {}
    op = str(args.get('op') or 'timeline').strip().lower()
    try:
        state = get_state_from_db() or {}
    except Exception:
        state = {}
    target = str(args.get('agentId') or agent_id or '').strip()
    if target != agent_id and not _is_admin(state, agent_id):
        return {'error': 'you may query only your own activity; '
                         'chief of staff may pass agentId'}
    if not target:
        return {'error': 'agentId required'}
    if op not in ('timeline', 'summary'):
        return {'error': 'op must be timeline or summary'}
    try:
        with _db() as conn:
            if op == 'summary':
                try:
                    hours = max(1, min(168, int(args.get('windowHours') or 24)))
                except (TypeError, ValueError):
                    hours = 24
                since = time.time() - hours * 3600
                rows = conn.execute(
                    'SELECT action, count(*) AS n FROM action_log '
                    'WHERE agent_id = ? AND ts >= ? GROUP BY action '
                    'ORDER BY n DESC', (target, since)).fetchall()
                return {'ok': True, 'agentId': target, 'windowHours': hours,
                        'actions': [{'action': r[0], 'count': r[1]} for r in rows]}
            try:
                limit = max(1, min(200, int(args.get('limit') or 50)))
            except (TypeError, ValueError):
                limit = 50
            sql = ('SELECT id, ts, action, details, authorized FROM action_log '
                   'WHERE agent_id = ?')
            params = [target]
            action_filter = str(args.get('action') or '').strip()
            if action_filter:
                sql += ' AND action = ?'
                params.append(action_filter)
            search = str(args.get('search') or '').strip()
            if search:
                sql += ' AND details LIKE ? ESCAPE \'\\\''
                params.append('%' + search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%')
            try:
                before_id = int(args.get('beforeId') or 0)
            except (TypeError, ValueError):
                before_id = 0
            if before_id > 0:
                sql += ' AND id < ?'
                params.append(before_id)
            sql += ' ORDER BY id DESC LIMIT ?'
            params.append(limit)
            rows = conn.execute(sql, params).fetchall()
            events = []
            for r in rows:
                details = r[3]
                try:
                    details = json.loads(details) if details else {}
                except Exception:
                    pass
                events.append({'id': r[0], 'ts': r[1], 'action': r[2],
                               'details': details, 'authorized': bool(r[4])})
            return {'ok': True, 'agentId': target, 'events': events,
                    'nextBeforeId': rows[-1][0] if len(rows) == limit else None}
    except Exception as e:
        return {'error': f'activity log unavailable: {str(e)[:200]}'}
