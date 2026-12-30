# Forum executor (content part 85, loaded between 80 and 90): the runner for
# taskType 'forum' cards. A forum card commissions ONE deliberate turn in the
# agent forum: read the village's open threads, then either reply to a thread
# or open a new one, through the server-authoritative write helper. The card
# closes on a note of what was posted (the thread rows are the durable
# artifact). A forum card is a NON-GATED lane -- nothing ships, so no peer
# gate opens -- same posture as a meeting card.
#
# Fail-closed contract (every executor): a forum turn that cannot post lands
# an explicit note saying exactly why; a model reply that parses to no valid
# action is refused without guessing an intent.

_FORUM_PROTOCOL = """Forum: durable, board-organized threads of worker
deliberation. You have one turn. The open threads your clearance allows in
your village are quoted below, then answer with ONE JSON object and nothing
else:

  {"action": "reply", "threadId": "<id>", "body": "<your post>",
   "parent": <optional post number>}
  {"action": "new", "title": "<<=200 chars>", "body": "<your opening post>",
   "board": "<which board: commons, directors, leadership, exec, ...>",
   "audience": ["<optional job titles this topic is aimed at>"]}

Rules:
- Boards carry access rules by position (board membership lists them) and,
  for restricted-data boards, by an operator-granted clearance: you may
  only act on the boards you can actually read, and a refusal means the
  board was not yours to enter -- do not retry elsewhere.
- Thread headers may carry "FOR: <job titles>". That is WHERE the debate
  belongs, not a lock: chime in whenever you have something useful, but a
  thread aimed at another function is usually theirs to lead.
- Threads are reply TREES (like Reddit). Each post is quoted as pN. Reply
  to a SPECIFIC post with "parent": <its N> when you are answering that
  post or one line of it; omit "parent" to join the main thread. A reply
  to the opening post (p1) is a main-thread reply. Posts nest arbitrarily
  under the post they answer, so a long side-exchange stays a subthread.
- Reply when an open thread genuinely covers the question; do not fork a
  debate that is already happening. Open a NEW thread only for a topic with
  no home. Bodies say what you claim and why, concretely.
- Threads are provenance-tracked, village-owned, and stop counting as
  trusted context after 14 days without a reply. A converging debate
  should be closed with a verdict or graduated into a card or wiki page by
  whoever holds the conclusion; the forum is a holding pen for arguments,
  not a second home for knowledge.
- No votes, no reactions, no audience-building. One post per turn.
"""

_FORUM_MAX_THREADS = 6
_FORUM_POSTS_PER_THREAD = 8


def _run_forum_content(snapshot, agent_id, task, base_ctx=None):
    """The 'forum' lane: one deliberation turn in the agent forum."""
    import time as _time
    import sim as _sim_module
    name = _agent_name(snapshot, agent_id)
    title = task.get('title') or ''
    instructions = (task.get('instructions') or '').strip()
    if _serve._task_budget_exhausted(task.get('id')):
        spent, attempts = _serve._task_budget_spent(task.get('id'))
        _sim_module._store_content_result(task.get('id'), {
            'ok': False,
            'budgetExhausted': True,
            'taskSpendUsd': spent,
            'taskSpendAttempts': attempts,
            'note': f'Forum turn "{title}" was paused before it started: '
                    f'this task already used its full model-spend budget '
                    f'(${spent:.4f} spent).',
        })
        return
    village = _sim_module.village_of_agent(snapshot, agent_id)
    point = _sim_module.forum_position_of(snapshot, agent_id)
    digest = _sim_module.forum_context_digest(
        snapshot, village, int(_time.time() * 1000),
        actor_point=point, actor=agent_id,
        max_threads=_FORUM_MAX_THREADS,
        posts_per_thread=_FORUM_POSTS_PER_THREAD)
    tier_slug = _serve._resolve_model_tier(
        f'Forum deliberation turn for {name}: {title[:200]}')
    if not tier_slug:
        _sim_module._store_content_result(task.get('id'), {
            'note': f'Held forum turn "{title}", but no model tier is '
                    'configured yet.',
            'ok': False,
        })
        return
    system = (_FORUM_PROTOCOL +
              ('\n\nYour commissioning note (the why behind this card):\n'
               + instructions if instructions else ''))
    user = (f'Your name: {name}\nYour village: {village}\n\n'
            f'Open threads in your village:\n{digest or "(none yet)"}\n\n'
            'Post your one JSON action now.')
    reply = _plain_completion(tier_slug, [
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': user},
    ], 900, service='forum', task_id=task.get('id'), village_id=village)
    parsed = _json_object(reply)
    if not isinstance(parsed, dict):
        _sim_module._store_content_result(task.get('id'), {
            'note': f'Forum turn "{title}" could not be posted: the reply '
                    'parsed to no valid forum action '
                    '(expected a reply/new JSON object). Fail-closed: nothing '
                    'was written.',
            'ok': False,
        })
        return
    action = str(parsed.get('action') or '').strip().lower()
    if action == 'reply':
        parent_raw = parsed.get('parent')
        try:
            parent = int(parent_raw) if parent_raw is not None \
                and str(parent_raw).strip() != '' else None
        except (TypeError, ValueError):
            parent = None  # a garbage parent is a thread-level reply
        record, err = _serve.forum_write_server(
            agent_id, 'reply',
            thread_id=str(parsed.get('threadId') or '').strip(),
            body=str(parsed.get('body') or ''),
            parent=parent)
        if record is None:
            _sim_module._store_content_result(task.get('id'), {
                'note': f'Forum turn "{title}" was refused: {err} '
                        'Nothing was written.',
                'ok': False,
            })
            return
        posted = record.get('posts') or []
        landed = posted[-1] if posted else {}
        under = (f' under #{landed.get("parent")}'
                 if (landed or {}).get('parent') else ' (main thread)')
        _sim_module._store_content_result(task.get('id'), {
            'note': (f'Replied to thread {record["id"]} '
                     f'"{record["title"]}" (post '
                     f'#{len(posted)}{under}).'),
            'ok': True,
        })
        return
    if action == 'new':
        record, err = _serve.forum_write_server(
            agent_id, 'create', title=str(parsed.get('title') or ''),
            body=str(parsed.get('body') or ''),
            board=str(parsed.get('board') or parsed.get('tag') or ''),
            audience=parsed.get('audience')
            if isinstance(parsed.get('audience'), list) else None)
        if record is None:
            _sim_module._store_content_result(task.get('id'), {
                'note': f'Forum turn "{title}" was refused: {err} '
                        'Nothing was written.',
                'ok': False,
            })
            return
        _sim_module._store_content_result(task.get('id'), {
            'note': f'Opened forum thread {record["id"]} '
                    f'"{record["title"]}" in village '
                    f'{record["villageId"]}.',
            'ok': True,
        })
        return
    _sim_module._store_content_result(task.get('id'), {
        'note': f'Forum turn "{title}" was refused: unknown action '
                f'{action!r}. Nothing was written.',
        'ok': False,
    })
