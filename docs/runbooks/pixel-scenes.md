# Paint a room that moves

The source of a pixel scene is a pair of files. `plate.png` is the finished still
painting. `scene.json` tells the player when and where to light its pixels.
The review tools run the same renderer as the desktop and need no session,
display or audio player.

## Look at Talvisatama

From the repository root, enter `nix develop`. Put the proofs in a fresh
directory so an experiment never overwrites the original.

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
  the editor at partial opacity. Inspect edges at high zoom. On the harbour,
  trace the boundary around the posts, shore ice and reeds.
- `preview` renders a lossless PNG at one zero-based frame. Turn snow off
  when comparing the beacon and its reflection so a passing flake cannot
  hide a change. Both `preview` and `export` accept `--no-snow`.
- `export` writes exactly one silent H.264 loop. The default uses the plate's
  resolution. `--scale 2` repeats each pixel in a 2 × 2 block, taking this
  painting from 1720 × 720 to 3440 × 1440. Use it for odd-sized plates too,
  since the review codec needs even dimensions. Keep this clip out of Git.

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

Edit `scene.json` and rerun `check` after each change. The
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

From a checkout, run the focused suites and exercise the real GTK chooser
with the test player. The probe writes its screenshots to the chosen
directory.

```sh
scripts/listening-dev.sh test test_listening_pixel_scene test_listening_pixel_loop test_listening_pixel_author
scripts/listening-dev.sh probe "$(mktemp -d)" listening-pixel-scene
```

Restart the desktop after adding or editing a pack. From **Mix → Scene**
choose **Change…** or **Open scene**, then the new title. **Save as my
room…** keeps it with the current source.
