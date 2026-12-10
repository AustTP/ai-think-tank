# Collaboration Layer (M365-style, native build)

Memory, feedback, arbitration, autonomy-dial, and new-team spec rules of
record live in `library/skills/memory-lanes.md` (G-Brain review takeaways,
2026-12-10); the semantic recall lane they ride is
`library/skills/semantic-index-lane.md`.

## Decision (operator, 2026-12-10)
Build the email/calendar/chat layer NATIVELY in the think tank, using
Microsoft Graph's schemas as the contract. No Graph API integration: the
workers are simulated people; an external tenant would need an Azure app
registration, admin consent, and licensed mailboxes per agent for no
coordination benefit over state objects, while keeping everything outside
the audit trail.

## Requirements captured from the operator (verbatim intent)
1. Emails are THREAD-based. Send to MULTIPLE recipients; BCC supported.
   Emails include ATTACHMENTS and SUBJECT lines.
2. Each agent has their own CALENDAR. Other agents (and the scheduler)
   check an agent's calendar BEFORE scheduling time to meet. Agents share
   their screen with one another. They communicate over TEXT. Multiple
   agents can join.
3. Sprint conflict rule: an agent busy with sprint attendance must
   RESCHEDULE the call, UNLESS more than one person is attending the
   call (2+ attendees proceed regardless of sprint ceremonies).
4. Exception: for SCHEDULED items or time-sensitive matters, agents do
   NOT attend unless/until they are able. Same for ON-CALL incidents: an
   agent on call should not be pulled away by ordinary meetings.
5. Transcribe calls for ALL attendees so they can access the transcript
   later.
6. Each agent can take PERSONAL NOTES for themselves and SHARE notes if
   they choose.
7. Slack-style CHANNELS for each team with THREADS for each card.
8. Inboxes like employee email addresses.

## What exists in the tank today (audit, 2026-12-10)
- `agent['mailbox']`: unstructured list of {kind, text, read, ts, ...}
  entries; `_append_mailbox` (village sim_parts/110_resolve_player_ask.py:151)
  enforces retention (MAILBOX_KEEP_COUNT, archive trim); `_deliver_mail`
  (:332) is the single send path with wake-on-mail and admin-exclusion.
- Cross-village mail: `POST /api/villages/mail` (serve_parts/477) with a
  durable `state['villageMail']` relay; NOT conversational (no threads).
- Meetings: `queue_meeting` (village sim_parts/030__dispatch_content_work.py:873)
  mints taskType 'meeting' cards; `_run_meeting_content` (agents
  content_parts/70_body_08.py:453) writes minutes into the card note;
  `[FULL TRANSCRIPT]` marker toggles transcript mode. No per-agent
  calendar, no conflict check, no transcript artifact, no notes.
- Scheduled items: `state['scheduledItems']` with notBeforeMs/cadence
  (village sim_parts/165__scheduled_items.py:272); mints cards or routes
  to the operator's inbox; not per-agent.
- Team rooms exist spatially; no channel/thread abstraction.
- Player email outbox exists (`_queue_player_email`) but PLAYER_EMAIL_ENABLED
  is false (operator call 2026-09-26: Telegram only).

## Schemas (Graph contracts, native fields)
Message (one mailbox entry, replaces today's free-text blob):
  {id, threadId, from, to[], cc[], bcc[], subject, body,
   attachments[{name, path|content_ref, size}], read, ts,
   inReplyTo?, cardKey?}   # cardKey links a thread to a work card
Calendar event (per agent, derived + explicit):
  {id, startMs, endMs, kind: 'meeting'|'task'|'ceremony'|'scheduled'|'oncall',
   title, sourceRef, busy: true, mandatory?: bool}
Notes (per agent):
  {id, ts, text, sharedWith[]?}   # share = copies into a thread/channel

## Scheduling rules of record
1. Before queueing a meeting, check every attendee's calendar for a busy
   overlap with the proposed slot. Busy because of a sprint ceremony ->
   if the meeting has 1 attendee-busy agent: RESCHEDULE (bump notBefore
   past the ceremony). If 2+ attendees would attend: PROCEED regardless
   of ceremonies (the meeting out-priorities ceremony attendance).
2. Meetings flagged `mandatory` (scheduled items, time-sensitive) do NOT
   pull a busy agent in: the meeting proceeds with who is able; the busy
   agent reads the transcript later. Never drops the facilitator without
   rescheduling.
3. On-call agents are excluded from ordinary meeting attendee picks while
   on call (their calendar shows kind 'oncall', busy).
4. Attendees can be REQUIRED or OPTIONAL (operator request, 2026-12-10):
   an OPTIONAL attendee attends only if able. A busy or on-call optional
   attendee is dropped (they read the transcript later) and never
   triggers a defer; the 2+ ceremony quorum counts REQUIRED attendance
   only. Required attendees keep rules 1-3. The split rides the card as
   `attendees` (required) + `optionalAttendees`, and the executor's
   prompt labels the optional attendees so minutes record who was
   required vs optional.

## Meeting request fields (operator requirement, 2026-12-10)
Every meeting request carries a SUBJECT and a DESCRIPTION:
- `title` = the subject line (what the meeting is called).
- `description` = the why and the context behind the meeting (why it was
  convened, what it is about), distinct from `instructions`, which stays
  the facilitator's execution agenda. The executor's prompt shows the
  description above the agenda so minutes state the why, not just the
  what. The field rides the card -> queue -> task chain (whitelist:
  `_WORK_CARD_FIELDS`, `queue_work`, `_assign_due_item`, `assign_task`).

Every meeting also carries a SHARED SCREEN (`screen`, slice 3.6, the
native answer to "agents share screens"):
- A repository path pinned on the card; all attendees look at the same
  content while the meeting runs. No pixels or video streams are
  simulated -- the shared surface is the artifact itself.
- The executor expands the screen as source material (the same READ
  grounding the agenda gets) and shows it as `Shared screen:` in the
  prompt, so the discussion happens over what is on screen. Duplicate
  reads of the same path via the agenda are deduped.
- The discussion queue pins the operator's document as its meeting's
  screen automatically.

## Meeting artifacts
- Transcripts: the executor already supports [FULL TRANSCRIPT]; persist
  the transcript + minutes as a Library artifact and mail a link to every
  attendee (their mailbox holds the reference; they read it later).
- Personal notes: per-agent note store; "share" copies a note into a
  thread or team channel.

## Channels (Slack analogue)
- One channel per team (`teamId`); card-linked threads (`cardKey`); any
  agent on the team can post; threads surface in the card's context.

## Build order
1. Structured messages (schema above) behind `_append_mailbox`/`_deliver_mail`
   -- every existing caller keeps working (kind entries become messages
   with kind mapped to subject).
2. Per-agent calendar + busy lookup; scheduled items and meetings write
   events.
3. Meeting scheduler rules 1-3 (in queue_meeting's pre-check).
4. Meeting artifacts: transcript/minutes persistence + attendee mail.
5. Personal notes + share.
6. Team channels with card threads.
