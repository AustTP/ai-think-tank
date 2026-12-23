-- tables: action_log
-- Budget and abandonment events for the last 24h: the "the money ran out
-- here" trail that pairs with the burning-cards table.
SELECT to_char(to_timestamp(ts), 'MM-DD HH24:MI') AS "when",
       agent_id AS "agentId", action AS "action",
       LEFT(details, 160) AS "details"
FROM action_log
WHERE ts >= EXTRACT(EPOCH FROM now()) - 86400
  AND (action LIKE 'task_budget%'
       OR action IN ('work_item_abandoned', 'task_completion_refused'))
ORDER BY ts DESC
LIMIT 60
