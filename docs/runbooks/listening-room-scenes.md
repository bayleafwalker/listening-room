# Bring a WorldWindow scene into Listening Room

Listening Room can use a promoted [WorldWindow](../plans/listening-room-worldwindow-scenes.md)
loop as a room's scene. One loop, Long chant, ships with the app; any scene you
import keeps its own copy in your data folder. The import and playback use no
network.

## What you need

- A WorldWindow checkout with a release at `releases/<scene>.yaml`
  (`schema: worldwindow.release/v1`).
- The review record that the release's `record` key names, inside the same
  checkout (`schema: worldwindow.review/v1`, `decision: promote`).
- The lossless FFV1 Matroska master that the release's `master_sha256` describes.
  It may be outside the checkout.
- `ffmpeg` and `ffprobe`, which the Listening Room package already provides.

The release and review may carry other keys; they are ignored. The values that
matter are the schemas, `decision`, `scene`, `scene_digest`, `master_sha256`,
`record` and `promoted`.

## Import

```sh
listening-roomctl scene-import ~/worldwindow/releases/winter-lake.yaml \
  --master /media/worldwindow/winter-lake.mkv
```

Before writing anything, the import checks that:

1. the release schema is `worldwindow.release/v1`;
2. the record path is inside the same checkout (not absolute and with no `..`);
3. the record exists, has schema `worldwindow.review/v1` and `decision: promote`;
4. the record's `scene`, `scene_digest` and `master_sha256` equal the release's;
5. the master's SHA-256 equals the release's `master_sha256`.

A failure prints one plain line naming what disagreed, exits non-zero and leaves
no scene behind. The same is true if the transcode fails or you interrupt it.

A successful import writes under
`$XDG_DATA_HOME/listening-hub/scenes/<scene>/` (default
`~/.local/share/listening-hub/scenes/<scene>/`):

- `delivery.mp4`: the loop the room player uses, at 1440×810 and the master's
  frame rate and frame count. The whole painting is kept. If the painting's
  aspect differs from 16:9, the extra frame area is a blurred enlargement, not a
  black bar.
- `poster.png`: the first frame, for room cards.
- `still.png`: the first frame, shown when reduced motion is on.
- `provenance.json`: the release fields, the review path and decision, the
  master and delivery SHA-256 values, the transcode command and the ffmpeg
  version.

## Choose how it is used

Without an option, the scene is offered in **Views** only:

```sh
listening-roomctl scene-import RELEASE --master MASTER
```

Use it as a built-in room's view, ahead of that room's built-in scene:

```sh
listening-roomctl scene-import RELEASE --master MASTER --room midnight-library
```

The room id is one of `midnight-library`, `night-drive`, `northern-quiet`,
`velvet-circuit`, `after-hours`, `atomic-lounge`, `finnish-discoveries`,
`wizard-valley` or `long-chant`.

Or add a local room after the built-in nine. The name is yours and the source
must already be in Music:

```sh
listening-roomctl scene-import RELEASE --master MASTER \
  --new-room "Winter lake" --source somafm-drone-zone
```

The local room then behaves like any other: preview is silent and inert, Enter
starts its sound, Now shows the loop, and Sound and timer work.

## Check, re-import and remove

```sh
listening-roomctl scene-list
listening-roomctl inspect
```

`scene-list` prints a JSON array of imported and bundled scenes. Each entry has
its provenance, its `source` (`imported` or `bundled`) and `verified`/`state`/
`reason` fields. A scene is not offered when its `delivery.mp4` no longer matches
the recorded SHA-256 or when its delivery, poster or still is missing; the
reason says which. `inspect` includes the same list under `scenes`.

Re-importing the same release says it is already imported and changes nothing.
A different release of the same scene replaces it atomically and keeps its room
choice unless `--room` or `--new-room` is given again.

```sh
listening-roomctl scene-remove winter-lake
```

Removing a scene also removes any local room it added. A built-in room that used
the scene returns to its own built-in view. A bundled scene is part of the app:
it cannot be removed, and `scene-remove` says so. Your own import of a scene
with the same name wins over the bundled copy and can be removed; the bundled
copy then appears again.

## If something is wrong

The import names the disagreement in one line, for example a schema, a review
decision, a scene or digest mismatch, or a master SHA-256 mismatch. Nothing is
installed until every check passes. If a previously imported scene stops
verifying, `scene-list` and `inspect` name the missing file or the SHA-256
mismatch; re-import the same release to repair it, or remove it.
