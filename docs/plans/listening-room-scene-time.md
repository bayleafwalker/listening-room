# A place across time

Design decision and roadmap · 2026-12-24 · [Vuoro delivery record](https://github.com/bayleafwalker/vuoro/issues/406)

At 11:30, both versions of Kipinäkoski show exactly the same waterfall.
In one, a log went on the fire four minutes ago. In the other, the kettle
has lost most of its orange light. This is the acceptance test for a place
that can remember what happened while a listener was away.

**Decision.** Author one complete painting, a short motion score and an
optional finite history. Resolve the history by querying a time, a branch
and a small set of independent environmental values. Keep those artefacts
portable across authoring tools. A person, rules or a model can propose
them. The desktop can play an accepted version indefinitely offline.

[Try both histories](../runbooks/pixel-scenes.md#compare-histories).
[Local motion and the v1 pack](listening-room-pixel-scenes.md) remain the
foundation. LR-T01 through LR-T04 and [correction capture and replay](../runbooks/pixel-reviews.md)
are implemented. The [LR-T07 comparison](../../experiments/lr_t07/README.md)
has run on three fresh paintings. [Registered artwork](../runbooks/registered-artwork.md) and
[shared visual histories](../runbooks/scene-room.md) are opt-in. The human
effort study remains open.

## Runtime architecture

| Boundary | Owns | Excludes |
| --- | --- | --- |
| Catalogue | Existing v1 metadata and paths for bundled and personal packs | GTK, image decoding, event compilation |
| Drawing and pack | Indexed opaque plate, compiled v1 motion, optional editable strokes, optional world | Audio, service credentials, scripts |
| Timeline | Branch schedules, event ages, axis defaults, ordered scalar dependencies | Pixel addresses, wall-clock reads, random streams |
| Spatial compiler | Named masks, palette transfer tables, patch registration and propagation delay | Business rules tied to a painting ID |
| Scene | Composite the local frame with the selected snapshot, respecting draw order | Previously rendered frames |
| Player | One Unix millisecond sample per render, shared texture and existing motion controls | Editor overrides, authoring dependencies |
| Editor and CLI | Private time, comparison, overrides, validation, portable copies and proofs | Authority to change playback or send events to other listeners |

The [timeline](../../src/pixel_timeline.py) can answer a state query without
loading an image. The [world compiler](../../src/pixel_world.py) resolves
geometry once at pack load. The [renderer](../../src/pixel_scene.py) retains
the original indexed pixels and stable per-layer seeds. No movie, history of
frames, service, inference runtime or running simulation is needed.

### Two clocks and three coordinates

For integer time `t` in milliseconds compute the two positions independently.

```python
local_tick = (t * fps // 1000) % frames
episode_ms = t % duration_ms
ages = {e.id: episode_ms - e.at_ms for e in active_events if e.at_ms <= episode_ms}
```

The branch selects applicable events. An event at zero is present at zero.
Inactive and future events have no age. Evaluate each signal once in
topological order, starting with daylight, season and weather. Each axis is
a real number from 0 to 1, with an authored default. Zero is a valid override.
These are artistic controls. Season grades the snow or moss. Weather affects
flakes and wake contrast at the harbour, pool colour and flame brightness at
the falls. No calendar, location or live weather feed is inferred.

The same timestamp, pack and options produce the same pixels whether reached
by playing, skipping, rewinding or opening the scene late. Each included
episode is 960,000 ms, or 40 repetitions of 576 frames at 24 fps. Its visible
state returns to the opening condition before the boundary. Closure is an
authoring property. Custom scores can have independent periods. At 25 fps
the local phase is frame 384 when the 16-minute ruler first returns to zero.
Replaying a whole episode from the beginning and continuing across that
boundary are then distinct operations.

`Scene.rgba(frame)` samples the original score. `Scene.rgba_at(t, **options)`
uses both clocks. On an old pack the latter samples the original score and
rejects world overrides. The player supplies Unix time and authored defaults.
Two clients with aligned clocks and the same pack therefore see the same
episode up to render latency. There is no stored per-room branch in v1.
Reduced motion still uses the original plate. The editor uses a monotonic
private clock and drops stale render results when a newer edit arrives.

### World pack contract

The optional UTF-8 file `world.json` lives beside `scene.json`.
Both examples are complete, editable specifications.

- [Talvisatama](../../src/pixel_scenes/talvisatama/world.json)
- [Kipinäkoski](../../src/pixel_scenes/kipinakoski/world.json)

| Field | Contract |
| --- | --- |
| `schema`, `size` | `listening-room.pixel-world/v1` and the plate's exact integer width and height |
| `timeline.duration_ms` | Integer 1 through 31,622,400,000 inclusive |
| `timeline.branches`, `default_branch` | One to 16 IDs mapped to printable names and one declared default ID |
| `timeline.axes` | Exactly `daylight`, `season`, `weather` in [0,1] |
| `timeline.events` | Up to 256 unique IDs with integer `at_ms` inside the episode. Optional nonempty `branches` restricts participation |
| `timeline.signals` | Up to 128 named scalar nodes. Axes are reserved. Forward references work. Unknown references or cycles reject the pack |
| `markers` | Up to 64 distinct integer positions with printable titles, sorted for navigation. They have no causal effect |
| `regions` | Up to 32 named nonempty areas using the v1 polygon, exclusion and palette selection rules |
| `effects` | Up to 64 ordered operations. Each references a region and an axis or signal |
| `snow_gain` | Optional name of an axis or signal multiplying the opacity of existing snow layers |

A curve has an `event`, an `idle` level and 1–256 increasing
`[age_ms, level]` keys. It stays idle before the first key or when the
event is absent, interpolates linearly, then holds the last level until
episode reset. An endpoint may equal the duration. A product multiplies
2–16 distinct inputs, invert takes one minus its input, and mix calculates
`(1-weight)*a + weight*b`. This small graph allows persistent effects with
no mutable integrator. For example, cold at the campsite is the product
of spent fuel, missing extra heat from a log and missing fresh kindling.

The picture starts with the v1 layers. World operations run immediately
before the trailing block of foreground snow. Interleaved snow keeps its
original position. Draw order resolves overlap. A region always reads its
membership from the initial plate, including when a previous operation
has changed the colour of the destination. Hiding a local layer leaves
world regions intact. They can survive a renamed or deleted layer.

| Operator | Parameters and semantics |
| --- | --- |
| `add` | Signed integer RGB `delta` in ±255 scaled by `signal - neutral`. A neutral value preserves the painting exactly |
| `tint` | Interpolate toward RGB `color` by `strength * signal` |
| `patch` | Reveal pixels at `destination + offset` from the immutable plate. The increasing pair `rows` controls the top-to-bottom transition. The blend spans one eighth of the height. Zero offset restores the original region. Reject sources outside the plate |
| `wave` | A finite six-crest profile driven by `event` age, RGB amplitude `color`, `origin`, signed horizontal `speed` in pixels per second and propagation delay `depth_ms`. Sort by arrival time once and sample only the active 14-second band |

Clamp and round RGB at every operation. Alpha stays opaque.
The loader rejects duplicate fields, unknown operations, invalid values,
out-of-plate geometry, linked sidecars, files over 256 KiB and more than
four million selected pixels in either the region or effect totals. No
external paths or executable expressions occur in this format. A failed
load is an error. A missing optional file is an ordinary v1 scene.

### What changes in each painting

| Elapsed | Talvisatama | Kipinäkoski |
| --- | --- | --- |
| 00:00 | Empty waiting room, exterior light and beacon independent | Fresh fire, identical fuel in both histories |
| 01:00 | Interior lights and reflected light come on together | Local waterfall and fire continue |
| 02:00–03:20 | Only `crossing` has the passage. The wake travels across water and disappears | A shared gust at 02:30 briefly flares against the rocks |
| 07:30 | Waiting room open in both histories | A log goes on only in `tended`. Its contribution rises, then decays |
| 10:00–14:00 | With the ferry gone the room closes. On `cancelled` the watch continues until 14:00 | Compare at 11:30. Fire height, sparks, kettle and ground light differ. Waterfall phase stays equal |
| 15:00–16:00 | Back at the opening condition | Both fires are rekindled and visually converge |

The ferry can be heard in neither branch. Its passage is inferred from
the wake. The tree and water behind the dimming fire are sampled from
nearby parts of the painting. This approximation keeps a single source
plate. LR-T05 adds registered copies with a cold hearth
and shore ice. The hearth backing takes over when cold reaches 0.88.
Ice covers selected water at season 0.2 or lower. Foreground snow stays
above the new surfaces. The original catalogue and local loops remain
unchanged. A visible moving boat would require additional art.

### Publishing, verification and recovery

Compile a candidate outside the catalogue. Review both forks at the same
instant and compare only authorised regions. Save into a new directory,
validate the compiled score, world and plate together, then rename into
place. The editor preserves unchanged world bytes on copy and export. Branch
selection and sliders belong to the preview. Changes to **History** become
part of the next copy. A review decision and publication are separate actions.

Test the timeline independently, then assert exact output pixels, direction
of propagation, isolation of protected areas, prefix equality before a fork,
visible convergence, large and negative times, graph rejection, original
loop parity, incremental preview, silent export and fresh reload. Exercise
both the native editor and the player. A 24 fps frame has 41.7 ms including
display overhead. Measure default, transient and extreme-axis samples
separately on target devices. Under load skip frames and never queue stale
work. The [runbook](../runbooks/pixel-scenes.md#verify-the-world-renderer)
has the commands.

Rollback one pack by selecting the previous copy or removing the optional
sidecar from a separate working copy, validating and reopening it. The
original still, strokes and local score are sufficient. An older reader
ignores the extra file but may omit it when saving a new copy. Keep the
versioned source. Revert the integration commit to roll back the reader.
No database, listening history, room or audio migration is involved.

## Authoring architecture

The [studio](../../src/next_pixel_studio.py) submits one candidate history
per form or gesture. It checks the graph and spatial bindings before
committing to the same undo stack as the drawing. Immutable masks can be
reused on the same indexed plate. A drag can render before commit.
The [pixel trace](../../src/pixel_trace.py) observes the compositor in draw
order, then follows contributing signals back to events and axes. The
player has no dependency on the editor or the review store.

An opt-in [capture](../../src/pixel_corrections.py) freezes the current
proposal, records ordered edits and the final decision, and renders
proofs at known instants. A reviewer can inspect intermediate revisions
or restore one as a single edit. The [corpus exporter](../../src/pixel_corpus.py)
replays each input before publishing separate accepted and rejected rows.
One plate belongs to one split, including all its copies. The two bundled
paintings are regression fixtures. A comparison of methods still requires
unseen painting families and independent reviewers.

Keep three objects independent. The **spatial graph** relates regions,
boundaries, occlusion and illumination sources. The **behaviour graph**
computes state and effects at one instant. The **history** supplies the
events that drive those dependencies. A learned association between flame
and kettle is a proposal. Once accepted, their shared cause belongs to the
behaviour graph and must survive a model change.

### From a brief to a pack

1. **Specify the still.** Record composition, crop and focal point, protected
   details, intended palette, moving materials and a few counterfactuals.
   Require a usable still under reduced motion. For a planning-first
   approach, draw a small material map, depth order, landmarks and arrows
   before generating art. Request registered unlit and unoccupied views
   where something can disappear.
2. **Register and index.** Keep a common pixel grid and crop across
   variations. Quantise stable geometry together. Material identity and
   phase address remain independent of displayed colour. Reject shifted
   shorelines and displaced occluders. Each new silhouette needs coverage
   for the pixels it reveals. Keep source provenance, permitted uses and
   transformation versions with the editable project.
3. **Propose a drawing.** Generate a few sparse operations, landmarks,
   connections and exclusions. Trace ribbons to palette addresses using
   the existing compiler. Use arrival time integrated along the flow to
   assign phase. Split at turns or choose a ripple or raw path if a ribbon
   cannot stay vertically monotone. Link a reflection to its source.
4. **Propose histories.** Specify the quiet default, possible events, shared
   prefix, effects, and how histories end. Produce a complete finite
   candidate before playback. Validate static protection, event ordering,
   graph bounds, spatial registration and resource cost.
5. **Compare and publish.** Present the unmodified first attempt alongside
   the best revision at fixed proof times, including long uneventful spans.
   Keep the editable proposal, rejected alternatives, correction diff and
   accepted revision under separate identities. Preserve an offline pack
   without training data or provider-specific credentials.

### Competing pipelines

| Candidate | What the model or algorithm decides | Control and reason to reject |
| --- | --- | --- |
| One-shot vision and language model | Given a plate, palette, numbered landmarks and constraints, emit sparse strokes, region links and event instructions. A more ambitious joint generator emits a material grid and program alongside image latents | Preserve attempt one, account separately for repair passes. Reject if a sparse edit requires recreating the still |
| Layout first, then image and rules | Choose among a small set of registered plates. Use material boundaries, guide arrows and geometric flow. Ask a Jev-style decision model to rank a bounded set such as still, ripple, stream or reflection and pick a plausible source | Compare with rules alone and with the same choices ranked locally. Allow abstention. Hard constraints own static exclusions and invalid edges |
| Small specialist and graph refinement | Start with a frozen vision encoder, global context and native crop decoder. Predict masks, protection, direction, speed class and confidence. Learn merge, split, flow and occlusion decisions over adjacent fragments only if they improve a deterministic graph baseline | Measure thin-boundary loss, wrong cross-material links and time to correct. Avoid training on the two acceptance paintings. A specialist earns its place only if it reduces correction work |
| Motion reference to program | Register a fixed-camera clip or simulation to the approved plate. Estimate shared curves and phase buckets inside selected material, separating one-time transients. A masked patch dictionary is a later option for spray | Discard camera drift, unsupported visibility changes and solutions needing unbounded signals. Evaluate the snapped program with the actual renderer |

The first [matched trial](../../experiments/lr_t07/README.md) used the
one-shot, layout and simulated motion paths. Seven first proposals and all
nine reviewed candidates passed technical checks. A second review exposed a
gap between direction at neighbouring pixels and a visible chase across
nineteen runway lamps. The follow-up measures each lamp before deciding
whether to add a local halo. Keep this experiment separate from the original
scores. Recheck it on another row of lights before applying it by default.

The [method-blind study](../../experiments/lr_t07/human/README.md) now
has six fresh procedural plates, separate preview and editing cohorts,
native correction verification and cost reporting. Only simulated inputs
have run. Natural references, real decisions and billed evidence remain open.

Collect independent human review and time measurements before fitting
human preferences. A technical critic can first learn from synthetic controls.
Use synthetic labelled variations for direction, phase, speed, occlusion and
hard negatives. Split real corrections by whole painting and source family
before generating crops. Keep a separate style holdout. Compare phase modulo
a shared rotation per independent oscillator and preserve the relative lag
of linked lights. A differentiable approximation may help fit boundaries,
but final pixel tests always run on the discrete pack.

### Authoring implementation

The [native workflow](../runbooks/scene-authoring.md) now supports all
three inputs on new art. A normalized brief binds a guide to a grid.
The model exchange also binds it to the registered pixels. Recipes and
sparse drawings compile under the same checks as reference fits.
A local vision endpoint can be selected explicitly for an individual run
or batch. Playback, proof review and publication never call that endpoint.

The [critic](../../src/author_critic.py) checks travel, clipping, lamp
contrast and order, seams, protected pixels and the light schedule.
An independent pass changes dense sampling positions, isolates individual
lamp contributions and tests intermediate curve keys. A separate
[project record](../../src/author_projects.py) stores the original and
reviewed programs, proof hashes, rejected attempts and any later editor
decision. Human time and provider charges stay unknown unless supplied.

A score contains up to eight incoming tracks on a 96-tick local loop at
24 fps and an optional two-branch history with one delayed reflection.
Existing compatible rooms can take the new tracks while retaining their
own timeline. Inspect the combined result separately. More general
histories still belong in the manual world editor. The original pilot
remains frozen. Yösulku exercises a second light array with reversed
direction and a different colour, alongside rain and water. These results
do not establish a preference distribution or qualify a trained specialist.

### LR-T08 · judging one material at a time

The [frozen trial](../../experiments/lr_t08/README.md) scores the pixels of a
compiled local cycle against a registered brief. It leaves mask prediction,
scene generation and learning from editor choices for separate trials.
Rules, the trained model and a bounded blind LLM all found 48 available
repairs. The model referred three of six cases with no reference option.
Graph refinement often preserved the right phase through an abrupt pulse.
A subsequent check localised large phase breaks in four vertical materials,
but missed small ones. None of these trials estimates human correction time.

Keep the trained scorer outside publication. Next evaluate new source
families with natural errors, legitimate alternative motion, missing options
and artist-recorded correction effort. Compare deterministic review with
and without model advice, include rejections and require zero protected
writes. The [separate live replay](../../experiments/lr_t08/results/jev-live/v1/README.md) scored 48/60 after audit and never voluntarily passed. Keep rules as the baseline.

The [phase transfer study](../../experiments/lr_t08/phase/README.md)
restored 24 of 72 faults on disposable copies with no clean damage.
Adjacent and multiscale detectors both abstained on all crossings and
occlusions. The trained critic flagged all intentional pulses. Keep
manual review and test visibility and pulse intent on new artist material
before considering advice. The timed human gate remains open.

### Predicting time as a sequence

The research unit is a candidate history conditioned on the scene graph,
initial conditions, branch prefix and requested horizon. A one-dimensional
stream can retain spatial structure through stable entity references and
quantised local coordinates. For example, the following is a proposed
model input and output vocabulary, separate from the v1 JSON syntax.

```text
SCENE campsite REV 7 BRANCH tended HORIZON_MS 960000
AT_MS 0 KINDLE hearth
WAIT_MS 150000 GUST canopy
WAIT_MS 300000 ADD_LOG hearth AMOUNT 3
WAIT_MS 450000 REKINDLE hearth
QUIET_MS 60000 END
```

Generate gap, event type, participants and bounded parameters. Constrain
references to known entities and legal transitions. A quiet interval is a
valid result. Account for recordings cut off before the next event. Compare
against deterministic schedules and a semi-Markov model with explicit dwell
times. Evaluate held-out gap likelihood, event calibration and excessive
activity, then ask reviewers which history they would live with for an hour.
A model that creates constant incident is a poor fit for this room.

Compile accepted events and parameters into an immutable revision. For
longer histories use a checkpoint containing pack digest, branch prefix,
time origin, last applied sequence, state, seeds, environment samples and
phase anchors. Replay only the suffix. A correction invalidates subsequent
checkpoints on that branch. Keep siblings unchanged. Frequency changes
integrate from a phase anchor. Replacing the current speed must never
rescale the whole past.

### Room integration and failure handling

The [local room authority](../runbooks/scene-room.md) binds the pack
digest, including optional artwork, and clock origin. Each branch has
ordered changes with expected revisions and idempotency keys. The operator
syncs a grant-free visual checkpoint per client through a trusted channel.
There is no network listener or automatic change to desktop playback. A listener receives a snapshot and subsequent events. Late joins
resolve the same instant. An offline client can continue the last accepted
revision and reconcile by sequence on reconnect. A mismatched pack fails validation.
Keep the previous complete client and pack or show its still. Manual overrides take precedence over recorded observations,
then authored defaults. Freeze external samples with their time and expiry so seeking cannot
rewrite yesterday's weather. Calendar, local solar time and season inputs
need an explicit locale and hemisphere policy. Keep host time zone and
private location out of a shared pack.

Read access, editing a private preview and changing a shared room are
separate capabilities. Verify authority on every write. Restoring a
checkpoint restores visual state only. The runtime has no reason to invoke
Vuoro, an image generator or a model during playback.

## Roadmap and acceptance

Use the IDs below for cross-references. Priorities are 1 (foundation),
2 (next) and 3 (research). The research tracks can stop independently.

| ID | Priority and owner | Needs | Exit test |
| --- | --- | --- | --- |
| LR-T01 | 1 · engine · implemented | v1 reader | Pure snapshots, independent clocks and bounded graph validation. Seek out of order with exact replay |
| LR-T02 | 1 · art and renderer · implemented | T01 | Both branch pairs, mask isolation, causal effects, convergence and original local frames verified |
| LR-T03 | 1 · editor, CLI and Now · implemented | T02 | A private comparison and live edits survive save and reopen. A late join follows the authored default. Proof export stays silent |
| LR-T04 | 2 · visual authoring · implemented | T03 | Edit events, region bindings, dependencies and branch defaults with undo. Trace one pixel to a cause, reject a cycle and reopen a saved fork with equal samples |
| LR-T05 | 2 · art pipeline · implemented | T02 | Ship a fully cold hearth backing and a shoreline or ice variant with registered occlusion. Reject a shifted plate and restore the previous pack |
| LR-T06 | 2 · local authority and clock · implemented | T03 | Two clients agree on state and sampled frames after a late join, interruption, replay and a correction. Prove a stale grant cannot change shared history |
| LR-T07 | 2 · evaluation · matched pilot complete | T03 | Nine reviewed programs, matched proofs, fault controls and a separate lamp audit. Human correction effort, billed costs and natural footage remain unmeasured |
| LR-T08 | 3 · automated critic trial complete | T04, T07 | Four methods compared on three fresh paintings. Promotion still requires lower held-out correction time with zero protected-pixel violations |
| LR-T09 | 3 · sequence research | T06, T07 | Compare timers, duration modelling and event tokens. Validate quiet spans, calibrated forks, human preference and deterministic replay after removing the model |

Measure elapsed author time, accepted candidates per brief, repair passes,
cost per accepted scene, protected-pixel differences, boundary errors,
motion direction, loop seams, CPU frame time, peak memory and pack size.
Report by painting and workflow. Treat the two included scenes as regression
fixtures. They cannot establish generalisation. Stop a learning experiment
if a simpler method performs as well on held-out work.

The [Vuoro record](https://github.com/bayleafwalker/vuoro/issues/406)
carries this sequence for intake. Project commissioning, MCP repository
binding and scoped intake are tracked in [#403](https://github.com/bayleafwalker/vuoro/issues/403),
[#404](https://github.com/bayleafwalker/vuoro/issues/404) and
[#405](https://github.com/bayleafwalker/vuoro/issues/405). Reconcile
native Sprintctl IDs before dispatch. Those integration tasks do not
block local authoring or playback.
