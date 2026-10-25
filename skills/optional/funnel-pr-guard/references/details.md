# Funnel PR Guard - Details

## Funnel step vocabulary

Name the step in the product funnel that the change is supposed to move:
acquisition, activation, retention, referral, or revenue. A PR that touches
landing, auth, onboarding, or pricing must state the step and the expected
direction: which metric, up or down, and by roughly how much.

## Measurement example

| Field | Example |
|---|---|
| Funnel step | activation |
| Surface | onboarding checklist |
| Metric | share of new accounts completing step 2 |
| Expected move | +3 points within two weeks |
| Instrumentation | event `onboarding_step_completed` with IDs only |
| Rollback | feature flag `onboarding_v2` off returns the old flow |

## Anti-patterns

- Merging a funnel change without stating the metric you expect to move.
- Including free-text content in event metadata.
- Changing the UI without adding tracking and a rollback plan.
- Claiming a lift from a before/after with different traffic sources.

## Verification Checklist

- [ ] Funnel step and expected metric move are named in the PR.
- [ ] Events contain IDs and names only, no user content.
- [ ] A rollback flag exists and names the old behavior.
- [ ] The measurement window and comparison source are stated.
