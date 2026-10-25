# Quality Protocol - Details

Deep material that was moved out of the main skill body to keep it under the 150-line cap.

## Composes With

- `plan-then-act` — the action layer of this protocol
- `constraint-then-solve` — the reasoning layer of this protocol
- `verify-first` — adds triangle verification to the whole flow
- `prompt-discipline` — applies the same rules at code level

## Verification

After applying: confirm each of the 7 steps appears in the response in order, and the final output includes the constraint-by-constraint self-verify line.


## Anti-patterns

- Running every discipline on a one-line change.
- Claiming a constraint passed without evidence.
- Re-asking for approval the user already gave.

## Verification Checklist

- [ ] One entry discipline is named.
- [ ] Each binding constraint has pass, fail, or unverified.
- [ ] The report separates changes from checks.
