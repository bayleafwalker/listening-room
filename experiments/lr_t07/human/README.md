# LR-T07 · Blind correction-time and cost study

**Commissioned, awaiting real material and people.** No participants,
votes, human timings, genuine rejections or observed bills yet. Do not
rank methods on this rehearsal. The [protocol](protocol.md) was committed
at ad5c5f2 before the rehearsal on parent 18bf431. This is separate from
the [automated pilot](../README.md).

## What ran

[Rehearsal ledger](rehearsal.json) records 18 distinct preview digests
and editable endpoint hashes. Six original procedural plates cover two
greenhouses, two quarries and two observatories. The three inputs are a
simulated sparse path, native layout rules and fitted simulated motion.
All use the same brief, fixed 96 ticks at 24 fps and default three-pass
repair budget. The simulator derives the path and reference from layout
with different opacity. These correlated inputs exercise interfaces only.
The first wiring check used a recipe for direct. Switching to the required
path altered object ordering and endpoint hashes without changing pixels.
The ledger uses the path version. Registration compares image, brief,
baseline and attribution digests because independent project UUIDs differ.

All 18 passed native technical review. Every APNG frame was decoded and
compared with its native tick. The frozen lamp registration and score
were applied separately to both 19-beacon arrays over their local loops.
All six passed with 18/18 eastward pairs. Weakest prominence on both plates
was 11.830, 16.718 and 20.671 luma levels for path, layout and fit.
The arrays share a design. Human legibility and natural timing remain open.

## Rehearse offline

From repository root in `nix develop`, use fresh private paths outside Git.

```sh
set -eo pipefail
umask 077
lab=experiments/lr_t07/human
work=$(mktemp -d)
python3 "$lab/commission.py" init "$work/inputs"
python3 "$lab/commission.py" rehearse "$work/inputs" "$work/practice" | cmp - "$lab/rehearsal.json"
python3 "$lab/commission.py" verify "$work/practice"
python3 tests/run_suites.py tests/test_listening_lr_t07_*.py
```

The seeded rehearsal has 36 preview tasks and 18 editing tasks. Participant
folders contain the neutral instruction and either A/B/C animated PNGs
or a native pack. Practice tasks are visibly marked and the collector
refuses practice keys. Never convert practice into participant evidence.

## Commission the live block

A coordinator controls the key, sources and bills. A separate facilitator
receives only individual task folders and blank response templates. Use
a restricted, durable directory. Keep originals and bills private. Initialise
once, or reuse the already registered inputs on the study workstation.

```sh
umask 077
lab=experiments/lr_t07/human
state="${XDG_STATE_HOME:-$HOME/.local/state}/listening-room/lr-t07"
mkdir -p "$state"
inputs="$state/inputs-v1"
block="$state/block-v1"
test -d "$inputs" || python3 "$lab/commission.py" init "$inputs"
```

For each of the six project folders in `$inputs` supply the following.

1. `direct.json` is one independently authored sparse response to
   `request.json` and `painting/plate.png`. Use a path or strokes. Retain the
   first response, its origin and all generation attempts. No inference
   is started by these scripts.
2. `frames/` holds 96 opaque registered PNGs in lexical order, 000–095.
   Use rights-cleared natural motion fitted to the brief's region at the
   plate's dimensions. Preserve the still outside the guide. Record the
   source, registration and permission privately. The native fitter checks
   static witnesses, dimensions, contrast and periodicity. It cannot
   authenticate natural origin. A capture that cannot be registered is
   a blocked input, never a reason to substitute rehearsal frames.
3. `intake.json` records attestations and measured generation costs. Replace
   placeholders below and set the booleans only after verifying them.
   Use total actual micro-euros across all attempts, not list prices.
   Zero requires a confirmed zero charge. Unknown counts and charges
   stay null except attempt counts, which must be positive integers.
   Resolve bills before freezing when possible. For a late invoice, append the verified
   total once with `python3 "$lab/collect.py" "$block" settle greenhouse-1 direct "$micro_euros"`
   using the actual plate and method. Rebuild the private report. A known
   charge cannot be overwritten. Keep receipts outside the repository.

```json
{
  "natural": false,
  "permission": false,
  "source": "",
  "direct_origin": "",
  "generation": {
    "direct": {"attempts": 1, "input_tokens": null, "output_tokens": null, "cost_eur_micros": null},
    "layout": {"attempts": 1, "input_tokens": null, "output_tokens": null, "cost_eur_micros": null},
    "reference": {"attempts": 1, "input_tokens": null, "output_tokens": null, "cost_eur_micros": null}
  }
}
```

```sh
python3 "$lab/commission.py" freeze "$inputs" "$block"
python3 "$lab/commission.py" verify "$block"
```

Archive the printed key digest separately. Freeze uses system randomness
and refuses existing destinations or identical alternatives within a
painting. Preserve failed inputs and record deviations before changing
protocols. Verify before handoff. Do not distribute the block, key,
project folders, technical reports or the research checkout.

## Facilitator script

Recruit six independent previewers and three separate editors. Obtain
informed opt-in for local timing, revision and proof capture, retention,
aggregate use and withdrawal. Explain that edits and notes are stored.
Do not collect names or identifying notes here. Keep the consent roster
and slot mapping elsewhere. Randomly allocate each person to one unused
slot in their cohort. Keep them blind until the block closes.

Give the facilitator a **copy** of only the assigned folder under
`packets/v1`–`v6` or `packets/e1`–`e3`. Use a fresh private return
directory per person. Generate their response form before collecting.

```sh
slot=e1
returns="$state/returns-$slot"
mkdir -m 700 "$returns"
python3 "$lab/collect.py" "$block" template "$slot" > "$returns/responses.json"
```

Work in numeric order. Each task folder includes the brief and a random
token. The response form maps each token to its answer. Leave a missing
task null. Do not expose other participants' results.

- **Preview.** Show each APNG at native scale in the same animation-capable
  viewer for three full loops in A/B/C order. Ask which best satisfies
  the brief while remaining comfortable to watch. Record one string
  `"A"`, `"B"`, `"C"`, `"tie"` or `"none"`. No editing or timing.
- **Editing.** Open the task's painting folder in the native scene editor.
  Follow [Review](../../../docs/runbooks/pixel-reviews.md). Enter the exact
  task token as the method. Start before inspecting or editing. Ask the
  editor to bring the loop to an acceptable state or reject it. Capture
  undo, edits and the final decision. Time explicit breaks with a stopwatch.
  Finish review even on rejection. Copy the native correction JSON into
  the return directory as `TOKEN-1.json`. Retry only after rejection, from
  the untouched starting pack. Keep up to three files. Enter idle milliseconds
  in attempt order, e.g. `[15000, 0]` for two attempts. Do not fabricate a
  rejection to fill a quota. Failed audits must be retained for adjudication,
  never silently relabelled as accepted.
- **Debrief.** Ask whether method identity became apparent. Record yes,
  no or unknown. The collector verifies proofs, proposal, task, elapsed
  time, acceptance audit and attempt order. It cannot prove who edited
  or whether a reported break occurred.

```sh
# Only after consent and debrief. Substitute the observed answer.
python3 "$lab/collect.py" "$block" collect "$slot" "$returns" --consented --unblinded unknown
python3 "$lab/collect.py" "$block" report > "$state/private-report.json"
```

Import each slot once. For withdrawal use
`python3 "$lab/collect.py" "$block" withdraw "$slot"`. This excludes the
slot from future analyses. It does not erase stored copies. Honour agreed
deletion terms across copies and earlier reports. Report partial groups
as incomplete. Inspect per-plate, family and overall results privately.
The report counts rejected effort and all generation spend. A missing
edit or bill suppresses the affected cost-per-acceptance estimate.
If there are no genuine rejections, mark rejection evidence outstanding.
Return only consented aggregates to Vuoro. Retain human promotion gates.
Revert this PR to remove the harness without altering original projects,
saved reviews, the player or any archived trial.
