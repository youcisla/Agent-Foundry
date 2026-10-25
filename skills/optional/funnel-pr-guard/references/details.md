# Funnel Pr Guard - Details

Deep material that was moved out of the main skill body to keep it under the 150-line cap.

## Anti-patterns

- Merging a funnel change without stating the metric you expect to move
- Including free-text content in event metadata
- Changing the UI without adding tracking and rollback plan


## Verification Checklist

- [ ] Funnel step is named in the PR.
- [ ] Events contain IDs and names only.
- [ ] A rollback flag exists.
