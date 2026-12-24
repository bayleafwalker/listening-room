# LR-T09 automated protocol v1

Research only, before T07 participant results. Use the existing two native
worlds for integration. Predict scene-wide weather fronts anchored at the
registered sky in one-minute steps. Start clear. Move one level up or down
on a three-level scale, at least three minutes between incidents.

Use reproducible synthetic station families 0–31 for fitting, 32–39 for
calibration and 40–55 once for evaluation, 16 independent recordings each,
cut at 20–60 minutes. Include quiet regimes and history dependence.
These are simulated sources with shared dynamics, never independent artist
holdouts. Score only observed minutes including terminal survival. Compare
a ten-minute triangular timer (soften for scoring), a learned state and
dwell hazard, and an autoregressive token model adding previous direction
and gap context. Select smoothing by calibration log loss only.

Primary outcome is gap negative log likelihood per minute in nats. Report
joint mark loss, event Brier and ten-bin absolute calibration error. Report
each test family. Stop at parity with either simpler method or worse Brier.
Stress a separate silent hour. Judge 64 generated hours per method without
method labels. Reject illegal histories, over eight incidents/hour or less
than ten contiguous quiet minutes. Report all failures. These engineering
limits are proxies for restraint, never evidence of preference.

Freeze the first passing seed per method on each native pack before replay.
Require byte-identical offline seeks, visible intervention, unchanged past
and isolated siblings. No automatic deployment. Real hour preference,
editor effort and promotion remain open regardless of scores.
