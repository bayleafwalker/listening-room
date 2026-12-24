# Pixel scenes

A scene is the view from a room. A listener can take it to another station,
pause it, or save the combination. The room still owns music and ambience.
Choosing a scene changes only the picture layer.

[Talvisatama](../../src/pixel_scenes/talvisatama/scene.json) is the first
painting. The harbour stays still. Horizontal strokes brighten on the water,
a red signal and its reflection share a pulse, and four depths of snow cross
the view. The local score lasts 24 seconds. The 1720 × 720 painting fills a
3440 × 1440 display at two physical pixels per painted pixel on each axis.

[Kipinäkoski](../../src/pixel_scenes/kipinakoski/ARTWORK.md) exercises the
same renderer with a waterfall and campfire. Ten palette cycles drive
30,325 path entries across the falling water, spray, flames and sparks.
The [stroke drawing](../../src/pixel_scenes/kipinakoski/strokes.json)
is optional authoring input. The editor and command-line tool share a
compiler that expands strokes into version 1 paths. A composition test
follows the motion in rendered pixels, including the last-to-first frame
transition.

## From painting to room

1. **Author** a complete still and a small set of changes with the
   [scene editor or command-line tools](../runbooks/pixel-scenes.md).
   Bundled packs live in `src/pixel_scenes/<id>/`. Commit `plate.png`,
   `scene.json` and any editable `strokes.json` together.
2. **Discover** packs with [pixel_catalogue.py](../../src/pixel_catalogue.py).
   It reads bundled metadata once per process using the standard library.
   The desktop and session also check the personal collection's directory
   timestamp so a new save becomes available on the next lookup. Bundled
   ids take precedence. The preset id is
   `pixel-<id>`. A saved mix stores that id and the regular picture settings.
   Cards, the Now accent and the scene description resolve from the current pack.
   Replacing a revision updates existing mixes on restart.
3. **Compile** the selected pack on a worker. [pixel_scene.py](../../src/pixel_scene.py)
   checks the indexed plate, derives masks from the original palette, builds
   the signal samples and prepares each layer. The base image is an array of
   packed RGBA words. Each tick starts with one copy and scatters colour
   changes into that copy. There is no decoded movie or history of past frames.
4. **Show** the painting immediately. [next_pixel_scene.py](../../src/next_pixel_scene.py)
   provides the same paintable interface that Now uses for a local loop.
   A preview and the popped vista can share an active loop. GTK accepts the
   texture on its main thread. Each loop has at most one frame in progress.
   An invisible or paused last viewer stops requests and discards late results.
   Upscaling uses nearest-neighbour sampling. Smaller views use normal GTK
   filtering. The existing time-of-day grade can still apply on Now.
   The painting supplies its own highlights, so the music-driven light
   sampler stays off for this view.

Only bundled and personal packs enter the catalogue. No executable expressions,
paths to external assets, session credentials or network fetches belong in a scene.
An arbitrary image URL cannot trigger a manifest lookup. Ordinary movie
scenes and WorldWindow imports keep their existing playback paths. A
standalone player receives the PNG. Live animation is implemented in GTK.

## Editing and preview

[The editor](../../src/next_pixel_editor.py) keeps undo and redo snapshots
of the drawing. Its [preview](../../src/next_pixel_preview.py) has a private,
seekable clock. One worker renders the latest requested frame with the same
engine as Now. Edits can reuse unchanged paths and layer programs. A late
frame from an older edit is discarded. A failed edit leaves the last good
frame on screen. Layer visibility and mask overlays belong to the preview.

[The document tools](../../src/pixel_documents.py) compile each save into a
temporary folder, copy the indexed plate and any `ARTWORK.md` byte for byte,
then load the result through the player before publishing it by rename.
An unchanged `world.json` keeps its original bytes. An authored history
is compiled with the drawing. [Review records](../runbooks/pixel-reviews.md)
live outside this folder.
Each copy gets a fresh `my-` id and starts at revision 1. **Save copy…**
installs it under the listener's data directory. **Export…** writes the
same pack to a chosen folder. The CLI's `export` produces a silent review
movie. All three leave the source pack intact.

## Clock and composition

The [world architecture and roadmap](listening-room-scene-time.md) adds
independently timed events and scene-wide controls to this local clock.
Both included packs have an optional `world.json` alongside the v1 files.
The editor's Loop mode continues to sample only the local score.

For playback at integer Unix milliseconds `t`, sample
`(t * fps // 1000) % frames`. Frames run from zero through `frames - 1`.
The next tick wraps directly to zero. Do not duplicate the first frame at
the end. Wall time lets a viewer join a loop already in progress. A late
renderer skips to the current tick. Resuming after pause also rejoins the
current tick. A track change never resets the light or weather.

Each layer gets its own NumPy PCG64 generator seeded with the pack seed XOR
the CRC32 of the ASCII layer id. Reordering other layers leaves its tracks
intact. The renderer compiles the tracks once. A frame index gives the same
image after a seek or a reload on the same renderer. No cross-platform
floating point or display timing guarantee is assumed.

Layers draw in array order. Cycle, ripple and light use the original plate
as their colour source and replace affected pixels. Overlapping regions let
a narrow reflection override broad water motion. Snow blends over the
current composite. Put nearby snow last. A new effect belongs in the
validator and compiler with a tiny fixture and a wrap test. A new painting
using the existing effects needs no Python changes.

## Version 1 reference

All top-level fields are required. Unknown fields and duplicate JSON keys
are errors. An id is at most 64 lowercase ASCII letters or digits with
single internal hyphens allowed.

| Field | Meaning and bounds |
| --- | --- |
| `schema` | `listening-room.pixel-scene/v1` |
| `id`, `revision` | Directory name and integer content revision from 1 to 2147483647. Keep the id stable. |
| `title`, `description`, `motion` | Nonempty, single-line printable text. Describe the still for screen readers and motion separately. |
| `accent` | Six hex digits prefixed by `#`. |
| `size` | Integer [width, height] in source pixels, 2–4096 by 2–2160. The plate must be a single opaque palette PNG of that size with up to 256 entries. |
| `focal` | Two fractions from 0 to 1. Each gives the fraction of overflow cropped from the left or top when covering the window. |
| `fps`, `frames` | Integer ticks per second (1–60) and ticks in the full loop (2–14400). |
| `seed` | Integer from 0 to 4294967295. |
| `signals` | Object keyed by signal id. An empty object is valid. |
| `layers` | Ordered array of 1–32 objects with unique `id` and a supported `kind`. |

A signal has integer `cycles` from 1 to floor(frames / 2) and `keys`, an
array of [phase, value] pairs in [0, 1]. Phase increases strictly from 0
to 1, with matching endpoint values. Interpolation uses cubic smoothstep
between adjacent keys. In Talvisatama, the lens and its trail both read
`beacon`. They reach full strength every 144 frames. The water still
moves independently between pulses.

### Masks

Coordinates are integer [x, y] pairs inside the plate, measured from the
upper left. Each `area` or `exclude` contains one or more polygons of at
least three points. Start with the union of the filled areas, erase the
exclusions and then apply every `select` interval. Without an area, snow
starts with the whole plate. An empty result fails compilation.

Each optional `select` field has inclusive integer [low, high] bounds.
`red`, `green` and `blue` range from 0 to 255. `red_minus_green` and
`red_minus_blue` range from −255 to 255. These tests run against the
original palette. They keep warm windows distinct from blue water even at
a dim point in a pulse.

### Layer kinds

RGB triples use integer channels from 0 to 255. Opacity and strength are
fractions from 0 to 1. Layer cycle counts are positive integers up to the
frame count, with tighter bounds below.

| Kind | Required fields beyond id and kind | Optional fields |
| --- | --- | --- |
| `cycle` | `path`, `colors`, `cycles` | `opacity` (default 1) |
| `light` | `area`, `signal`, `dim`, `strength` | `exclude`, `select` |
| `ripple` | `area`, `cycles`, `delta` | `exclude`, `select`, paired `signal` and `dim` |
| `snow` | `count`, `cycles`, `color`, `fall`, `drift`, `size`, `opacity` | `area`, `exclude`, `select` |

- **Cycle** rotates a sequence of 2–256 RGB colours along at least two
  distinct pixels in path order. At tick `f`, pixel `i` takes colour
  `(i - floor(f * cycles * n / frames)) mod n` for `n` colours. A short
  sequence repeats down a long path. Require `cycles * n <= frames`.
  [The five-pixel example](../runbooks/pixel-scenes.md#plan-motion-on-the-grid)
  moves one lit point by changing only the palette offset.
- **Light** blends the plate toward the RGB `dim` by
  `strength * (1 - signal)`. A signal value of 1 restores the painting.
- **Ripple** assigns horizontal runs to 128 phase buckets and four speeds.
  Two crossing waves select one of 64 shades per palette entry. RGB
  `delta` bounds the colour swing on either side of the original colour.
  With a signal, interpolate from `dim` to the shaded colour. Choose a low
  cycle count so individual flashes remain legible at the selected fps.
- **Snow** generates 1–4096 tracks. Set nominal `fall` from 1 to twice
  the height, signed `drift` within one width, and `size` from 1 to 4
  (footprints of 1, 2, 4 or 7 pixels). Travel distances are in source
  pixels per traversal with seeded variation. Tracks wrap at the edges
  and fade at their phase boundaries. Allow at least eight frames per
  traversal. `color` and `opacity` govern the ink.

## Failure and rollback

An invalid manifest or missing plate is skipped during discovery. A
compilation or rendering error leaves the available still visible.
Reduced motion and the still controls use the plate without starting
a renderer. The session can keep playing even if the picture fails.

To stop an effect, choose still artwork or change the scene. To undo
a pack revision, restore the entire directory, rebuild and restart the window.
Before removing a pack entirely, save affected mixes with a different
scene. There is no database migration. Bump the schema for incompatible
interpretation changes and keep the old reader until its packs migrate.
