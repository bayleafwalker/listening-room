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
  import records. It reads the release and record with PyYAML's safe loader
  (unknown and nested keys are ignored, duplicate keys are refused and dates stay
  text), hashes the master before any write and refuses it if its identity changes
  before the transcode finishes, and stages a complete scene in a hidden sibling
  folder before moving it into `$XDG_DATA_HOME/listening-hub/scenes/<scene>/`.
  Imports and removals serialize through a lock file; stale staging and old-copy
  folders from a crashed attempt are reaped after an hour. A replacement swaps the
  directories atomically with `renameat2(RENAME_EXCHANGE)` where available.
- The delivery is 1440×810 H.264 at the master's exact frame count and frame
  rate. The whole painting is scaled to fit; a different aspect is filled with a
  blurred enlargement. `poster.png` and `still.png` are made from the master's
  frame 0 with the same composition, so the still does not inherit the delivery's
  loss.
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

## Acceptance revisions

### 2026-12-04, acceptance author (oracles `tests/test_listening_o13w_oracles.py`, probe `tests/probes/listening-o13w-acceptance.py`)

Each entry sharpens a criterion where the original wording could be met by an implementation that defeats its
purpose. None weakens a criterion; the original sentences above stand.

1. **Criterion 1, the refusal line.** "one plain-language line" means exactly one non-empty line on stderr and stdout
   together (no usage text, no traceback), naming the disagreeing item (schema, decision, scene, scene_digest,
   master_sha256, record path or master bytes). Why: an argparse usage dump or a traceback is not a line a listener can
   act on, and a one-word "error" does not name what disagreed.
2. **Criterion 1, the scene name.** `scene` becomes a directory name, so it must be a single safe path component. A
   release whose `scene` is `../x`, `a/b`, an absolute path, `..` or empty is refused before anything is written, as any
   other disagreement. Why: otherwise the "no `..` escape" guarantee for `record` is bypassed through `scene`.
3. **Criterion 1, the flags.** An unknown `--room` id, an unknown `--source` id, or `--new-room` without `--source` is
   refused before anything is written. Why: "verifies, before writing anything" must cover every input, not only the
   release.
4. **Criterion 1, interruption.** "No partial scene behind" is read on the filesystem: after a failed or interrupted (SIGINT
   or SIGTERM) first import there is no file under `scenes/` at all (staging included). After a failed or interrupted
   replacement the earlier scene is byte-identical and still verified.
5. **Criterion 2, frames.** "exactly as many frames, at the master's frame rate" is measured with
   `ffprobe -count_frames` (count equal; average and nominal rate equal). "Without a repeated or dropped frame at the
   seam" is measured on pixels: every delivered frame k is nearest to master frame k within one frame, the first is
   close to master frame 0, and the last is closer to the master's last frame than to frame 0.
6. **Criterion 2, the painting.** "Whole painting in frame, no hard black bar" is measured with edge markers (red left,
   green right, blue top, yellow bottom) on a 2.33:1 master: all four are present and sharp, the painting's aspect is
   preserved within 6%, and no band outside the painting (at least 3 px thick) is more than 80% near-black.
7. **Criterion 2, the still.** At least one image beside the delivery is master frame 0 with the whole painting (not
   only a poster that is a crop).
8. **Criterion 2, re-import.** A no-op exits 0, says so in words (already, unchanged, up to date, nothing to do) and
   rewrites no file (hashes, mtimes and inodes unchanged).
9. **Criterion 2, atomic replacement.** While a newer release replaces an old one, a reader polling the scene directory
   never finds it absent or with a `provenance.json` that does not match the delivery beside it, and no staging or old
   copy remains afterwards.
10. **Criterion 3, scene-list.** Each entry carries the scene name, the master SHA-256, a verification-state field, and,
    when the scene is not verified, a reason in plain words. `scene-list` exits 0 even when a scene is damaged, and a
    damaged scene does not hide a good one.
11. **Criterion 4, what counts as damage.** A delivery whose bytes changed (one appended byte, one flipped byte,
    truncation), a missing delivery, or a missing still or poster is not offered; the room returns to its built-in view,
    other rooms are unchanged, `ambience.presets()` no longer lists the scene.
12. **Criterion 5, the probe.** The probe's loop is a 10 s master, because a 2 s loop stalled at its last frame in the author's
    probe stand-in. Whether the app restarts very short loops is not part of this outcome, but is flagged for the integration owner.

### 2026-12-04 (later), acceptance author: oracle defects found on integrate/o13w

Five of the six oracle failures seen on the merged branch were oracle defects (the sixth was an artefact of running the
suite from the acceptance worktree, whose README and CHANGELOG predate the implementation). Fixed in
`tests/test_listening_o13w_oracles.py`; no criterion is weakened.

1. `test_scene_list_states_provenance_and_verification`, `test_interrupt_leaves_no_scene_and_keeps_the_old_one` (SIGINT, SIGTERM),
   `test_damaged_scene_does_not_hide_a_good_one`. Original failure: "a verified scene must show a verified state: {... 'verified': True,
   'state': 'ready', 'reason': None ...}". The oracle's vocabulary for string states did not include `ready`. Now a boolean state
   field (`verified`) is authoritative and must be true; string states are only judged when there is no boolean, and `ready` counts.
   A damaged scene is still required to show `verified: false` (or a non-verified string) and a reason; the damage tests, which
   passed unchanged, prove the two are distinguishable.
2. `test_whole_painting_in_frame_without_bars_and_frames_are_the_masters`. Original failure: "the painting is stretched or squeezed:
   320x159 in a 320x180 frame". The delivery lays the sharp, contain-scaled painting over a blurred cover-scaled copy; for a 2.33:1
   master the cover crop is horizontal, so the copy's top and bottom markers are larger than the painting's and the detector, which
   took the largest region per colour, bounded the wrong rectangle. The detector now keeps the three largest regions per colour and
   takes the smallest set of one per colour that is geometrically a painting (left/right markers span the rectangle's full height,
   top/bottom markers most of its width). Aspect, marker-span, black-band and frame-accuracy assertions are unchanged.
3. `test_still_is_master_frame_zero_and_poster_is_an_image`. Original failure: distances 21.6 and 19.0, from the same wrong
   rectangle. Same fix; threshold unchanged.
Negative controls on ffmpeg output with the fixed detector: product-style blurred fill gives aspect 2.32; a stretched delivery gives 1.78
(fails the 6% aspect check); a cropped delivery has no marker set (fails); black padding is found and fails the black-band check.
