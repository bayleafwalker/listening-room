# LR-T08 · When should the editor leave a motion alone?

[Phase transfer and abstention](phase/README.md) compares five methods on
six new procedural paintings. The read-only inspector and archived study
are separate from the frozen trial.

**Keep the trained critic advisory.** It chose every available reference
repair, as did the brief-aware rules and a blind Jev-style reviewer. Its
only advantage over those rules came when no clean option was available.
Even then it took three bad options. This is a technical recovery trial.
No artist has timed a correction session or approved these recommendations.

## The three rooms

| Painting | Local motion | Delayed light |
| --- | --- | --- |
| [Pilvitelakka](plates/pilvitelakka.png) · [brief](plates/pilvitelakka.json) | Rain crosses the approach. Eleven amber lenses lead right to a winch. | Hanging lantern to wet deck, 650 ms |
| [Kuonapaja](plates/kuonapaja.png) · [brief](plates/kuonapaja.json) | Molten metal falls as sparks rise. | Work lamp to iron floor, 350 ms |
| [Syvänne](plates/syvanne.png) · [brief](plates/syvanne.json) | Air rises behind glass. Eight cyan console lights run left. | Hatch beacon to standing water, 500 ms |

![Pilvitelakka, a mountain airship dock above the clouds](plates/pilvitelakka.png)

![Kuonapaja, the foundry at the end of the tunnel](plates/kuonapaja.png)

![Syvänne, a pressure door beside the observation window](plates/syvanne.png)

For each painting open its PNG in **Scene editor → New from PNG or JPEG**
and load the matching JSON in **Author**. Build from regions and switch
between Cue and Quiet. The three original ImageGen stills were registered
through the standard median-cut importer at their native sizes, 1938 or
1939 by 811, with up to 256 colours. The registered PNGs are the replay
inputs. Artwork follows the repository's [CC0 terms](../../LICENSES/CC0-1.0.txt).
All three first layouts passed review and audit. No existing room changed.

## The result

Each method saw the same four possible programs per case and could decline
all four. Each material had eight repairable faults, one clean incoming
program and one case without a reference option. An exact choice recovers
the reference loop or correctly declines an all-faulty set. The shared
technical audit can refer a choice back to the artist. It cannot pick a
runner-up. The table shows both stages to distinguish deliberate abstention
from a veto.

| Method | Exact before audit /60 | After /60 | Repaired /48 | Clean kept /6 | No solution referred /6 | Vetoes | Wrong choices after audit |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Trained critic | 57 | 57 | 48 | 6 | 3 | 0 | 3 |
| Jev-style blind LLM | 54 | 56 | 48 | 6 | 2 | 2 | 4 |
| Brief-aware rules | 54 | 54 | 48 | 6 | 0 | 0 | 6 |
| Graph refinement | 37 | 39 | 34 | 3 | 2 | 8 | 15 |

| After audit | Pilvitelakka /20 | Kuonapaja /20 | Syvänne /20 |
| --- | ---: | ---: | ---: |
| Trained critic | 19 | 19 | 19 |
| Jev-style blind LLM | 19 | 18 | 19 |
| Brief-aware rules | 18 | 18 | 18 |
| Graph refinement | 13 | 11 | 15 |

The two extra correct referrals for the LLM and graph came from the common
veto. Neither voluntarily declined. Graph changed two clean inputs for the
worse and referred one. The other three preserved all six. As a context
check, keeping a technically passing input and otherwise taking the first
passing option recovered 12/60. That policy has no preference ordering.

The native checks passed 179/240 alternatives. **Zero protected pixels**
were written across the 240. All three deliberately injected writes were
vetoed. Those controls also crossed a guide. A separate regression protects
a single existing in-guide pixel in each painting and requires protection
to be the sole reason for rejection.

### What the aggregate conceals

The [single-option analysis](results/diagnostics.json) applies each
threshold to all 240 alternatives. Each local method retained all 54
references. Of the 186 corruptions, 16 cleared both learned and technical
checks, 49 cleared rules and technical checks, and 61 cleared graph and
technical checks. A choice ballot cannot supply a per-option threshold.

* All 16 learned misses were phase fractures. One section of a path played
  out of step while most immediate neighbours still travelled together.
  The critic missed 16 of 31 such candidates. Scores near one can be wrong.
* Removing the reference from each of the 54 solvable sets after scoring
  made the trained critic decline 41, rules 16 and graph 9 before audit.
  This exploratory check reuses scores. It adds no independent samples.
* Every one of the graph's 23 wrong raw choices was a hard-edged pulse.
  A good phase field can coexist with an abrupt brightness change. Nine
  graph decisions had margins below 0.00001. On Python 3.13.5, NumPy 2.2.4
  and Pillow 11.1.0 all 240 motion hashes and 60 cards reproduced, along with
  every learned and rule choice. Graph switched q052 and q059 from A to B,
  losing one and gaining one under the recorded audit. Treat near ties as
  uncertain. The table preserves the original run.

### Inspect a disagreement

The [viewer](viewer.html) is a template. Build the self-contained page
below. Select A–D, enlarge a detail and use the frame controls. Lock a blind
choice or skip to reveal the four audited recommendations. In the viewer
only, A always means incoming. Pass means the author should intervene.
Three illustrative examples were selected **after** scoring.

| Case | What to watch |
| --- | --- |
| q004 · Pilvitelakka | Compare the hard switch in the mooring lamps with the eased wave. Graph ranks the two within 0.000000005. |
| q023 · Kuonapaja | The pour has no clean option. The model declines. Graph picks a flash and gets vetoed. |
| q029 · Syvänne | Look at the bubbles around rows 228 and 334. The reference is absent and every method still selects a fault. |

Reviews are local until exported. Visible time includes pauses and ends on
locking the choice. This preview exercise cannot measure editor labour.
The exported JSON identifies the exact viewer payload and which options
were visited. Reloading clears unsaved reviews. During validation, 192 frame
checks per viewport matched native RGBA on desktop and phone Chromium,
covering 12 programs and both branches. Automated interaction timings are
excluded from human evidence.

## How the experiment works

[Protocol](protocol.md) · [weights](model.json) · [slates, decisions, vetoes and hashes](results/cases.json) · [summary](results/summary.json) · [CPU measurements](results/cpu.json)

1. [Train](train.py) on 216 synthetic backgrounds with eight loops each,
   including a reference and seven corruptions. Keep whole seeds together.
   A separate 60 synthetic groups select the threshold. No artist decisions,
   prior rooms or new test paintings enter either partition. The 1,728 fit
   and 480 calibration loops use the real 96-frame renderer. Calibration
   retained 60/60 clean and flagged 420/420 damaged loops at 0.93.
2. [Measure](signal_features.py) the sparse RGB time series, registered
   ground, target material, travel direction, contrast, spectrum, spatial
   coverage and 16 aligned samples of pulse shape with their dispersion.
   A 69-input, 16-unit tanh network has 1,137 fitted weights and biases.
   Training uses balanced binary cross-entropy, Adam and fixed seeds.
   The output is a ranking score. Its scale has no probability guarantee.
   It sees the compiled footprint and brief, with no phase ordering,
   plate identity, intervention labels or technical verdicts.
3. [Build](study.py) new native programs. Vary target colour, opacity, speed,
   motion seed and clock origin. Benchmarks cover reversal, cadence, weak
   contrast, colour, abrupt pulses, gaps, local phase jumps and local reversal.
   The last two were absent from training and calibration. Compare against
   one injected clean program per solvable case. The four-option sets with
   no solution all use fracture, local reversal, snap and hue. Image families
   are held out. The positive recipe is shared with training, so an unusual
   but legitimate hand-authored motion could still score poorly.
4. [Rules](rank.py) use rate, direction, phase continuity, coverage, colour
   excursion and smoothness. The [graph](graph.py) transports observed
   Fourier phase over neighbours at one and four rows or over pooled lamp
   lenses. Three anchored passes refine the estimated field. Both score
   fixed options, with no edits to an option during selection.
5. The [anonymous cards](results/packet.json) supply the target and nine
   summary fields per option to a typed Choice question. Two fresh GPT-6
   agent contexts independently handled q001–030 and q031–060 respectively,
   with the question and their cards only. One ballot per case, no second
   votes. [Saved choices](results/blind.json) permit exact score replay.
   This arm tests the Jev-style decision interface. No live Jev inference,
   credentials, provider usage or charge was recorded. Local methods have
   richer pixel data, so compare pipelines rather than model capacity.
6. Recompile all alternatives, check every local tick, audit lamp
   contributions and check active and quiet cue histories, including
   off-grid points. [Score](compare.py) both before and after the veto.
   A digest binds the ballot to its exact questions and evidence.

The original run used Python 3.12.16, NumPy 2.3.5 and Pillow 13.0.0 on CPU.
Independent fits with four and two workers produced byte-identical model
files here. Per candidate, measured process CPU averaged 351 ms for native
render and observation, 21.6 ms for shared feature extraction and 0.34 ms
for the fitted head. Rules took another 0.78 ms with shared features. Graph
took 11.5 ms directly from observations. The separate review and audit took
about 1.42 CPU seconds per candidate. These components exclude proposal setup,
LLM calls and human time. Cache rendered observations before optimising the
small network.

## A separate test for the missed phase break

After seeing the failures, [a diagnostic](boundaries.py) looks at pairs of
vertical neighbours. It reports an image row if at least two links and 30%
of supported links deviate by more than one sixth of a turn from the expected
step. It ignores unmeasurable links. The cue, player, four methods and original
results remain unchanged.

On the same three paintings, 24 new seeds across the four vertical materials
gave [96 additional loops](results/boundaries.json). The diagnostic localised
both edges exactly on 24/24 jumps of 0.34 turn. The critic flagged 1/24.
Neither flagged any of the 24 whole-loop rotations, 24 gradual drifts or
24 smaller breaks of 0.125 turn. The small breaks are a known blind spot.
This check assumes a vertical stream and enough same-column support. Test
curved motion, authored discontinuities and new paintings before adoption.

## Replay locally

From the repository root with Python, NumPy and Pillow. Use a fresh folder.
The first three commands after setup work from committed evidence.

```sh
lab=experiments/lr_t08
out=$(mktemp -d)
export OPENBLAS_NUM_THREADS=1
python3 "$lab/ballot.py" "$lab/results/packet.json"
python3 "$lab/compare.py" "$lab/results" "$lab/results/blind.json"
python3 "$lab/diagnostics.py"
python3 "$lab/train.py" "$out/model.json"
cmp "$out/model.json" "$lab/model.json"
python3 "$lab/study.py" "$out/run" --workers 5
python3 "$lab/compare.py" "$out/run" "$lab/results/blind.json"
python3 "$lab/showcase.py" "$out/run" "$out/review.html" "$lab/results/blind.json" q004 q023 q029
python3 "$lab/boundaries.py" probe "$out/run/projects" "$out/boundaries.json"
python3 tests/run_suites.py tests/test_listening_lr_t08_*.py
```

The trial always reads the committed checkpoint. A changed packet requires
fresh ballots. Platform arithmetic can change weight bytes or tiny rank
margins. Compare raw motion hashes and decisions separately. To check a
compatible 96-tick authoring pack read-only, run the following.

```sh
room="$out/run/projects/syvanne"
python3 "$lab/critic.py" "$room/runs/layout/final/painting" "$room/brief.json"
case="$out/run/demo/syvanne"
python3 "$lab/boundaries.py" inspect "$case/A/painting" "$case/brief.json"
```

The model covers six kinds of sparse material. It cannot judge the painting
as a whole, dense ripples, event choice or taste. Technical checks remain
authoritative. To stop the trial, remove its private output directory.
No model runs in the editor or player and no project is published.

[Completed live replay and offline verification](results/jev-live/v1/README.md). The 60-call budget is exhausted. Do not repeat the historical commands below.

### Optional real Jev replay

Use the [pinned AgentOps client](https://github.com/bayleafwalker/agentops/blob/1423df7e6e10b765c886c678f4db526523736b8a/scripts/jev_client.py)
on the operator's Unix workstation with its normal key configuration. Only
the live command sends material cards to the provider and can incur charges.
No image, path, incoming option, run ID, oracle label or artist record is
sent. The client file is checked by SHA-256. A fake result is rejected.
Use an existing writable output directory. Set AGENTOPS to the absolute path
of the pinned checkout.

```sh
client="$AGENTOPS/scripts/jev_client.py"
packet="$lab/results/packet.json"
python3 "$lab/ballot.py" "$packet" --live --client "$client" --max-calls 1 --out "$out/live.json"
python3 "$lab/ballot.py" "$packet" --live --client "$client" --max-calls 59 --out "$out/live.json" --resume
python3 "$lab/compare.py" "$lab/results" "$out/live.json"
```

Each accepted answer gets an atomic checkpoint. Use the same packet file
and output when resuming. An interruption between a provider accepting the
request and the local write can cost a repeated request. Only complete live
ballots score, under a separate Jev-live label.

**Promotion remains open.** Use new paintings and alternative generators
with real author corrections, errors of omission and multiple valid styles.
Randomise rules alone versus rules with critic advice. Measure time to an
accepted edit including rejections, idle intervals and mistakes on clean
inputs. Preserve the existing static protection and manual rollback.
