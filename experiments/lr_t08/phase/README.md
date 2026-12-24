# LR-T08 · Phase transfer and abstention

**Keep manual review.** On this panel, adjacent links reached exactly the
same decisions as the multiscale graph. Both located 24 of 72 injected
faults and referred the other 48 without a location. Both also referred
half the legal loops. Neither the trained score nor the original graph
score is a safe gate for local phase edits.

![Two versions each of viaduct flow, pine rain and lantern embers](plates.png)

The [protocol](protocol.md) was committed before scoring at
67f9032dae2187ae5f23fdf87d5d1b21b33eb8ae, based on e209300. All six
paintings are new procedural indexed studies. Each column is one family.
They share a motion generator, with one material per family. Geometry,
painting and material effects cannot all be separated. The 144 loops
are repeated probes on six plates, not 144 independent sources.

## Results

| Method | Fault flags /72 | Fault clear | Fault abstain | Exact pair /72 | False flags /72 legal | Legal clear | Legal abstain |
|---|---:|---:|---:|---:|---:|---:|---:|
| Original rows |33|39|0|7|18|54|0|
| Frozen trained critic |16|56|0|n/a|25|47|0|
| Original refined graph |0|72|0|n/a|0|72|0|
| Adjacent only |24|0|48|24|0|36|36|
| Multiscale |24|0|48|24|0|36|36|

A flag requests scrutiny. A clear result on a fault is a miss. Abstention
withholds judgment and costs review time. Exact means both upper rows and
no others. The two global scores supply no position. A low score counts
as a flag, separate from a detector declaring insufficient support.

| Condition (24 each) | Row flags | Trained flags | Original graph flags | Multiscale flags | Multiscale abstentions |
|---|---:|---:|---:|---:|---:|
| Rotation |6|0|0|0|12|
| Gradual drift |6|1|0|0|12|
| Intentional pulse |6|24|0|0|12|
| 0.125 turn |6|2|0|12|12|
| 1/3 turn |21|14|0|12|12|
| 0.125 on a third of lanes |6|0|0|0|24|

The trained critic treated every legal square pulse as suspect. Its
original training included snap as a defect. The original graph's minimum
score was 0.829188, above its 0.65 cutoff even with local slips. Row
flags on small slips did not locate an exact pair. All seven exact row
results came from large slips.

Both localisers handled the full-width slips on straight and curved
paths. Each withheld judgment on every crossing, occlusion and partial
slip. Crossings swap neighbouring lanes. Occlusion removes seven rows
around the first boundary, so exact recovery there is deliberately
underdetermined. The multiscale arm recovered eight loops per family.
On disposable copies, 24/24 attempted corrections matched the intact
reference across all 96 ticks. **48 faults remained, 0/72 legal loops
changed and zero protected pixels changed.** No legal loop triggered an
edit, so this measures the policy's restraint, not the safety of a forced
edit. The other arms never edit.

## How to reproduce

From the repository root in the pinned Nix development shell, offline

```sh
set -eo pipefail
lab=experiments/lr_t08
python3 "$lab/phase/evaluate.py" | cmp - "$lab/phase/evidence.json"
python3 "$lab/phase/preview.py" > /tmp/lr-phase-preview.png
python3 "$lab/replay.py" | cmp - "$lab/results/jev-live/v1/paired.json"
python3 tests/run_suites.py tests/test_listening_lr_t08_*.py
```

[Evidence](evidence.json) includes raw case decisions, scores rounded
after classification, seeds, intended edges, full-loop RGBA SHA-256
before and after, reference hashes and family, geometry and condition
splits. Omitted counts are zero. The initial result was reproduced
byte-for-byte after strengthening the protection check to derive the
allowed mask independently from the registered layout.

The native renderer encodes each row as a permutation of 24 phases.
A lane offset permutation varies the start, then a band shifts all or
eight lanes. The partial shift preserves the permutation because the
affected phases are a residue class modulo three. Only row-major
composite samples, base colours, positions and brief enter the scorers.
The new graph subtracts expected travel from signed Fourier phase
changes on nearest neighbours at distances 1, 2 and 4. It requires a
majority at each scale and opposite jumps cancelling within 1/48 turn.
A short-band regression test exercises a case where longer links veto
the adjacent proposal. The benchmark showed no incremental gain.

For a matching 96-tick, 24 fps native pack and brief, run
`python3 experiments/lr_t08/phase/review.py PAINTING BRIEF.json`.
This read-only inspector supports vertical cycle tracks. Other kinds
return unsupported. The repair simulator depends on the fixture's row
encoding and is never applied to user packs.

Next test identity-preserving links at crossings and explicit visibility
on independent artist material with declared pulse intent. Keep timing
and rejection tracking in T07. Do not tune on this panel. Revert the
phase PR to remove this study. No player, checkpoint or live service
changes are needed.
