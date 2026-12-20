# docs/change-lane.md publish verification

- Deliverable: docs/change-lane.md (staged byte-exact, re-written via tee this pass)
- Size and sha256 recorded below by the pipeline run:
3280 docs/change-lane.md
c95da80a1cd46e8e3539864f8c400e6a983b63f73b440bf7bd210eda17e1d152  docs/change-lane.md
# docs/change-lane.md — The Change Lane

## Purpose

The change lane is the only path by which a deliverable file or code change
enters the published tree. Every card that says "publish X through the change
lane" follows the same contract: stage, verify, gate, publish. This document
is the reference for that flow.
