-- tables: stm_messages, stm_sessions
-- Conversation replay: recent ask-lane turns across sessions (slack asks,
-- roundtables, player asks). The client groups by session_id; each
-- session_id names its lane and agent (slack-vp:nora -> nora).
SELECT m.session_id AS "sessionId", m.turn AS "turn", m.role AS "role",
       m.content AS "content", m.created_at AS "createdAt"
FROM stm_messages m
ORDER BY m.id DESC
LIMIT 160
