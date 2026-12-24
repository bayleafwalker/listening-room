# Author a motion score

Open **Scene editor…** from the app menu. In the painting menu choose
**New from PNG or JPEG…**, then choose **Author…**. The first run needs no service, weights or network.
For a worked example, open [Yösulku](author/yosulku.png), choose
**Load brief…** and select [yosulku.json](author/yosulku.json).
Choose **Build from regions** and **Run checks**.

![Yösulku. A line of amber lamps crosses a Finnish canal lock](author/yosulku.png)

On this painting thirteen lamps run to the left along the lock. The
window starts to brighten at 3.25 seconds. Light reaches the water at 4
seconds. Switch between **Cue** and **Quiet** at the same instant to see
what changed. The rain, lamps and water continue through both histories.

For three more source paintings and optional command-line motion feedback,
see the [LR-T08 trial](../../experiments/lr_t08/README.md). Load the matching
PNG and JSON from its plates folder. The trained score and timing hints
cannot accept a project or change a drawing.

## Draw the brief

1. Start with a single opaque PNG or JPEG. The importer honours EXIF
   orientation and strips metadata. An indexed PNG retains its palette.
   Other inputs use a median-cut palette of up to 256 colours on the same
   grid. The renderer accepts dimensions from 2 × 2 to 4096 × 2160.
   Flatten transparency and choose the crop in the original art tool.
2. Describe the motion in one line. Add a track and drag its box on the
   painting. Use the region list to select the next one. Scroll to zoom
   and middle-drag to pan. Enter exact pixel limits for narrow features.
   Add a protected box over objects that must remain still.
3. **+ Lights** creates a source and a reflection. Draw both. Set the
   start, delay, rise, hold, fade and history length. Leave at least
   half a second of quiet at the end. Warm and cool cues can narrow the
   selection to matching colours in the painting. Inspect the mask
   whenever a rectangle contains other objects of the same colour.
4. Save the brief to a new file to keep these choices. Set the repair
   budget from zero to three. Run the proposal, compare the current
   drawing, first attempt and reviewed version and inspect the timing.
   A failed version can still be applied as a private draft for hand work.
5. **Save run…** keeps a self-contained project under the chosen parent.
   **Apply reviewed** replaces the drawing and history in one undoable
   edit. **Start review after applying** records subsequent hand edits.
   **Finish review…** writes a separate [editor review](pixel-reviews.md).
   **Save copy…** is the existing personal copy action. It remains
   independent of project approval. No action here switches the playing room.

### Extend a painting without removing existing work

For [Kipinäkoski](author/kipinakoski.json), open the existing scene, load
the linked brief and choose **Keep existing scene**. Use **Combined** to
inspect the result before applying. This option requires no new light cue,
distinct layer IDs, 24 fps and a whole number of four-second loops.
The incoming score goes under trailing snow. The original seed, layers,
history, branch timing and loop length remain intact. In a 24-second scene,
a lamp that pulses twice every four seconds pulses twelve times per loop. Ripple
secondary wave rates still depend on the destination loop.

Checks and **Save run…** cover the incoming tracks alone. Existing effects
can obscure them, change their colours or move inside the protected boxes.
Inspect both histories, then **Apply combined** and **Save copy…**.
Undo restores the original in one step. To record the composite as a
manual edit, start a normal review before opening **Author…**.

Additional briefs for independent new scores include
[Talvisatama](author/talvisatama.json),
[Sadevuoro](author/sadevuoro.json), [Lasisyvyys](author/lasisyvyys.json)
and [Varjokuu](author/varjokuu.json). The first two bundled paintings live
in [pixel_scenes](../../src/pixel_scenes). The three comparison paintings
live in [the pilot](../../experiments/lr_t07/plates). Use a new copy for
these studies. They do not update any shipped pack.

## Proposal inputs

| Editor method | Input and output |
| --- | --- |
| Build from regions | Deterministic paths and palettes from material guides, colours and the drawing seed |
| Import model proposal… | A bounded JSON reply with material adjustments, sparse ribbons or an ordered phase path |
| Fit reference frames… | One registered quiet loop of 96 opaque PNGs at 24 fps in lexical order, with no repeated end frame |
| Check current drawing | The actual open drawing, including unsaved edits, against a matching brief |

Use **Model request…** and **Save plate…** together. Supply those files
only to a model trusted with the painting and the written intent. The
request includes a response template. Keep both identity digests and
track order. The [Yösulku response](author/yosulku-proposal.json) draws
23 oblique rain strokes explicitly and uses recipes for the rail and canal.
A proposal cannot redefine protected areas, change the target brief or
run code. Replaying a frozen proposal requires no provider.

Reference fitting needs fixed framing, at least eight static registration
pixels and 8–8,000 changing pixels per travelling track. Static witnesses
are sampled outside tracks and in protected regions. Two passes over the
same frames detect source changes. The fitted frequency, phase and palette
describe local motion. The brief supplies ripple geometry and the two
light curves. Camera movement, heavy compression or an unregistered
painting can invalidate a fit. The Yösulku example uses a rendered
reference loop. Natural footage remains unqualified.

## Reproduce the workflow

Use the repository development shell or Python with NumPy and Pillow. The
Nix package exposes the same entry point as `listening-author`. These
commands create a fresh, private project and leave all decisions pending.

```sh
lab=docs/runbooks/author
work=$(mktemp -d)
project=$work/lock
author() { python3 src/author_cli.py "$@"; }
author init "$project" "$lab/yosulku.png" "$lab/yosulku.json" \
  --title Yösulku --credit "Original Yösulku artwork for Listening Room. CC0-1.0."
author run "$project" regions
author run "$project" direct --method direct --proposal "$lab/yosulku-proposal.json"
author frames "$project" direct "$work/frames"
author run "$project" fitted --method reference --reference "$work/frames"
author verify "$project" direct
author proof "$project" direct "$work/lock.html"
author report "$project"
```

Open the HTML file in a current desktop or mobile browser. It contains
the indexed painting, compressed motion, light controls, track labels,
title and check hashes. Anyone with the file can inspect these. Review
notes, model requests and local paths stay in the project. **Check native
frames** compares samples from each revision and branch with native
RGBA hashes. Browser proofs support the short cycle/ripple score and
optional linked light format with up to 400,000 distinct colour sequences
per revision. For arbitrary editor worlds use the
[existing native viewer and silent export](pixel-scenes.md).

### Optional local vision call

To automate the proposal, explicitly supply a model and a loopback port
in place of `--proposal`. The process listening there must be trusted with
the image and intent, including any onward forwarding it performs.

```sh
author run "$project" local --method direct --model "$VISION_MODEL" --port "$VISION_PORT"
```

This adapter posts one non-streaming request to
`http://127.0.0.1:PORT/v1/chat/completions`. It includes a text request,
a PNG data URL built from the indexed pixels and a JSON object response
format. The response must have a single completed assistant message,
no tool calls and a valid bound proposal. The client follows no redirects,
sends no credentials and limits replies to 4 MiB, proposals to 2 MiB.
A project cannot enable a model call. Invalid responses abort that run.
The integration test uses a loopback fixture. Choose a server supporting
this contract and measure it separately before comparing model quality.

### Batch runs and decisions

```sh
author init "$work/rain" experiments/lr_t07/plates/sadevuoro.png "$lab/sadevuoro.json"
author batch round-two "$project" "$work/rain" --passes 2
author batch round-two "$project" "$work/rain" --passes 2 --resume
author report "$project" "$work/rain"
```

Batch execution is sequential with one project's render state in memory.
A bad project yields its own error and later projects still run. For
`--method direct` supply each project's `response.json` or opt into a local
model. Reference batches read each project's `frames/`. Resume verifies
and reuses named runs without calling a model or consuming new inputs.
Use a fresh name after changing a response, reference or repair budget.
Exit code 2 reports a saved technical failure or an incomplete batch.
Exit code 1 indicates an input, storage or verification error.

A project holds an immutable registered baseline under `painting/`, the
normalized brief and a model request. Each entry under `runs/NAME/` holds
two editable packs under `first/` and `final/`, a machine correction
record, diagnostics, attempted repairs and timings. In CLI runs the pack
folder is `painting`. A native **Save run…** names its run `draft` and
keeps the editor pack ID. Open the final folder and start a review there
to preserve the exact proposal baseline. To check a separately saved
drawing on this plate, use a fresh name and `--method current --drawing PACK`.

After making a decision, choose one outcome. A matching editor review is
optional. Supplying it includes the hand-edited revision and elapsed time.

```sh
author decide "$project" direct accepted --review "$EDITOR_REVIEW"
author publish "$project" direct "$work/export" --title "Yösulku study"
```

Use `rejected` instead to record a rejection. Decisions are write-once
under `decisions/NAME/`. A failed technical verdict cannot be accepted
unless the supplied hand correction passes a fresh audit. A passing
machine record alone cannot publish. Publication verifies the plate,
attribution, proof frames, corrections and decision again and writes a new
pack without project files. Names are never reused for overwrites.
Checksums detect drift. They do not authenticate the reviewer. Protect
access to the project folder. To roll back, open the older copy or restore
step zero of the recorded correction in the editor.

Use `--cost-micros INTEGER` on a run to record a known charge in micro-euros.
Model call time and reported token counts are separate from proposal,
repair and audit time. Reports include rejected attempts in totals and
withhold per-accept figures when decisions or measurements are missing.
Unrecorded provider errors, illustration, preparation, idle time outside
reviews and I/O are outside those totals. Do not treat imported machine
records as human preference data.

## Contract and verification

The [brief reader](../../src/authoring.py) requires
`listening-room.author/v1`, exact size, a one-line intent and one to eight
tracks. Coordinates are inclusive. Up to sixteen protected rectangles are
shared. A track has a unique ID, box and material. Use `rain`, `flow`,
`bubbles`, `embers`, `chase-left`, `chase-right` or `ripple`. Set 1–8 cycles,
3–64 elements, 5–100% opacity and RGB colour. Narrow guides can constrain
actual counts. Ripple colour represents amplitude. The optional cue
links a source to a delayed reflection over a history up to one hour.

The [critic](../../src/author_critic.py) checks every address for protected
or out-of-bounds writes and renders all 96 ticks. It samples dense areas,
measures visible contrast and directional phase, and examines each lamp's
brightness and order. The time audit checks additional instants, curve
knots and a shifted sample of dense material. At most three local edits
can be attempted. Every attempt is recompiled and measured. A new failure
vetoes the edit. The final audit never supplies repair hints. Legibility
thresholds are engineering heuristics, with no inference about human comfort.

```sh
python3 tests/run_suites.py tests/test_listening_author_*.py
LR_AUTHOR_PLATE="$PWD/$lab/yosulku.png" LR_AUTHOR_BRIEF="$PWD/$lab/yosulku.json" \
  scripts/listening-dev.sh probe "$work/gtk" listening-author
```

Yösulku is original generated artwork for Listening Room, indexed on its
native 1939 × 811 grid. The painting and example tuning use the project's
[CC0 artwork terms](../../LICENSES/CC0-1.0.txt).
