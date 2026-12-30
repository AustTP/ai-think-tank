"""Typed contracts for the three work objects that cross stage boundaries.

A backlog request becomes a work card, which becomes a task. Every hop is a
whitelist copy. A field omitted from one whitelist disappears silently, and
the consumer downstream then "cannot find" a value the producer wrote. These
contracts make the field set explicit and checkable in one place:

  backlog_request  -- state['backlogRequests'] entries (the asking layer)
  work_card        -- state['workQueue'] entries (the scheduling layer)
  team             -- state['teams'] entries (the owning layer)

The module is pure data and pure helpers. `project` is the whitelist used by
the queue builder; `validate` reports fields a producer forgot or an unknown
field a downstream reader would ignore. It never mutates its input.
"""
from __future__ import annotations

_WORK_CARD_FIELDS = (
    'title', 'room', 'instructions', 'userStory', 'acceptanceCriteria', 'never',
    # The reissue handoff note (multi-run continuation, DEV-259 family,
    # 2026-12-15): a re-issued card carries the previous run's note (the
    # next unread offset, the tally so far) so the next claimant continues
    # the sweep instead of restarting it.
    'note',
    'pair', 'notBefore', 'priority', 'sizeEstimate', 'goal', 'projectLabel',
    'research', 'taskType', 'villageId', 'ownerTeamId', 'ownerProductId',
    # Shared tenancy (2026-12-24): the card's owning-customer stamp
    # (resolved from the assignee's bank binding at queue_work) survives
    # the queue round trip so the task-surface gate can hide one renter's
    # cards from another renter's workers. collabCustomers names every
    # participating customer on a cross-renter card (slice 3): their
    # workers see it and are eligible to claim it.
    'ownerCustomer', 'collabCustomers',
    'deliverable', 'resourceClass', 'wordLimit', 'approvedTools', 'skillReview',
    'distill', 'distillSince', 'budgetMs', 'sourcePaths', 'reportPath',
    'assignedTo', 'reissueOf', 'attempts', '_pauseParks', '_unreachableBy',
    '_reassignedTo',
    'directedTo', 'issueKey', 'githubRepo', 'requestId', 'sequence', 'templateId', 'incident',
    'directRoute', 'teamId', 'sprintId', 'adversarialTaskId', 'featureId',
    'backlogItemId', 'productId', 'wikiPageIds', 'reviewOf', 'parentTaskId',
    'bestEffort', 'reviewAuthorId', 'checklist', 'pipelineStep', 'kbClass',
    'standingTaskId', 'dependsOn', 'phase', 'phaseIndex', 'shadow', 'budgetUsd',
    'budgetBand', 'moonshot', 'lane', 'playerAuthored', 'attendees',
    'facilitatorId', 'mandatory', 'description', 'screen',
    'optionalAttendees',
    # A scheduled item's feature marker (scheduled:<id>) -- distinct from
    # featureId -- survives the queue round trip so the failure breaker's
    # sweep (165) can attribute the card's refusal/abandonment/budget rows
    # and completed rows to the item (ELI-5/6, 2026-12-16: the marker was
    # dropped at every mint leg and the digest scan's churn was invisible
    # to the breaker for its whole life).
    'feature',
)

WORK_CONTRACTS = {
    'backlog_request': {
        'collection': 'backlogRequests',
        'required': frozenset({'id', 'filedBy', 'title', 'filedAt', 'status'}),
        'optional': frozenset({
            'room', 'reason', 'goal', 'breakdown', 'priority', 'teamId',
            'shared', 'villageId', 'awaitingSplit', 'playerConstraints',
            'ownerProductId', 'issueKey', 'requestId', 'sourceRequestId',
            'createdForRequest', 'statusReason', 'acceptedAt', 'declinedAt',
            'decidedBy', 'featureId', 'splitFrom',
        }),
    },
    'work_card': {
        'collection': 'workQueue',
        'required': frozenset({'title', 'instructions', 'priority', 'taskType'}),
        'optional': frozenset(_WORK_CARD_FIELDS) - frozenset(
            {'title', 'instructions', 'priority', 'taskType'}),
    },
    'team': {
        'collection': 'teams',
        'required': frozenset({'id', 'name', 'directorId', 'members'}),
        'optional': frozenset({
            'purpose', 'createdAt', 'createdForRequest', 'villageId',
            'teamType', 'isAdmin', 'scrumMasterId', 'retiredAt', 'memberCount',
        }),
    },
}


def _spec(kind):
    try:
        return WORK_CONTRACTS[kind]
    except KeyError as exc:
        raise KeyError(f'unknown work-object contract: {kind}') from exc


def fields(kind):
    """All known fields for `kind`, required first, in a stable order."""
    spec = _spec(kind)
    required = sorted(spec['required'])
    optional = sorted(spec['optional'] - spec['required'])
    return tuple(required + optional)


def known(kind, field):
    """Whether `field` belongs to the `kind` contract."""
    spec = _spec(kind)
    return field in spec['required'] or field in spec['optional']


def validate(kind, obj):
    """Return {'missing': [...], 'unknown': [...]} for one work object.

    `unknown` names fields the contract does not carry across this boundary;
    a producer adding one without updating the contract loses that field.
    """
    spec = _spec(kind)
    present = set(obj or {})
    return {
        'missing': sorted(spec['required'] - present),
        'unknown': sorted(present - spec['required'] - spec['optional']),
    }


def project(kind, obj):
    """Whitelist-copy `obj` onto the contract's field set.

    Missing optional fields stay absent (they are not invented as None);
    every other field is copied verbatim. This is the single whitelist the
    queue builder uses, so adding a field to the builder requires adding it
    to the contract first.
    """
    result = {}
    for field in fields(kind):
        if field in (obj or {}):
            result[field] = obj[field]
    return result
