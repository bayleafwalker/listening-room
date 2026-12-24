# Phase transfer protocol v1

Freeze before scoring. No new fitting or threshold selection. Use the existing
critic (0.93), graph (0.65) and vertical row detector without edits. The new
detector follows nearest visible neighbours at 1, 2 and 4 rows (one pixel
lateral allowance per row). Require a signed residual > 0.08 turn with
60% agreement at all scales, adjacent support of at least four, and
two opposite, cancelling edges. Refer gaps, weaker evidence (at least
25% at a candidate boundary), conflicts and unreliable signals. Never
bridge a hidden row. Test an adjacent-only ablation with the same gates.

Hold out three new procedural pixel-art families (viaduct flow, pine rain,
lantern embers), two compositions each. Cross straight, curved, intersecting
and occluded paths with legal rotation, gradual drift, intentional square
pulse, 3/24 and 8/24 turn band shifts and a 3/24 shift on one third of
lanes. Vary location and loop origin. Use real 96-tick composite samples.
No seeds, interventions, lane identity, source ordering or truth in scorers.
Count all 144 loops, including hidden boundaries. Unit of transfer is a
family. No inference about independent artists or human effort.

For each arm count flags on 72 faulty and false flags on 72 legal loops,
explicit abstentions separately on each, missed defects and exact boundary
sets (upper row, both edges, no extras). Global scores flag for review and
cannot localise. Report attempted edits separately. Only the multiscale
arm may propose a disposable correction by subtracting its inferred phase
between two edges. Compare all rendered samples against the pre-intervention
reference and count clean changes, restored faults and remaining mismatches.
Require identical protected pixels throughout. No production writes or
promotion. Publish failures even if a simpler method wins.
