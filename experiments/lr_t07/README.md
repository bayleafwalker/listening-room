# Nine studies · LR-T07

[Human study and facilitator instructions](human/README.md) are ready for
intake. Its separate rehearsal contains no human votes or timings.

Three new paintings, three independently constructed motion scores per
painting and a judge that can propose local edits. The input is an approved
indexed still. The output is a folder the existing scene editor can open.

**Start with a direct visual proposal and check it with deterministic rules.**
Layout rules worked well for broad rain. The direct author made more convincing
bubbles and a better-shaped pool of light. Fit a reference when a specific
motion is worth reproducing. The strongest lesson came from the runway.
Every version moved in the right direction at pixel scale. Both model reviewers of
the first sample sheets struggled to follow the lamps.

### Sadevuoro

![A wet platform with a lantern above a puddle](plates/sadevuoro.png)

The rain falls in front of trees. A warmer lantern breaks into orange
reflections on the platform. Keep the timber support still.

### Lasisyvyys

![A dark aquarium gallery with kelp, small bubbles and a brass maintenance light](plates/lasisyvyys.png)

Bubbles rise beside an existing chain of highlights. A maintenance lamp
warms a copper pipe. Preserve the column between the wall and the tank.

### Varjokuu

![A row of cyan lights below a violet crescent planet and a red docking lamp](plates/varjokuu.png)

A chase moves east along nineteen runway lights. A red docking signal
illuminates the awning. Preserve the dark vertical support beside the tower.

## Run it

For exact verification of the archived pilot, use the original renderer.
The verifier binds every pixel module by digest. The registered-artwork
renderer postdates the trial. From a checkout with the historical Git
objects, enter a disposable worktree first.

```sh
git worktree add --detach ../listening-room.worktrees/pilot-audit a3a2e2bb6657abb59a7d84c3354fdb60ec978f47
cd ../listening-room.worktrees/pilot-audit
```

From that repository root, use the development environment with Python,
NumPy and Pillow. No provider, network access, weights, GTK display or
audio service is needed for the replay. Use fresh destinations.

```sh
lab=experiments/lr_t07
work=$(mktemp -d)
export OPENBLAS_NUM_THREADS=1
python3 "$lab/trial.py" "$work/study"
python3 "$lab/verify.py" "$work/study"
python3 "$lab/challenge.py" "$work/study" "$work/controls.json"
python3 "$lab/lamps.py" "$work/study" "$work/lamps"
python3 "$lab/viewer.py" "$work/study" "$work/studies.html" --lamps "$work/lamps"
```

Open `studies.html` in a current browser. Compare A, B and C at a fixed
instant, change the zoom or switch between Cue and Quiet. Step through the
first attempt and reviewed result on Varjokuu. Change to **Lamp follow-up**
for the later experiment. **Export decisions** saves a local JSON file with
the order, preferences, notes and whether methods had been revealed at
selection. Decisions stay in memory until export. The page makes no network
requests. Names are visually hidden, and the mapping is visible in the source.

To continue in Listening Room, open **Scene editor…**, then the folder
`$work/study/varjokuu-layout/final/varjokuu-layout`. Choose **Review… →
Replay…** and select `$work/study/varjokuu-layout/review.json`. Compare the
last revision with step zero. The first and final folders deliberately share
an id and have separate parents. **Save copy…** installs a new personal id.
Open `$work/lamps/varjokuu-direct` and the adjacent `varjokuu-direct.json`
to inspect the halo edit. Returning to the original folder restores the
earlier score. No experiment changes the shipped catalogue.

```sh
python3 tests/run_suites.py test_listening_lr_t07_trial test_listening_lr_t07_judge \
  test_listening_lr_t07_reference test_listening_lr_t07_challenge test_listening_lr_t07_lamps
LR_T07_RUN="$work/study" scripts/listening-dev.sh probe "$work/gtk" listening-t07-comparison
python3 scripts/pixel-scene.py export "$work/lamps/varjokuu-direct" "$work/runway.mp4" \
  --time-ms 0 --duration-ms 16000 --branch active
```

## What was compared

The [composition plans and prompts](briefs/layouts.json) preceded image
generation. One original painting per brief was generated with ImageGen.
Sharp 0.35.6 used nearest-neighbour cover resizing to 1720 × 720, a
256-colour indexed PNG and 0.72 dithering. The registered plates are the
reproducible starting point. The artwork follows the repository's
[CC0 terms](../../LICENSES/CC0-1.0.txt).

All three methods received the same registered painting, [coarse
landmarks](briefs/landmarks.json), motion direction, cue requirements and
palette hints. The layouts provided the composition for every arm. This
controls for illustration quality and also gives the other arms some of
the benefit of advance planning. The comparison covers animation authoring
on a fixed plate. It cannot rank end-to-end image generators.

| Method | What produced attempt one | What replay measures |
| --- | --- | --- |
| [One-shot](direct.py) | A vision and language model inspected the three paintings and emitted the three programs in one source write without seeing candidate renders or scores | Execution of that frozen proposal. Replaying does not call the model again |
| [Layout first](layout.py) | Registered guide rectangles and material-specific rules. Stratify the rain, find a glint in the water, locate cyan diodes, then estimate warm colour cuts | Deterministic analysis and compilation of the prescribed materials |
| [Reference fit](reference.py) | A fixed-camera simulation supplied a 96-frame quiet loop and a separate 65-sample light survey at 250 ms intervals with local motion frozen. The fitter sees sparse RGB observations, times and plate colours | Simulation and fitting. A temporal spectrum estimates cycle rate, phase sorting assigns palette positions, and measured onsets separate emitter and reflection |

The reference camera samples animated tracks, broad lighting areas and
background points. This favours recovery compared with searching a full
natural video. The fitter never sees track labels or the simulator's curve
parameters. Motion RGB root mean square errors over active pixels were
2.253, 1.862 and 0.853 levels respectively on the 0–255 scale. These
measure fidelity to each simulation. They cannot establish artistic merit.

Each score uses a 96-frame loop at 24 fps under a 16-second history.
The active branch raises the source at four seconds, reaches full strength
at five, holds until nine and fades by eleven. The linked surface follows
half a second later. The quiet branch omits the cue. Every method uses the
same clock, event wiring, two additive effects and 16 proof times on both
branches. These constraints keep the comparison narrow.

The [runner](trial.py) rotates method order, starts fresh Linux processes
and freezes every first proposal before running the batch judge. It
preserves the first and final program, ordered attempted changes including
rollbacks, two sets of render hashes, diagnostics and timing. All three
plate families are reserved as evaluation examples in the exported corpus.
Talvisatama and Kipinäkoski were excluded. These new plates were visible
during authoring. They are held out of training, with no claim of
unseen-scene generalisation or independence from the benchmark design.

## Results · 24 December 2026

| Approach | Passed first | Repairs kept | Passed audit | Mean light mask F1 | CPU seconds per technical pass |
| --- | ---: | ---: | ---: | ---: | ---: |
| One-shot | 3/3 | 0 | 3/3 | 0.970 | 2.34 |
| Layout first | 2/3 | 1 | 3/3 | 0.925 | 2.22 |
| Reference fit | 2/3 | 1 | 3/3 | 0.950 | 3.01 |

The two first-attempt failures occurred on Varjokuu. Both methods covered
too much wall around the signal. Their source precision increased from
0.674 to 0.887 after a bounded contour adjustment. The layout score also
put a row of pixels beyond the motion corridor. Clipping restored precision
from 0.857 to 1.000. All nine retained scores passed the separate time
audit with zero protected addresses and zero visible changes in the
protected rectangle. This does not certify every static object in the art.

| Scene | Method | Build CPU ms | Judge + audit CPU ms | Render p95 ms | Peak MiB | Pack KiB | Moving pixels | Source P/R | Spill P/R |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| Sadevuoro | One-shot | 26.3 | 2,716.7 | 5.78 | 97.8 | 839 | 4,811 | .988/1.000 | .979/.966 |
| Sadevuoro | Layout | 42.3 | 1,921.3 | 2.56 | 103.2 | 858 | 10,128 | .893/.991 | .954/.946 |
| Sadevuoro | Reference | 910.3 | 2,333.2 | 2.60 | 146.2 | 827 | 6,984 | .895/1.000 | .963/.995 |
| Lasisyvyys | One-shot | 18.3 | 2,282.0 | 3.38 | 94.7 | 814 | 3,620 | .998/.969 | .984/.987 |
| Lasisyvyys | Layout | 14.4 | 1,752.3 | 1.52 | 93.5 | 772 | 2,304 | .827/1.000 | .853/.980 |
| Lasisyvyys | Reference | 453.0 | 1,703.8 | 2.23 | 97.1 | 768 | 2,064 | .894/1.000 | .964/.994 |
| Varjokuu | One-shot | 13.1 | 1,972.3 | 2.68 | 95.9 | 577 | 1,073 | .808/1.000 | .998/.978 |
| Varjokuu | Layout | 14.3 | 2,929.0 | 2.01 | 101.2 | 556 | 912 | .887/1.000 | .863/.945 |
| Varjokuu | Reference | 666.5 | 2,972.6 | 3.49 | 109.8 | 578 | 3,096 | .887/1.000 | .841/1.000 |

P/R means precision and recall at peak against [separately drawn scoring
boxes](briefs/scoring.json) and a warm-material predicate. F1 is the
unweighted mean of the six per-method harmonic means. The scoring boxes
are withheld from proposal functions. The repair loop has access to them.
A repaired spatial score is therefore a supervised correction result.
The separate time audit can still veto a repair.

Timing is one Linux run with Python 3.13.5, NumPy 2.2.4 and one OpenBLAS
thread. CPU seconds sum proposal, review including rejected edits, and
audit across all attempts, divided by technical passes. The figure excludes
illustration, model inference, preparation of the programs and annotations,
I/O, corpus export and the later lamp investigation. Memory is the higher
worker peak RSS. Render p95 measures process time over 96 seeks in the
active branch. The small CPU gap between direct and layout is insufficient
to choose a winner. We report the machine repair
count only. There was no human editing session or billing receipt. Those
fields are null. No financial or human time saving is established.

## How the judge reacts

The [judge](judge.py) has no method identifier as an input to its checks.
It renders all 96 local ticks and tests direction from the relative phase
of adjacent visible pixels. The sign matters. The magnitude changes with
wavelength. The minimum visible change is five channel levels. Motion needs
at least 24 in-region pixels, 90% precision, half the 16 longitudinal bands,
eight neighbour pairs per track and signed advance above 0.05. The seam
must stay within twice the interior p95 with a one-level floor. Adjacent
jump p99 must stay at or below 90.

The light checks use 14 instants per branch, plus 11 additional samples
per branch only on audit. The judge checks the branch prefix, quiet
baseline, light linkage, early spill, return to quiet, key transitions,
clipping and wrap. Each region needs at least 70% precision and 50% recall,
four levels of peak gain and at most 0.18 normalised envelope error. Any
address in the protected box fails, even if the change is invisible.

A repair may reverse or clip a path, rebalance phase, adjust opacity, change
a warm filter, shift or resize an existing contour, cut out protected art,
restore a binding or retime a ramp. Recompile and render after each pass.
Retain only a strict subset of failures or the same failures with lower
loss. Stop on success, regression, an invalid proposal, stagnation or three
passes. The final time audit never feeds back into the repair search.
Technical acceptance has no authority to install or publish a scene.

[Negative controls](results/controls.json) were run separately on the three
clean direct scores. All 15 faults were caught. Reversing motion, inserting
one protected address and starting the spill early led to nine exact
restorations. Three destroyed palettes were left unresolved. Three dips
between ordinary samples passed review and were vetoed by the time audit.
These are constructed tests of failure handling. They do not measure error
prevalence in the nine real proposals.

## Where the first judge fell short

Two independent model sessions saw anonymous rendered crops in a
[rotated order](blind.json). Motion samples were 250 ms apart. Light
samples compared rest and peak. Reviewers saw no method names, scores or
each other's assessments. Both used the same model family. Their choices
are correlated qualitative evidence. They did not watch long listening
sessions or measure fatigue.

| Painting | Review A | Review B | Reading |
| --- | --- | --- | --- |
| Sadevuoro | Layout, narrowly | Reference, narrowly | Both preferred these to the less legible rain of the direct version |
| Lasisyvyys | One-shot | One-shot | The small hollow rings read more clearly than dashes or streaks |
| Varjokuu | One-shot for lighting | One-shot for lighting | It retained more awning texture. Neither reviewer could follow the chase in any version |

The runway prompted a separate [lamp critic](lamps.py). Register 19 cyan
bulbs on the plate and measure surrounding luma over the whole quiet loop,
excluding the white cores. Fold traces at their strongest common frequency.
Measure the order of neighbouring peaks, concentration of their delays
and each peak above its own temporal median. Even 18 correct pairs out
of 18 can be nearly invisible.

| Method | Eastward pairs before | Weakest prominence before | After | Attempts | Eastward pairs after |
| --- | ---: | ---: | ---: | ---: | ---: |
| One-shot | 18/18 | 0.947 | 10.391 | 1 | 18/18 |
| Layout | 18/18 | 0.671 | 11.114 | 2 | 18/18 |
| Reference | 17/18 | 1.337 | 11.391 | 2 | 18/18 |

The first halo made the sequence legible but showed rectangular edges.
The revised rule adds two concentric tracks, 2,304 addresses in total,
outside the original paths. The outer track has half the inner opacity.
The critic tries 48%, 68% and 84% in order and requires a score increase of
0.10, at least 80% eastward pairs, coherence of 0.85 and a prominence range
of 10–36 luma levels. The original judge and audit retain veto power.

In a new anonymous comparison of six versions sampled eight frames apart,
both reviewers picked out all three revised chases and preferred the direct
version. The reference version still shows horizontal flares. The repeated
six-lamp group makes the wrap visible on a crop spanning seven lamps.
The wall spill in the layout and reference versions also merits manual review.
These thresholds were designed after seeing this plate. Qualify them on
other light arrays before enabling automatic repairs elsewhere.

## Evidence and next decision

The [original comparison](results/comparison.json), [fault runs](results/controls.json)
and [later lamp measurements](results/lamps.json) are separate. The first
and measured runs reproduced all nine programs and correction records byte
for byte. The [verifier](verify.py) checks the frozen implementation and
plate digests, re-renders 288 proposal/final pairs, reopens the final packs
and rebuilds the corpus. Runtime measurements will vary. A new renderer or
changed input needs an explicit evidence review.

Use direct proposals plus bounded checks for the next set of rooms. Use
layout rules where a material repeats and the desired shape is known.
Reserve fitting for measured or simulated motion whose timing matters.
Before training, collect actual correction sessions on fresh families.
Randomise exposure across reviewers, hold proof times fixed, include
rejected candidates, collect provider usage and price inputs, and measure
idle-inclusive edit time separately from compute. A simulation with clean
separated exposures leaves camera drift and coupled transients untested.
