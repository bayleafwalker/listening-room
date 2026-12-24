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

## Review and ship

Play the exported clip on repeat. Watch the wrap, check a reduced-motion
still, then leave it on through a few tracks. Look for ripples on hard edges,
light that flashes out of phase or snow that distracts from the room.
For a revision of a shipped painting, keep the same id and increment
`revision`. Review the plate's provenance and licence before including it.
Stage the two source files, run the scene tests and open the scene from the
desktop's scene chooser. To undo an edit, restore the previous pair together.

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
