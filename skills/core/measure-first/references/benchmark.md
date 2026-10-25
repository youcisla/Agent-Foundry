# Benchmark rules

## Benchmark rules

- Warm up, then drop the first measured sample.
- Separate wall time from provider-reported time.
- Key by model, load bucket, and format version.
- Refresh the baseline with an explicit command; review the diff.
- Store the sample count beside every average.

## Regression gate

A regression requires BOTH a ratio above 1.05 and an absolute delta of at
least 0.8 ms. Two thresholds keep noise on fast calls from failing a build
while still catching a real doubling of a 2 ms path.

~~~python
regressed = after / before > 1.05 and after - before >= 0.8
~~~

## Baseline lifecycle

| Action | Command | Evidence recorded |
|---|---|---|
| Refresh | explicit refresh flag | row count and timestamp |
| Review | diff current vs baseline | keys added, removed, changed |
| Fail build | fail mode exit | regression ratio and delta |
| Warn only | fail mode warn | same numbers, non-blocking |

Without a recorded baseline the gate is a claim, not a measurement.

## Threshold rationale

The ratio threshold catches proportional regressions; the absolute delta keeps
sub-millisecond noise from failing unrelated changes. Both must trip before a
build fails, so a noisy laptop run cannot block a release. When a baseline is
missing, the gate reports "unmeasured" instead of passing silently.
