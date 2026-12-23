-- tables: mc_tasks
-- Live cards actually burning model spend, hottest first. The operator's
-- answer to "what is the model bill doing RIGHT NOW" (2026-12-23: a story
-- ground 40+ verification passes before anyone noticed; this makes that
-- visible in one glance).
SELECT id AS "id", title AS "title", status AS "status",
       assigned_to AS "assignedTo",
       COALESCE(blob::jsonb->>'teamId', '') AS "teamId",
       COALESCE(blob::jsonb->>'budgetUsd', '0')::numeric AS "budgetUsd",
       COALESCE(blob::jsonb->>'ownSpendUsd', '0')::numeric AS "ownSpendUsd",
       COALESCE(blob::jsonb->>'storySpendUsd', '0')::numeric AS "storySpendUsd",
       COALESCE(blob::jsonb->>'ownSpendCalls', '0')::int AS "calls",
       updated_ms AS "updatedAt"
FROM mc_tasks
WHERE COALESCE(blob::jsonb->>'ownSpendUsd', '0')::numeric > 0
   OR COALESCE(blob::jsonb->>'storySpendUsd', '0')::numeric > 0
ORDER BY COALESCE(blob::jsonb->>'ownSpendUsd', '0')::numeric DESC,
         COALESCE(blob::jsonb->>'storySpendUsd', '0')::numeric DESC
LIMIT 60
