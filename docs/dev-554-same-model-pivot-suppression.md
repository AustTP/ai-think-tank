# DEV-554: Same-model tier-pivot suppression

Issue: [DEV-554 / #150](https://github.com/AustTP/ai-think-tank/issues/150)

## Behavior change

A tier transition whose destination model equals its source model is no
longer treated as a pivot. Previously the pivot recorder fired on the tier
change alone, so "moving" a bot to a different tier on the same model
produced a pivot event, inflated pivot counts, and dragged the observatory
trailing grade with noise that no human would act on.

## Rule

A pivot is recorded only when both of the following hold:

1. The tier changed, and
2. The destination model identifier differs from the source model
   identifier.

The comparison is exact equality on the resolved model strings (no
normalization or provider-prefix stripping); `gpt-4` and `openai/gpt-4`
are treated as different models, matching how the pivot recorder already
compares models elsewhere. A same-model transition is suppressed before
pivot events are recorded: it is skipped silently, produces no pivot
event, no log line, and no grade impact. Real model changes (including
real pivots to a new model on the same or a different tier) are
unaffected.

## Where the check lives

The suppression is implemented in the tier-pivot recording path, before
pivot events are emitted and before any counters or grades are updated,
so suppressed transitions are invisible to observatory aggregates rather
than being recorded and filtered later.

## Verification

Unit coverage for the classify-first logic ships with the companion code
card ("Implement classify-first logic in issue close handler" / the
same-model pivot filter): a same-model tier transition produces no pivot
event and leaves pivot counters unchanged, while a genuine model change
on a tier transition still records a pivot.
