# Paint a room that moves

The player needs two files. `plate.png` is the finished still painting.
`scene.json` tells the player when and where to light its pixels. A scene
drawn with strokes also keeps the editable points in `strokes.json`.
An optional `world.json` adds a longer history and environmental controls.

## Edit a scene in Listening Room

Choose **Scene editor…** from the app menu. Use the title at the top to
switch paintings, **Open scene folder…** or start **New from PNG or JPEG…**.
[Choose **Author…**](scene-authoring.md) to sketch material guides, protect
a detail or compare a new score with the current painting.
The editor previews changes independently of the room that's playing.

- **Talvisatama** — Select **Beacon lens**. In the signal graph, drag a low
  point upward. Watch the red lens and its reflection brighten together
  between flashes. Select **Water** and turn on **Mask** to check the
  shoreline. With **Guides** on, use **Edit** to drag a corner of the outline.
- **Kipinäkoski** — Select **Main fall**. Scroll to zoom in, drag a point
  sideways and change its **Width**. Click a swatch in **Cycling palette**
  to recolour a highlight. Try **Rising embers** to see a stroke running up
  from the fire.

Press **Space** to play or pause. Drag the timeline to pause at a frame.
Toggle **Original** to compare the opened scene at that same frame. Use the
frame buttons to check the jump from 576 to 1 in either painting. The eye
beside a layer hides it only in the preview. Both save and export include
hidden layers. **Ctrl+Z** undoes an edit and **Ctrl+Shift+Z** redoes it.

Use **+** to add a layer. **Area** includes a region and **Cut out** makes a
hole. To make a ripple follow a light, choose the same **Signal** on both.
**Copy as new signal** gives a layer its own editable curve. A colour path
offers **Stroke** to add a ribbon running strictly up
or down, or **Path** to replace a raw pixel sequence. Click to place points,
double-click to finish or press **Esc** to cancel. If an edit is invalid,
the last good frame stays visible while you correct it.

Use **Scene details** to describe the painting, set the focal point and
adjust the frame rate. The frame count stays fixed.
**Save copy…** (**Ctrl+S**) creates a new scene under
`$XDG_DATA_HOME/listening-hub/pixel_scenes/`, which defaults to
`~/.local/share/listening-hub/pixel_scenes/`. Choose it in
**Mix → Scene → Change…** or **Open scene** without restarting. **Export…**
writes a portable scene folder under a location you choose. Both actions
open the new copy for further editing and leave the original intact.

## Compare histories

Open **Scene editor…** and choose **World** beside the clock. **Loop**
returns to the current frame of the short score. Packs without a history
have only the original transport. Use **Jump to** to pause at a marker or
scrub the long ruler. Switch history while paused to keep the instant fixed.

| Painting | Try this | Check |
| --- | --- | --- |
| Talvisatama | **02:18 · Wake across the harbour**. Switch **Ferry runs** to **Cancelled** | The wake disappears. The beacon keeps its phase |
| Talvisatama | **11:30 · Compare the windows** | The waiting room remains lit after a cancellation. Look below it on the water |
| Kipinäkoski | **07:30 · Time to add a log**. Play forward | The tended fire recovers gradually |
| Kipinäkoski | **11:30 · Compare the two fires**. Switch to **Unattended** | The flames recede, the kettle darkens, and the waterfall keeps flowing |

Adjust **Daylight**, **Season** and **Weather** separately. The reset
button restores all three authored values. Try turning weather down to
zero at the harbour. The snow stops without pausing the water. Use
**Original** after a layer edit to compare on the same branch and clock.

These are preview choices. **Save copy…** and **Export…** retain the
authored history and its defaults. The player joins that history at the
current Unix time. To [change the schedule, trace a pixel or record a
review](pixel-reviews.md), choose **History**, **Explain** or **Review…**
in the same window. For direct edits to a working copy, follow the
[format and limits](../plans/listening-room-scene-time.md#world-pack-contract).
Keep a copy of the previous folder. A pack without the optional file opens
as a short loop.

## Registered variants and shared time

Use [registered artwork](registered-artwork.md) to create a copy with
a cold hearth or shore ice. Open the copy in the editor and select World.
Use **Explain** to see an occluding surface and open its driving control.
Keep the indexed plate and artwork.json together. The original loop,
still picture and bundled paintings stay unchanged.

[Shared visual history](scene-room.md) distributes the same branch,
environment and clock to offline clients. Use a matching complete pack
for each checkpoint. Changing the selected artwork does not change a
running room. Create a separate authority for the new pack.

The package exposes the source tool below as `listening-pixel`.
To compare both registered copies in GTK against offline checkpoints,
run `scripts/listening-dev.sh probe "$(mktemp -d)" listening-registered-room`.

## Look at Talvisatama

The command-line tools use the desktop renderer and need no session,
display or audio player. From the repository root, enter `nix develop`.
Put the proofs in a fresh directory so an experiment never overwrites the original.

```sh
tool=scripts/pixel-scene.py
scene=src/pixel_scenes/talvisatama
proof=$(mktemp -d)
python3 "$tool" check "$scene" --at 795 279
python3 "$tool" masks "$scene" "$proof/masks"
python3 "$tool" preview "$scene" "$proof/lit.png" --frame 0 --no-snow
python3 "$tool" preview "$scene" "$proof/dim.png" --frame 90 --no-snow
python3 "$tool" preview "$scene" "$proof/last.png" --frame 575
python3 "$tool" export "$scene" "$proof/harbour.mp4" --scale 2
```

- `check` loads the scene, validates the manifest against its plate and counts
  pixels in each mask. Use `--at X Y` to see the original palette index, RGB
  values and all masks that include one pixel. Coordinates start at the upper
  left, with x growing rightward and y downward.
- `masks` writes numbered PNGs and prints which layer each number belongs
  to. White marks where a layer may draw. Stack a mask over your painting in
  an image editor at partial opacity. Inspect edges at high zoom. On the harbour,
  trace the boundary around the posts, shore ice and reeds.
- `preview` renders a lossless PNG. Frame 1 in the scene editor is
  `--frame 0` here. Turn snow off when comparing the beacon and its
  reflection so a passing flake cannot hide a change. Both `preview`
  and `export` accept `--no-snow`.
- With no time options, `export` writes exactly one silent H.264 loop. The default uses the plate's
  resolution. `--scale 2` repeats each pixel in a 2 × 2 block, taking this
  painting from 1720 × 720 to 3440 × 1440. Use it for odd-sized plates too,
  since the review codec needs even dimensions. Keep this clip out of Git.

## Inspect a world from the command line

Use `state` to see the branch names, markers, axis defaults, active event
ages and evaluated signals. The clock starts at zero unless you choose
another millisecond. Use `--time-ms` in place of a local `--frame` for a
world preview. Both clocks run through an export, even across a boundary.

```sh
tool=scripts/pixel-scene.py
harbour=src/pixel_scenes/talvisatama
falls=src/pixel_scenes/kipinakoski
proof=$(mktemp -d)
python3 "$tool" state "$harbour" --time-ms 138000 --branch crossing
python3 "$tool" preview "$harbour" "$proof/wake.png" --time-ms 138000 --no-snow
python3 "$tool" preview "$harbour" "$proof/quiet.png" --time-ms 138000 --branch cancelled --no-snow
python3 "$tool" state "$falls" --time-ms 690000 --branch unattended
python3 "$tool" preview "$falls" "$proof/coals.png" --time-ms 690000 --branch unattended
python3 "$tool" export "$falls" "$proof/gust.mp4" --time-ms 149000 --duration-ms 9000
```

All three world commands accept `--branch`, `--daylight`, `--season`
and `--weather`. Supply fractions from 0 to 1 for the last three. Specify
a nonnegative start and a positive duration up to one history for a world
export. Fractional final frames round up. The original frame-based preview
and single-loop export stay independent of these settings.

## Verify the world renderer

In the development environment run the focused suites and native probes.
The probes use a temporary profile and a fake playback backend.

```sh
python3 tests/run_suites.py test_listening_pixel_timeline test_listening_pixel_world \
  test_listening_pixel_time_cli test_listening_pixel_time_gtk
proof=$(mktemp -d)
scripts/listening-dev.sh probe "$proof/world" listening-scene-time
scripts/listening-dev.sh probe "$proof/editor" listening-scene-editor
scripts/listening-dev.sh probe "$proof/player" listening-pixel-scene
```

Inspect the exported pictures side by side. The two histories must agree
before their first different event and rejoin before the end. In the
supplied packs, stepping beyond 15:59 returns to the opening frame once
the last second has elapsed. Confirm that reduced motion shows the plate
and that no preview action starts a player.

## Start a painting

1. Compose for the widest view, then check how it reads through a portrait
   crop. Choose a point of interest that will survive both. Paint a complete
   quiet scene for people who prefer still artwork.
2. Export a single opaque, indexed PNG with up to 256 colours. Reserve a
   handful of distinguishable shades for glints or lights you want to select.
   Avoid changing the plate's size once you've traced its masks.
3. Pick a short, stable directory name in lower case with digits and internal
   hyphens. The tool copies your plate byte for byte and creates an editable
   snow layer. Both the scene and proof commands require fresh destinations
   inside existing parent directories.

```sh
scene=src/pixel_scenes/east-quay
python3 "$tool" new "$scene" ~/paintings/east-quay.png \
    --title 'East quay' --description 'Snow drifts past a row of dark pilings.'
python3 "$tool" check "$scene"
```

## Plan motion on the grid

For a pack with only a plate and manifest, edit `scene.json` and rerun
`check` after each change. If it has `strokes.json`, [edit and recompile
the drawing](#trace-a-waterfall-or-a-flame). The editor checks that the
drawing matches the manifest before opening it. The
[field reference](../plans/listening-room-pixel-scenes.md) describes the
layer parameters, bounds and clock. The [harbour manifest](../../src/pixel_scenes/talvisatama/scene.json)
is a complete example.

Start with a short path. For example, on a plate at least 15 × 11, try
replacing the starter's `layers` with this five-pixel chase. Four dark
colours and one light colour rotate over a fixed line.

```json
[
  {
    "id": "jetty-lights",
    "kind": "cycle",
    "path": [[10, 10], [11, 10], [12, 10], [13, 10], [14, 10]],
    "colors": [[255, 213, 122], [17, 26, 42], [17, 26, 42], [17, 26, 42], [17, 26, 42]],
    "cycles": 2
  }
]
```

For a larger effect, trace an `area` around the moving surface, cut holes with
`exclude` and narrow the result with `select`. Share one signal between a
light and its reflection. Give the water its own ripple cycles. Use the same
seed while adjusting a layer so you can compare two drafts at the same frame.
Update the description, motion text and focal point to match the final scene.

## Trace a waterfall or a flame

[Kipinäkoski](../../src/pixel_scenes/kipinakoski/strokes.json) uses the
same five-pixel principle at a larger scale. A few control points can
describe a whole band of falling water. The offline `trace` command
converts these strokes to ordinary version 1 `cycle` paths.

For a new painting, copy its `scene.json` to `strokes.json` beside the
plate. For a painting that already has a drawing, edit that drawing.
Keep the usual manifest fields. In any `cycle` layer you may replace
`path` with `strokes`. Here is one stroke from the main waterfall.

```json
{
  "strokes": [
    [[3,514,126,3], [9,543,139,4], [15,558,166,4], [22,563,213,3],
     [32,567,302,6], [43,566,427,4]]
  ]
}
```

Each point holds four integers, `[step, x, y, width]`. The example travels
from y=126 to y=139 in six colour steps near the lip, then covers 125
pixels in eleven steps near the pool.

- Increase the step at each point. The initial step can be negative.
  Stagger it across neighbouring strokes so the highlights travel separately.
- Increase y for falling water or decrease it for sparks. For a path that
  turns back vertically, split it at the turn. Use a raw `path` for a
  horizontal chase or precise single-pixel timing.
- The tool interpolates across rows, centring each horizontal band on x.
  Keep the full width inside the plate. A later stroke wins at a crossing
  within the same layer.
- The tool sorts pixels by their position in the colour sequence and
  distributes them evenly among the palette slots. Relative timing is
  approximate where the width changes. The layer's `cycles` sets its
  repeat count, and `colors` sets the highlights and quiet intervals.

Compile into a fresh directory with the same slug. Review the rendered
result before replacing the tracked manifest. These commands start from
the repository root.

```sh
tool=scripts/pixel-scene.py
scene=src/pixel_scenes/kipinakoski
proof=$(mktemp -d)
draft="$proof/$(basename "$scene")"
mkdir "$draft"
cp "$scene/plate.png" "$draft/"
python3 "$tool" trace "$scene" "$draft/scene.json"
python3 "$tool" check "$draft" --at 566 324
python3 "$tool" preview "$draft" "$proof/seam.png" --frame 575
python3 "$tool" export "$draft" "$proof/loop.mp4" --scale 2
```

After review, copy the new manifest into place and verify that it can
be regenerated from the drawing.

```sh
cp "$draft/scene.json" "$scene/scene.json"
python3 "$tool" trace "$scene" --check
```

Keep the drawing and the generated manifest together in Git. The tests
recompile every shipped drawing and compare it with its manifest.

## Review and ship

Play the exported clip on repeat. Watch the wrap, check a reduced-motion
still, then leave it on through a few tracks. Look for ripples on hard edges,
light that flashes out of phase or snow that distracts from the room.
For a revision of a shipped painting, keep the same id and increment
`revision`. Review the plate's provenance and licence before including it.
Stage the plate, manifest and any stroke drawing. Run the scene tests and
open the scene from the desktop's scene chooser. To undo an edit, restore
the previous version of the whole pack.

From a checkout, run the focused suites and exercise the GTK chooser and
editor with the test player. The probes write screenshots to fresh directories.

```sh
scripts/listening-dev.sh test test_listening_pixel_scene test_listening_pixel_loop \
    test_listening_pixel_author test_listening_pixel_documents test_listening_pixel_edit \
    test_listening_pixel_preview test_listening_pixel_canvas
scripts/listening-dev.sh probe "$(mktemp -d)" listening-pixel-scene
scripts/listening-dev.sh probe "$(mktemp -d)" listening-scene-editor
```

Restart the desktop after adding or editing a bundled pack. From **Mix → Scene**
choose **Change…** or **Open scene**, then the new title. **Save as my
room…** keeps it with the current source.
