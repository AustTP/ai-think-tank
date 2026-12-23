-- tables: mc_tasks
-- Live spend roll-up by team: sum of own + story spend across cards that
-- are spending. El = program roll-up focus; nora = village scan focus.
SELECT COALESCE(blob::jsonb->>'teamId', '(unassigned)') AS "team",
       COUNT(*) AS "cards",
       ROUND(SUM(COALESCE(blob::jsonb->>'ownSpendUsd', '0')::numeric), 4) AS "ownSpendUsd",
       ROUND(SUM(COALESCE(blob::jsonb->>'storySpendUsd', '0')::numeric), 4) AS "storySpendUsd",
       ROUND(SUM(COALESCE(blob::jsonb->>'ownSpendUsd', '0')::numeric
               + COALESCE(blob::jsonb->>'storySpendUsd', '0')::numeric), 4) AS "totalUsd"
FROM mc_tasks
WHERE COALESCE(blob::jsonb->>'ownSpendUsd', '0')::numeric > 0
   OR COALESCE(blob::jsonb->>'storySpendUsd', '0')::numeric > 0
GROUP BY 1
ORDER BY 5 DESC
