# O13W: room scenes from WorldWindow releases

Proposed 2026-12-04. The room loops shipped with the app are lightweight Pillow
plates ([visuals](listening-room-visuals.md)); they are not WorldWindow renders.
WorldWindow is a separate, private kernel that animates a painting into a
gate-checked seamless loop and *promotes* a loop only against a recorded human
decision. This outcome lets a listener bring a promoted WorldWindow loop into
their own Listening Room as a room's scene, on their own machine.

Nothing from WorldWindow is copied into this repository: its paintings and loops
are the owner's, and this repository is public. The app gains an import path and
its tests use synthetic releases they generate themselves.

## The release, as the app reads it

A WorldWindow checkout has `releases/<scene>.yaml` (`schema: worldwindow.release/v1`)
with at least `scene`, `scene_digest`, `master_sha256`, `record` (a path relative
to the checkout root) and `promoted` (a date). `record` names a review record
(`schema: worldwindow.review/v1`) with `decision`, `scene`, `scene_digest` and
`master_sha256`. The master is a lossless FFV1 Matroska file, often hundreds of
MB, outside the checkout; its frames form one seamless loop (frame N would equal
frame 0). Other keys may be present and must be ignored, not rejected.

## Acceptance

1. **Import.** `listening-roomctl scene-import RELEASE --master MASTER` verifies, before
   writing anything, that: the release schema is `worldwindow.release/v1`; the record
   it names exists inside the same checkout (no `..` or absolute escape), has schema
   `worldwindow.review/v1`, `decision: promote`, and the same `scene`, `scene_digest`
   and `master_sha256`; and the SHA-256 of MASTER's bytes equals `master_sha256`.
   Any failure exits non-zero with one plain-language line naming what disagreed, and
   leaves no partial scene behind (including when interrupted or when the transcode fails).
2. **Delivery.** A successful import writes, under
   `$XDG_DATA_HOME/listening-hub/scenes/<scene>/` (default `~/.local/share`), a
   delivery video the app's room player plays, a poster, a still for reduced motion
   (from the master's frame 0) and `provenance.json`: the release's fields, the
   record's path and decision, the master's SHA-256, the delivery's SHA-256, the
   transcode command and the ffmpeg version. The delivery has exactly as many frames
   as the master, at the master's frame rate, so it loops without a repeated or
   dropped frame at the seam. The whole painting stays in frame (no crop); if the
   app's room frame has another aspect ratio, the extra area is filled without a hard
   black bar. Re-importing the same release is a no-op that says so; a newer release
   of the same scene replaces the old one atomically.
3. **Use in a room.** `--room ROOM_ID` makes the scene that room's view, ahead of its
   built-in one. `--new-room NAME --source SOURCE_ID` instead adds a local room after
   the built-in eight, with that name and existing source; it then behaves like any
   room: preview is silent and inert, Enter starts sound, Now shows the loop, Mix and
   timer work. Without either flag the scene is only offered in Views.
   `listening-roomctl scene-list` prints the imported scenes (JSON) with their
   provenance and verification state; `scene-remove SCENE` removes one and its local
   room, and a room that used it returns to its built-in view.
4. **Verified at use.** When the app builds its views, a scene whose delivery no longer
   matches its recorded SHA-256, or whose files are missing, is not offered; `scene-list`
   and `inspect` give the reason. No crash, and other rooms are unaffected.
5. **Existing guarantees hold.** An imported loop is shed when off screen and resumes as
   the built-in loops do (2.7.0), counts in `inspect`'s `scene_loop_shedding`, and exits
   cleanly on Ctrl+C with the room on Now (2.7.1). Reduced motion shows the still.
6. **No network, no new listener.** Import and playback make no network connection and
   open no socket beyond the existing session socket.
7. **Documented.** README and CHANGELOG (Unreleased) describe the feature in the
   listener's words; `docs/runbooks/` gains the import steps.

## Ownership

- Implementation: branch `feat/o13w-scenes` from `integrate/o13w`.
- Acceptance (oracle tests and a GUI probe `listening-o13w-acceptance`): branch
  `test/o13w-acceptance`, written independently of the implementation from this
  document. The acceptance author may sharpen criteria with evidence; revisions are
  recorded here with their reason, never weakened to pass.
- Integration owner and real-release verification on the owner's machine:
  the coordinator, on `integrate/o13w`.

## Implementation notes

Implemented on `feat/o13w-scenes`.

- `src/scene_import.py` owns verification, the delivery transcode, poster/still,
  provenance, `scene-list`/`scene-remove`, and the small amount of room data an
  import records. It uses a flat YAML reader for the release and record (unknown
  and nested keys are ignored), hashes the master before any write, and stages a
  complete scene in a hidden sibling folder before moving it into
  `$XDG_DATA_HOME/listening-hub/scenes/<scene>/`. A replacement swaps the
  directories atomically with `renameat2(RENAME_EXCHANGE)` where available.
- The delivery is 1440×810 H.264 at the master's exact frame count and frame
  rate. The whole painting is scaled to fit; a different aspect is filled with a
  blurred enlargement. `poster.png` and `still.png` are made from the delivery's
  first frame, which is the master's frame 0.
- `provenance.json` keeps the release and record fields plus the master/delivery
  digests, dimensions, frame counts and rates, the transcode command and the
  ffmpeg version. A scene's room choice (`room_id`) and optional local room
  (`local_room`) live in the same file, so removing the scene directory removes
  both.
- `ambience.presets()` appends verified imported scenes as ordinary local views.
  `room_catalogue.rooms()` prepends a chosen scene to a built-in room's view
  list and appends local rooms after the eight recipes. Assignments are read
  only while the scene verifies.
- `listening-roomctl` gains `scene-import` (`--master`, `--room`, `--new-room`,
  `--source`), `scene-list` and `scene-remove`. `inspect` gains a `scenes` list
  with the same provenance and `verified`/`reason` state.
- Playback stays on the existing `Scene` path, so imported loops loop, shed off
  screen and appear as stills under reduced motion exactly like the built-in
  loops; no painting or video is added to the repository.
- Tests are in `tests/test_listening_scene_import.py`. They generate a tiny FFV1
  master with ffmpeg and write synthetic release/review YAML, then cover the
  checks, no-op and replacement imports, failed or interrupted writes, delivery
  verification and repair, aspect fill, room overrides, local rooms and the CLI.
- Documentation is in the README, the Unreleased CHANGELOG and
  `docs/runbooks/listening-room-scenes.md`.
