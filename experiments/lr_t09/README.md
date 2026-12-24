# LR-T09 · Forecasting weather fronts

The [protocol](protocol.md) was committed before scoring. The automated
comparison is complete. Keep the existing schedules. The token model
cleared the narrow prediction gate but showed mixed results on calibration
and excessive activity. No player, pack, grant or production room changed.

| Method | Gap loss | Joint loss | Brier | Calibration error | Silent hour gap loss | Restraint passes |
|---|---:|---:|---:|---:|---:|---:|
| Timer | .34727 | .37660 | .10555 | .07668 | .23881 | 64/64 |
| Semi-Markov dwell | .28446 | .31392 | .08342 | .00947 | .06275 | 54/64 |
| Event tokens | .28097 | .30218 | .08252 | .01381 | .05680 | 52/64 |

Lower is better for the five predictive scores. The test set contains
1,024 events in 10,560 observed minutes across 256 recordings. Tokens beat
dwell on gap loss in 10 of 16 families. All 22 rejected hours exceeded
eight events. The timer repeats the same hour across seeds. Restraint
measures time between incidents including both boundary intervals. It
doesn't penalize repetitive schedules. There is no listener preference
result. The synthetic process explicitly depends on prior gap and
direction, so the token model has an advantage by construction.

## What runs

Each simulated station has a fixed incident rate and one silent recording.
Teacher forcing scores the observed next minute from its prefix. Multiplying
the hold probabilities up to each incident gives gap survival. A cut adds
only observed holds. Joint loss also scores direction. Calibration error
weights absolute bin differences by observed minutes. The timer targets
minute ten after the last incident and otherwise predicts hold, with
calibrated error mass only for scoring. Dwell uses level and age capped
at 15. Tokens add previous direction and whether the preceding wait was
at most eight minutes. Both estimate conditional frequencies with a
90 percent hold prior and tune prior weight on joint loss.

The model emits holds and signed steps. The lossless stream records each
wait in minutes, direction, sky reference and target level, then the
remaining quiet interval and END. Both worlds share this vocabulary.
The registered sky anchors a global weather change, without learned
local geometry or painting-specific dynamics. Levels map to 0, .5 and 1.
The initial clear override and subsequent steps expire one millisecond
after the hour. Native cyclic events continue underneath.

[Scores and every proposal](events/scores.json) include rejected seeds.
The independent decoder checks legality and restraint without method
labels. Seed zero passed first for each method. [Frozen events](events/events.json)
bind those three histories to two pack digests and branches each.
[Replay evidence](events/replay.json) binds the file hash to native
metadata and frame bytes across 104 seeks. Disposable authorities compare
ordered playback with reverse disconnected reads, unchanged siblings,
initial clear prefixes and expiry. Each revision changed pixels. The
checks sample boundaries and cycle seams, without continuous visual review.

## Reproduce from repository root

```sh
out=$(mktemp -d)
nix develop -c python3 experiments/lr_t09/run.py "$out"
diff -ur experiments/lr_t09/events "$out"
nix develop -c python3 experiments/lr_t09/replay.py "$out/events.json" > "$out/proof.json"
cmp "$out/replay.json" "$out/proof.json"
nix develop -c python3 tests/run_suites.py test_listening_lr_t09_events test_listening_scene_room test_listening_registered_room
```

Replay imports no predictor. Use the pinned environment and original
packs for exact comparison. Discard disposable outputs to return to
authored timers. Revert the research change to remove the harness.
Keep T07 effort and cost, hour-long human preference and promotion open.
