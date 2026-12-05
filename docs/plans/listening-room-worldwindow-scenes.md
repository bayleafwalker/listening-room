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
   the built-in rooms, with that name and existing source; it then behaves like any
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

### 2026-12-04 (scope extension), acceptance author: Long chant and bundled scenes

Criterion 3 is amended: `--new-room` "adds a local room after the built-in rooms" (it said "the built-in eight"). The
coordinator extended the outcome: the app ships a ninth built-in room, Long chant (`long-chant`, source `radio-rivendell`,
scene `long-chant-ritual`). The oracles' room list is now the nine ids, written out in the oracle and not read from the product;
an imported `--new-room` room is the tenth, at index 9. Original failures: `UseTests.baseline` (BUILTIN_ROOMS of eight) failed
11 tests, and the probe's G1b/G8 expected nine rooms with the import at index 8. This is a change of scope, not a weakening:
nothing that was checked is checked less.

## Criterion 8: bundled scenes

Stated before the oracles that judge it. The app ships a read-only scene root beside the user's `$XDG_DATA_HOME` imports
(`src/bundled_scenes/<scene>/` with `delivery.mp4`, `poster.png`, `still.png`, `provenance.json` in the scene-import format;
`LISTENING_HUB_BUNDLED_SCENES` points it elsewhere).

1. The bundled scene is offered with no import: in Views, once, and as Long chant's first view (fallback `moonlit-lake`); it
   is listed by `scene-list` as verified; nothing is written to the user data.
2. Its delivery's SHA-256 equals `provenance.json` `delivery.sha256`; its frame count equals `master.frames` (and
   `delivery.frames`) and its frame rate equals `master.frame_rate`.
3. A user import of the same scene name wins over the bundled scene (the bundled one is not offered beside it); `scene-remove`
   of that import restores the bundled scene and leaves the bundled root unchanged.
4. `scene-remove` of a bundled-only scene refuses (non-zero exit, one plain line) and deletes nothing: the bundled files are
   unchanged, no user data is removed and no scene file is written.
5. A damaged bundled delivery (a changed, truncated or missing delivery, or a missing still) is not offered; `scene-list` gives
   a reason in plain words; Long chant falls back to `moonlit-lake`; other rooms are unchanged; nothing crashes. Judged on a
   copy of the bundled root; the real one is never modified.
6. `provenance.json` in the repository names no absolute local path (`/home`, `/projects`, `/tmp`, `/nix/store`, and similar).
7. In the window: Long chant is in the Rooms grid with its bundled poster; its preview plays the loop inertly; Enter plays it on
   Now; it is shed off screen and resumed, both counted in `scene_loop_shedding`.

Judgement calls recorded with the oracles: the "falls back to moonlit-lake" check expects `moonlit-lake` when that rendered
view is available and no view otherwise (a run without `LISTENING_HUB_ASSETS`; `scripts/listening-dev.sh` sets it). A refusal to
remove a bundled scene may create the importer's empty lock file in the user data; "deletes nothing" is judged as nothing
removed and no scene file written, not as a byte-identical data directory.

### Revision at release (2026-12-04, coordinator)

- `DocumentationTests.test_documented` failed in the 2.8.0 package check with
  "CHANGELOG [Unreleased] does not mention the feature": the release moved the entry
  to `## [2.8.0]`. Criterion 7 asks that the changelog record the feature, so the
  check now accepts the entry under `[Unreleased]` or under `[2.8.0]`, the release
  that shipped it. The required words and the README and runbook checks are unchanged.

### 2026-12-04 (2.8.1), integration owner: the short-loop stall flagged in criterion 5

The stall the acceptance author saw was an app defect, not a property of short loops. The
loop player seeked back only when the timestamp reached the duration exactly; GStreamer
can stop at 3999 ms of a 4000 ms file with no further notify, so the loop froze. Reproduced
in the real player with 1 s and 4 s clips (both froze, 2 s happened to wrap). Fixed in
`next_widgets._Loop`: within `END_SLACK_US` (250 ms) of the end it schedules the seek for
when the remaining time has passed. The probe keeps its 10 s master; nothing in the
criteria changes.


### 2026-12-04 (after 2.8.1), acceptance author: older probes after the ninth room and the 2.7.1 release

O10-PERF (`o10p`), O11-MEDIA (`o11m`), O11F-OBSERVE (`o11fo`) and O11F-TEARDOWN (`o11ft`) have no plan in `docs/plans`;
their acceptance records are the headers of `tests/probes/expected/<name>.checks`, which point here. The ninth room is
this outcome's scope extension, so the consequences are recorded beside it. Every failure below was reproduced on the
released 2.8.0 code before any revision. Per-loop limits and thresholds are unchanged; only the loop count follows the
catalogue, and a total grows by the per-loop amount the original or its ruling stated for each loop beyond the 8 it was
written for. Nothing that was checked is checked less.

Ninth room (loop count from the room catalogue: `o10p.catalogue_loop_rooms()`, the `RECIPES` whose first view is a
`room-*` loop or a bundled `scene-*`):

- o10p G0 failed "G0 fixture: the Rooms grid shows the catalogue rooms with scene loops (8)" (the grid showed 9, Long
  chant first); M0 failed "M0 fixture: 8 catalogue loop rooms (8 distinct loop files) and 16 user-clip rooms" with
  (9, 9, 16). Both now expect the catalogue's count.
- o10p M2r failed "<= 520 MB ... (537 MB total, 34.2 MB per loop)". 520 MB was ruled for 8 loops with 50 MB per loop
  after the first, so the total is 520 + 50 per further loop (570 MB for 9); the 50 MB per-loop limit is unchanged.
  U2r ("723 MB against 670 MB") is re-based the same way: that total plus 50 MB per user clip with a loop. M4-R1 already
  used the measured count; only its name changes (108 for 9 loops; the 144 ceiling is unchanged).
- o11m M0 failed "8 catalogue loop rooms with 8 distinct loop files" with (9, 9). H1 divided the cost after the first
  loop by a literal 7 and placed the warm sample at loop 8, so 9 loops read as 42.8 MB per loop (the cost over 8 loops
  is 37.5 MB) and the Theil-Sen slope ran over a misplaced point; both now use the measured count. H2 (400 MB for 8,
  criterion 3's per-loop cost 40 MB) is 400 + 40 per further loop; P1r (24 threads for 8, the author's "<= 3 per loop")
  is 24 + 3 per further loop; P3-R1's sample count and the finding-9 preview cycle (`cycle % 8`, which skipped the ninth
  loop) follow the count. C1, C3, C4-R2, B2 and D2 already measured the count; only the number in their names changes.
- o11fo K10's name carries the probe's own count of sheds and resumes ("through 4 sheds and 2 resumes"); the expected
  entry now declares those as measured spans. The check still requires at least 2 sheds and 1 resume.
- next (owned by the experience-redesign plan; recorded there): Long chant's two contrast checks are new and the Scene
  "Change…" menu's 4f name lists the ninth view.

Release of [Unreleased] entries (the "Revision at release" precedent above):

- o11ft N3 failed "the CHANGELOG records the fix under [Unreleased] ... [Unreleased] section: '\n'", and o11fo C1 failed
  "the CHANGELOG [Unreleased] section records the inspect addition: scene-loop shedding status". 2.7.1 moved both entries
  to `## [2.7.1]`, the release that shipped them. Each check now accepts its entry under `[Unreleased]` or `[2.7.1]` and
  no other section (2.3.2 also mentions a crash on exit and 2.5.0 mentions inspect and shedding; neither is this entry).
  The required words are unchanged.

Not revised: failures that follow from scene-loop shedding reporting `refused` ("a release found N GL context references
where 2 were expected") are a separate investigation and stay failing.

### 2026-12-04 (later), acceptance author: o11s D3 and Long chant's poster

O11-SHELL (`o11s`) has no plan in `docs/plans`; its acceptance record is `tests/probes/expected/o11s.checks`. On 2.8.0
and since, D3 failed with "D3 thumbnails are card-sized (at most 640 px wide), not full posters" and
`[('scene-long-chant-ritual', 642)]`. Long chant's bundled poster is 720x404. The product scales a poster that has no
card file down to the smallest size that covers 640x360 at the poster's own aspect ratio, which is 642x360 here: card-sized,
not the full poster. The 640 px limit assumed exactly 16:9 posters, so the oracle, not the product, was wrong.

D3-R1 (coordinator decision): a thumbnail is no larger than the smallest cover of 640x360 at its poster's own aspect
ratio (never larger than the poster), with at most 1 px of rounding in each dimension. A rendered 1440x810 poster still
has to fit 640x360 plus 1 px. "Not a full poster" is kept by a negative control: D3n requires every poster that is
larger than its cover to fail D3-R1 at its own full size (720x404 for Long chant, 1440x810 for the rendered rooms).
The original D3 still runs as an uncounted SUPERSEDED line.

### 2026-12-05, acceptance author: o11m R0-R1 kept the 8-loop thread bound

The ninth-room revision above scaled P1r but missed R0-R1, whose name carries no count: its pass condition also
required the threads the media adds, with the entered room and every loop off screen, to stay within
`PAUSED_THREADS_MAX` (24, P1's bound written for 8 loops), not P1r's scaled 27.

- Original check: "R0-R1 the entered room played, and with it off screen the media also let go (@@ streaming threads,
  the still's dmabuf pool watchers aside)"; condition `added non-pool threads <= 24 and streaming_r1 <= 7`.
- Original failure (test/oracle-rev on f23a0e5, o11m run of 2026-12-05): FAIL at 2 streaming threads (within 7) and
  +26 non-pool threads over cold (80 vs 54): GstPlay 9, video-dmabuf-po 8, multiqueue0:src 2, gstglcontext 1,
  gldisplay-event 1, scene-shedding 1, cuda 2, room-session 1, living-light-zones 1. The same run's P1r passed at +24
  against 27 for the 9 loops alone; the entered room adds its session and Living light threads.
- New check: "R0-R2 the entered room played, and with it off screen the media also let go: at most 27 threads added
  (24 for 8, plus 3 per further loop), GLib's worker pool aside, and at most 7 streaming threads, the still's dmabuf
  pool watchers aside (@@ threads, @@ streaming)". The thread bound is P1r's, scaled by the catalogue's loop count
  (`o10p.per_loop_scaled`); the per-loop allowance (3) and the streaming bound (7, one loop's set, not per loop) are
  unchanged, and the bound now shows in the name. R0-R1 still runs as an uncounted SUPERSEDED line.
- Every other count in o11m was re-read against the catalogue on that run: M0, H0-H2, P1r, P3-R1, D2, C1, C3, C4-R2,
  B2 gate/refs and T1 report 9 loops and pass. o10p's G0/M0 already follow the catalogue (revision above).
- Rerun with R0-R2: o11m 73 passed, 0 failed (R0-R2 PASS at 26 threads of 27, 2 streaming; R0 and R0-R1 print as
  SUPERSEDED FAIL). R1 passed on both runs (worst 46.5 and 37.7 ms). o10p: 52 passed, 2 failed (the known C5 and U1
  originals); G0 and M0 pass with 9.
