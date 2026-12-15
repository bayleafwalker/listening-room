# O20: the operator's first look at 2.9.2 (2026-12-06)

The operator ran 2.9.2 on the workstation and reported:

> Long chant: actual video is nice, though low resolution image. Issue is that the snow
> fall in the main window is not particularly realistic or in-situ. Also controls for the
> separate video player should be more 'in-built', e.g. maybe just a separate toggle lets
> you pop out the video player or keep it in the main window.

Causes found by the coordinator:
- Long chant's bundled `delivery.mp4` is 1440×810 at 1.3 Mbit/s, upscaled from the
  kernel master, which is 960×412 (`master.mkv`, FFV1). The scene declares only the
  `review` (960×412) and `smoke` outputs. The painting is 1915×821.
- Seasonal weather (`src/room_hours.py`) draws at most 60 particles inside axis-aligned
  rectangles per scene (Long chant: `(0.0, 0.06, 1.0, 0.30)`), with no depth, wind,
  occlusion or local light.
- Video and vistas open a separate mpv window (`src/ambience.py`, `--force-window`,
  `--geometry=960x540`).

The coordinator wrote these criteria from the report. Each outcome's oracle author owns
the tests and adversarial scenarios. Implementers own design, decomposition and repair.
The coordinator is the integration owner and releases. Revisions are recorded under each
outcome, never by weakening a criterion.

## O20V: video in the window, with a pop-out toggle

1. Video (Watch, and vistas played as video) plays inside the main window by default,
   with in-window controls: play/pause, seek, volume, stop, and Pop out. No separate
   window appears unless the listener pops the video out.
2. One toggle (a Pop out / Bring back button in the controls, plus a keyboard shortcut)
   moves the playing video between the main window and a separate window. Position
   carries over within 1 s, and the audio gap is at most 300 ms.
3. The placement is remembered between videos and launches (Preferences shows it).
4. Closing the popped-out window brings the video back into the main window and does not
   stop it. Stop stops it.
5. With the main window hidden or on another page, audio continues and no frames are
   rendered off screen.
6. Existing guarantees hold: the room pauses and resumes around Watch; exit paths and
   Ctrl+C leave no player behind; there is no second decoder; `listening-roomctl inspect`
   reports the video's placement (`window` | `popped`).
7. Embedded 1080p30 playback drops at most 2 % of frames on the probe host and keeps the
   GTK thread responsive (the existing probes' budgets).

Escalate when: no embedding route works on GTK4/Wayland without a second decoder, or the
placement change cannot avoid restarting the stream.

### O20V acceptance revisions

2026-12-06, acceptance author (`tests/test_listening_o20v_oracles.py`, `tests/probes/listening-o20v-acceptance.py`).
No criterion is changed. Where a criterion needs a public surface that does not exist yet, the oracles assume only
this contract (an implementer may add more; these are the lines the oracles read):

- oracle contract: the session command `video` accepts `{'action': 'placement', 'placement': 'window' | 'popped' | 'toggle'}`
  (answers at once, like stop). It is refused with a session error when no video plays or the value is unknown.
- oracle contract: the session command `video` accepts `{'action': 'seek', 'position': SECONDS}` (absolute) while a video
  plays; pause and play stay the room's `transport` actions.
- oracle contract: the snapshot's `video` object (null when nothing plays) has `placement` (`window` | `popped`) from the
  moment it appears, `position` (seconds, float), `rendering` (bool: frames are being drawn on a visible surface) and
  `frames` = `{'shown': N, 'dropped': N}` (cumulative since the video started).
- oracle contract: after a placement change `video.last_move` is `{'from', 'to', 'audio_gap_ms', 'position_shift_s',
  'restarted'}` (the product's own measurement of the move; `restarted` is false when the stream was not reopened).
- oracle contract: the setting `video_placement` (`window` default | `popped`) is in the snapshot's `settings`, accepted by
  the `settings` command, changed by every placement change, kept between videos and launches, and the placement a new video
  opens in. Preferences shows it in a row whose title or subtitle contains "Video" and "pop".
- oracle contract: `listening-roomctl video pop-out` and `listening-roomctl video bring-back` send the placement action;
  `listening-roomctl inspect` prints the snapshot's `video` (with `placement`).
- oracle contract: in the window, the video's in-window controls are buttons or scales found in the main window's widget
  tree by accessible label or tooltip: "Play" or "Pause", a seek scale (a `Gtk.Scale` named or labelled "Seek"), "Volume",
  "Stop" and "Pop out" (labelled "Bring back" while popped); the keyboard shortcut is whatever row of `next_window.SHORTCUT_PAGES` mentions "Pop out" or "Bring back" (the probe reads its action from there).
- oracle contract: a popped-out video lives in a toplevel of the application's own process whose title starts with
  "Video"; closing that toplevel is the listener's close (the session sees `video` `placement` `window`). While embedded
  there is no such toplevel and no other process opens a mapped X window for the video.
- oracle contract: "no second decoder" is read as the number of processes holding the video file open (at most one); a
  popped window or embedded surface may be the application's own process or one player process.
- oracle contract: the probe's video is a local file served as a Watch URL through a patched `online_services.preview_link`
  (kind `youtube`, url the file path) and the real `room_session.Backend.start_video`; a different fixture seam is
  not needed.
- oracle contract (revision 9, from the coordinator's rulings and the rework at ce5fb87): vistas and Watch share the one
  `video_placement` setting; the snapshot's `layers.picture` has `view` (`window` | `popped`) and `embedded`; with no
  video playing, the `video` placement action and the shortcut act on the vista; a vista from a link (the session's
  `link` command with `destination: picture`) follows the same criteria through its own embedded player.
- oracle contract (revision 7): a vista is the room's picture layer chosen with the existing `layer` command
  (`{'layer': 'picture', 'action': 'select', 'preset_id': ...}`). It follows criteria 1-4 like Watch: chosen, it plays in
  the main window and no process maps a window of its own; the same Pop out / Bring back control and shortcut move it to a
  toplevel of the application's own process whose title starts with "Video" or "Vista" and back; closing that toplevel
  brings it back; the placement is remembered for the next vista; one process holds its file.

#### Probe revisions (2026-12-06, acceptance author, after the implementer's run on 645bda2: 47 passed, 14 failed)

No threshold, tolerance or check was relaxed or dropped. Each revision names the original failure and why it was a
probe defect; each new method was run against a deliberately broken variant of 645bda2 to show it still fails there.

1. `holders()` (P0, A4, X0 for quit/sigint/sigterm; original: holders `[]` while the app played the file). The
   `except OSError` wrapped a process's whole fd loop, so one fd closed between listing and `readlink` skipped the
   process. Python 3.14's `Path.iterdir` lists eagerly and closes its own directory fd first, so the probe's own process,
   which is the app's and now holds the file through libmpv, was always skipped. Now an error skips that fd only.
   Finding more holders makes the "no holder" and "one decoder" checks stricter, not looser.
2. Window actions (T2j, T2l, M2; original: placement still `popped`, "no such row"). `activate_action` got the bare
   name (`video-pop`, `preferences`); GTK4 needs the group prefix, so nothing ran, and T2l passed only because the
   placement never changed. The full name is used, T2j/T2l/M2 also require the activation to succeed, and a new T2i2
   requires the table's accelerator to be installed for the action.
3. Pictures (V1c, T2b, T2k, M1; original: magenta 0.502 in the "main window" while popped). The screenshot grabbed the X
   screen at (0, 0); Xvfb has no window manager, so the popped Video window also maps at (0, 0) (probe evidence:
   `('Video · Magenta test', 0, 0, 960, 600)` over `('Listening room', 0, 0, 1210, 810)`) and covered the main window. On
   main the same artifact made V1c/T2k pass falsely. The main window's own widget tree is now rendered with its GSK
   renderer; a new T2m requires the popped window's own render to show the picture.
4. exit-quit (X1, X2; original: status None, child still alive). The child pumped the main context by hand for 90 s,
   so `app.quit()` could not end it. It now runs `Gtk.Application.run` as `listening-room` does (as
   listening-exit-paths does) and closes the application's windows; X1 also requires `RUN-RETURNED` and no `NO-EXIT`.
5. Fresh readings (V1f, H1, H2; original: 28.33→30.87 on nominal 2 s; 825/858/858; 896/903/903). The snapshot is only
   as new as the last controller refresh (0.25 s in pump) and its frame counter is the player's report (every 0.5 s),
   so frames drawn before a hide were counted after it, and V1f used nominal times. Readings are now taken right after
   a refresh with their own times, and the counter before a hide at a report edge (at most one 20 ms poll old).
6. F2 (original: p99 114-241 ms at load 13-23; 47/64 ms quiet). The probe called `controller.refresh()` on the GTK
   thread on every iteration for a quarter of each second: its own IPC load on the measured thread. Refresh now runs
   off the GTK thread at 4 Hz, as the session daemon does. Before the HD fixture starts, the probe waits (at most 300 s)
   for a 1-minute load of 8 or less (half the host's 16 CPUs), records the load, and labels a failing F2 INCONCLUSIVE on a busy host; it still fails (an overloaded run is
   never a pass). New F2b judges the GTK thread's lateness minus its run-queue wait (`/proc/thread-self/schedstat`), the
   part the product causes, with the same budgets.
7. Vistas (coordinator ruling: criterion 1's "vistas played as video" is in scope). New VS0-VS7 with a cyan local vista
   preset; the probe routes the picture layer to the real backend as it does video. The room's Now scene already opens
   a local vista's file in the application's own process (a GStreamer scene loop that keeps its file for the life of
   the process, by design), so after Stop (VS6) only a holder other than the application is a leftover player. Limit:
   "one decoder" counts processes, so two decoders inside the application's process are not told apart.
8. H1's page change is a 250 ms crossfade during which Now and its picture are on screen. Frames at the fixture's 30 fps
   for the measured time until no Gtk.Stack in the window runs a transition are not counted as off screen; after that
   the oracle (2 in-flight frames, then none) is unchanged.
9. Vistas, second step (coordinator: one shared `video_placement`; rework ce5fb87). New VS1d, VS2c, VS3b (the snapshot's
   `view` and the shared setting follow the vista), VS8 (the session's placement action moves the vista when no video
   plays) and VL0-VL4 (a link vista, green, through the patched `preview_link` with the `picture` action: no window,
   in the main window, one decoder, Pop out to its own window, close brings it back, Stop leaves nothing).
10. Window renders (follow-up to 3): a render can come back all black, without even the window's own controls, when
   the window has no render node between frames (seen 3 times in 5 runs: V1c, T2k). That is no reading, so the render
   is retried after a frame for at most 1 s; a window that stays all black is judged as it is.
11. X window titles (first run on ce5fb87: VS2b/VS7 reported the application's own "Vista · Cyan vista" toplevel as a
   foreign player window). GTK writes WM_NAME in Latin-1 when it can, and the probe decoded it as UTF-8 ("Vista �
   ..."), so it never matched the Gtk title. Titles are decoded as UTF-8, else Latin-1. A real player window (main's
   and 645bda2's mpv "Vista · ..." window) has no Gtk toplevel of that title and is still reported.
12. Vista fixtures (first run on ce5fb87: VL0 premise failed, "Picture unavailable"). The session resolves a link twice
   (`open_link`, then `start_picture`, which requires a URL), so the patched `preview_link` answers the link with a
   canonical link and that with the local green file. The cyan preset gains a grey still, as the catalogue's local
   vistas have one, so "gone from the main window" while popped is judged against what Now shows in its place.


## O20W: weather in situ

1. Weather falls only where the painting shows open air: per-room weather masks follow
   the painted sky, windows and panes. No particle pixel lands on interior surfaces,
   frames, mullions, figures or foreground objects (at most 1 px of anti-aliasing past the
   mask).
2. Depth: at least three distance layers scale size, speed, opacity and blur with
   distance (far flakes small, slow, dim; near flakes large and motion-blurred). Rooms
   with a depth map assign layers from it.
3. Motion: a slowly varying wind field is shared within a window, with per-particle sway
   of 0.3–1.5 Hz at random phase. Petals and leaves tumble. The distribution shows no
   rows, grid or visible repetition.
4. Light: particles take the hour grade and the plate's local light (bright near lamps,
   dark in shadow). Particle luminance tracks the plate's blurred luminance under them.
5. Particles enter from the mask's upper edge or fade in over at least 0.5 s. None pop
   into view mid-air. Density changes slowly, in gusts.
6. WorldWindow rooms use the release's own sky/envelope/depth maps; Long chant included
   (see O20K for the map contract).
7. Budgets: reduced motion stills the weather; a window that already shows rain gets
   none; the particle ceiling is set by a stated frame-time budget at 3440×1440 rather
   than the old 60; Living light and the hour grade are unchanged.
8. A contact sheet of every room in each season, at night and by day, is produced for
   the operator's look. That look is the acceptance gate for realism.

Escalate when: a room's painting gives no defensible open-air region (say which), or the
budget cannot reach a convincing density.

### O20W acceptance revisions

#### 2026-12-06, acceptance author: no criterion changed; how each is measured

Files: `tests/test_listening_o20w_oracles.py` (oracles, their negative controls, and the product tests on
`room_hours.compose`), `tests/probes/listening-o20w-acceptance.py` (the same oracles on the real window's layer;
manifest name `o20w`), `tests/probes/o20w_contact_sheet.py` (criterion 8). The oracles measure; none reads the
implementation's masks, tables or seeds. Particle pixels are the difference between a frame with the weather and
the same frame without it (same plate, room, season, hour and instant).

Oracle contract (the only surface assumed beyond what main has; change it only by recording a revision here):

- OC1. `room_hours.compose(image, phase, season=None, room_id=None, t=0.0)` renders what Now draws, weather
  included, as a pure deterministic function of its arguments and `t` (any `t >= 0`, no wall clock, frame counter or
  state kept between calls); `season=None` is weather off with the hour grade unchanged; any image size. The
  `regions` argument is not used. Long chant's image is the painting without letterbox bars (about 2.33:1).
- OC2. `room_hours.MAX_PARTICLES` (the ceiling at 3440x1440) and `room_hours.FRAME_BUDGET_MS` (the weather draw
  budget at 3440x1440 that set it, at most 16.7) exist, and `room_hours` states the reasoning (it mentions 3440).
- OC3. `src/bundled_scenes/long-chant-ritual/{sky,envelope,depth}.png` are the release's maps: 8-bit grayscale,
  the painting's native aspect and at least 1915 px wide, sky 255 = open air, depth 255 = nearest. The weather
  follows them.
- OC4. Local light is sampled from the plate image given to `compose` (blurred), not from a precomputed map.
- Probe only: `HoursLayer.started` is the monotonic origin of the weather clock, `do_snapshot` draws the weather
  at `monotonic() - started`, `_weather(snapshot, width, height)` builds one frame, `layer.motion` False draws none.

Reference masks (criterion 1, 6): drawn by hand from the paintings as polygons under a 5 % grid (Long chant from
`still.png` rows 96-713, the painting without its bars; Northern quiet and After hours from `src/artwork`). `air` is every
defensible open-air pixel (sky, haze, water, distant trees; not towers, the island, branches, trunks, frames,
walls, rails, figures or foreground), `sky` the unmistakable part. A particle pixel outside `air` dilated by
1 px plus 0.4 % of the width (antialiasing plus the hand-drawing tolerance) fails; the weather must also cover
at least 0.05 % of `sky` per frame. If the implementation's mask is better than my drawing the tolerance is the
place to revise, here, with the evidence.

One test per criterion (`O20W*` classes; the probe checks `W*` repeat them on the window):

1. `test_1_*`: mask on Long chant (four seasons, 958 px and 1915 px), Northern quiet and After hours; rain windows
   (Midnight library, Night drive) show no particle pixel at all. (Night drive: revised 2026-12-08, fourth entry.)
2. `test_2_*`: three or more layers by tracked-flake size terciles; near/far size >= 1.6, speed >= 1.4, opacity
   >= 1.15, rank correlation size-speed >= 0.4 and size-opacity >= 0.3, near blurred more than far (softer edge or
   elongation); Long chant's flakes follow `depth.png` where it varies under the weather.
3. `test_3_*`: tracked sway per flake in 0.25-1.6 Hz for 80 % of flakes (median 0.4-1.2, spread, random phase,
   concentration <= 0.5) after removing the shared wind (the per-frame median step), wind power mostly below
   0.3 Hz; petals and leaves change aspect while falling; no rows (Rayleigh periodicity <= 0.5) and no lattice
   or copy (autocorrelation peak off the origin <= 0.25) in eight frames over 24 s.
4. `test_4_*`: night flakes <= 0.88 of day brightness and golden-evening flakes redder (+0.04 red/blue); over a
   plate that rises from near black to bright, flake luminance tracks the plate's blurred luminance (rank
   correlation >= 0.5, shadow quartile <= 0.65 of the lit quartile, which plain alpha blending of white does not meet).
5. `test_5_*`: births of tracked flakes are at the upper edge of where the weather falls (read from the union of
   its pixels) or fade in over 0.5 s or more; at most 3 % of tracks may be unexplained (tracking noise); density
   varies by at least 5 % but never by more than 30 % of its mean in one second.
6. `test_6_*`: the three maps exist at native size, `sky.png` contains the unmistakable sky and claims at most 3 %
   outside the painting's open air, and the weather stays inside it.
7. `test_7_*`: ceiling and budget stated; at least 100 flakes seen at once on Long chant (the old 60 reads as
   too few; revisable by the operator's look); never above `MAX_PARTICLES`; the grade-only render of a fixed
   image is byte-identical to 2.9.2 (digest pinned); rain windows get none. Probe: one frame at 3440x1440 builds
   within `FRAME_BUDGET_MS` at p95, the frame clock keeps 17 frames a second, reduced motion stills the weather.
8. `test_8_*`: `tests/probes/o20w_contact_sheet.py OUTDIR` writes one sheet per season (every room by day and by
   night) and a winter motion strip per room; the probe writes them into its output. The look is the operator's.

Negative controls (`OracleControls`) pass without the feature: a spill, a flat-size field, no or too fast sway, no
wind, a grid, mid-air births, steady and flickering density are each rejected, and compliant synthetic weather accepted.

On main the product tests fail cleanly (assertions, no errors): rectangle masks spill onto towers and branches,
no depth, sway at 0.1 Hz, 60 flakes, the grade not applied to flakes, no maps, no budget constants. Passing on main
and kept as regressions: rain windows get none, the grade pin, After hours' cloud rectangle inside its sky.

#### 2026-12-06 (second entry), acceptance author: revisions after the first implementation (9ee3349, then 7eb9646)

The implementer claimed four of the oracles were wrong. Each was checked against the criteria and the paintings;
what was wrong is revised here with the original failure and the reason, and what was right still fails.
The criteria text is unchanged and no bar was lowered to pass; where a number moved, it moved because the measure
was reading the rendition or my drawing, not the weather.

1. Criterion 1, reference masks. Original failures on 9ee3349: After hours 2.9k-9.0k px, Northern quiet 3k-31k px,
   Long chant 11k px. Ruled: three of my drawings were wrong and are redrawn; the rest stands.
   - After hours: I had excluded the strip of city between the building's wall (x 0.168) and the end of its roof
     overhang (x 0.215), and the whole city seen between the rails. Both are open air. Now in `air`; the rails, posts and base
     wall are drawn as solid bands, so a flake on a rail or post still fails. On 7eb9646: 0 px outside.
   - Northern quiet: I had excluded sky seen between the pine's branches and between the spruces, and the lake
     below y 0.62. Now `air` takes every sky-coloured pixel of the painting (light, nearly grey) in the branch and
     spruce boxes, and the lake to y 0.77 (and to the right edge above y 0.56). STANDS: flakes on the right-hand
     spruce crowns (x 0.72-0.99, y 0.2-0.45; 4.5k-24k px on 7eb9646) are snow on dark trees of the near bank, which
     the criterion rules out ("no particle pixel lands on ... foreground objects"); the operator's complaint was
     snow drawn on things. Falling in front of far forest and the lake is allowed and no longer fails.
   - Long chant: I had cut the floating island's top at y 0.05; its left canopy starts at y 0.13 and the right at
     y 0.08, so open sky down to those lines was mine to include (11k px of the original failure). Strays on 7eb9646: 6-36
     px.
   - A hand-drawn mask is not exact, so a stray allowance is added on top of the 1 px antialiasing and 0.4 % drawing
     dilation: 0.003 % of the open air per frame (about 7 px a frame on Long chant at 958 px).
   Harness fix: the contact-sheet module put the checkout's own `src` first on `sys.path`, so judging another tree
   (`LISTENING_O20W_SRC=<tree>/src`) mixed two trees after the contact-sheet test ran; it now honours that variable.
   This explains the large Long chant strays seen in some of the first runs; they were not the implementation's.
2. Criterion 6 (`test_6_long_chant_uses_the_releases_own_maps`). The kernel's `sky.png` is rectangular and
   conservative: it leaves out the gap between the castle and the great tower, which the painting shows as sky. It
   contained 0.88 of my unmistakable sky, against a bar of 0.95. Ruled: the bar read the kernel's caution as a
   defect. What matters is that the map claims no solid (still at most 3 % outside my open air, and the weather
   stays inside it: unchanged and passing) and that it is a real area for weather. Now: at least 0.6 of the
   unmistakable sky and at least 5 % of the painting. The sky map is not the implementer's code (kernel release).
3. Criterion 4, local light on Long chant. Original on 9ee3349: flakes 0.71 against a shadow/lit bar of 0.65. The ramp
   plate spanned the whole width but Long chant's open air is only the right three quarters in two blocks, so the
   plate under the flakes spanned quartiles 0.51-0.68 (ratio 0.75) and no honest tracking could reach 0.65 of a plate that
   varies by 0.75. Ruled: oracle fault. The ramp now spans the open air's own width, and the limit is normalised
   by the plate's own spread: 0.5 + 0.5 x (shadow/lit plate luminance); the rank correlation bar (0.5) is
   unchanged. Plain white alpha blending still fails it (checked on main: 0.85 against about 0.67).
4. Criterion 3, sway and wind. Original on 9ee3349: 57 %, 26 %, 27 % of sways inside the band, wind power
   below 0.3 Hz of 22 %, 87 %, 77 %, After hours' median 0.11 Hz. Ruled: the measure was reading whole-pixel sprite
   placement (steps of 0 or 1 whose per-frame median is 0, and sway under a pixel snapped to steps), not the
   weather; 7eb9646 places sprites at sub-pixel positions. The wind is now the 20 %-trimmed mean step, not the median, over flakes
   followed for 1.5 s (the sway still from those followed for 3 s); the bars are unchanged (80 % inside 0.25-1.6 Hz,
   median 0.4-1.2 Hz, spread, random phase, wind power below 0.3 Hz at least 50 %). On 7eb9646: 92 %, 98 %, 98 % inside, medians 0.82-0.91 Hz,
   wind power 82-96 %: passes.
5. Criterion 5, pop-in. Original on 9ee3349: 17-32 % of tracked flakes against 3 %. Ruled: partly the oracle. The
   tracker counted as births (a) flakes whose steady peak is under 24/255 and flicker across the 8/255 threshold,
   (b) a flake that reappears within 10 frames and two gates of a blob seen there, (c) flakes emerging next to
   something solid by my reference mask (a mullion, branch, tower, rail: not mid-air). Those are now counted apart
   and reported, not as pop-ins. What still counts, at full strength in open air away from the weather's upper edge
   and any solid: the negative control (flakes that reappear whole at a fresh mid-air spot every 2.5 s, replacing the
   earlier same-place blinking, which is flicker) is rejected. The bar (3 % of tracks) is unchanged.
6. The 9ee3349 ceiling of 710 and 7eb9646's 466 both far exceed the criterion 7 density bar (at least 100 flakes
   seen at once on Long chant at 1915 px; 466 is above it and below the 3440x1440 frame budget it is set from), so
   the drop from 710 to 466 still meets it: `test_7_*` pass on 7eb9646.
7. Million tests and probe changes by the implementer (reviewed against the originals): `test_regions_come_from_the_paintings_own_skies`
   (exact rectangle -> "one region clear of the building"), `test_outdoor_sky_overrides_tuning_smoke` (rectangle
   equality -> the smoke rectangle is outside the mask and the open sky over the lake is inside),
   `test_no_weather_where_the_scene_already_shows_rain` (rain rectangles removed from the maps),
   `test_particles_never_leave_their_regions` (zero changed pixels outside the open-air mask, now for every season;
   it judges the implementation by its own mask, so it is a self-consistency check and `test_1_*` is the independent
   one), the draw-path test (every sprite inside the mask node at the painting's place), the bound test (drawn per
   frame at most the ceiling, fireflies' glow rate unchanged), probe H4e (`not layer.weather and not layer.regions`) and H4b
   (`0 < layer.drawn <= MAX_PARTICLES`; the name still says 60). Ruled: each keeps its original intent (confinement,
   no weather in rain windows, bounded count, slow glow); none was weakened. The H4b label is stale but its
   check name is the expected-list key, so it stays.

#### 2026-12-06 (third entry), acceptance author: revisions on 488664f (rig cache key, W7d setup, presence floor, Long chant corner, suite cost)

No criterion changed and no bar was lowered. Two failures on 488664f were ruled on, the coordinator asked for a
presence floor and two more rulings. Each revision has its original failure and its reason.

1. `OracleControls.test_sway_control` (the only failure of the full suite on 488664f, so the nix build failed).
   Original failure, identical in every full run since the oracles were merged (and on the base source,
   64f1fa3, with the fb0c373 file): the compliant rig is rejected with "89 flakes, 88 with measurable sway; 52 %
   sway inside 0.25-1.6 Hz; median 0.26 Hz". Run alone, or with only its class, the same test passes (115 flakes,
   99 % inside, median 0.98 Hz; no sway: "only 10 % of 116 flakes move sideways"; no wind: 0 % below 0.3 Hz;
   3.5 Hz sway: 0 % inside). Ruled: oracle fault, mine, and not the estimator: the trimmed mean is not involved,
   and no implementation code runs in the rig. `SyntheticRig.key` was `('synthetic', id(self))` and the
   measurement cache (`_CACHE`) is keyed by it. Controls build a rig, measure it and drop it; CPython hands the
   freed address to a later rig, which then reads the dead rig's cached series and tracks (same season, hour and
   12 s). An instrumented full run printed exactly one reuse, at the sway control's compliant rig, and it then
   reported another control's 89 flakes. Whether an address is reused depends on what was allocated before, so
   the product tests that run first decide it: deterministic per tree, and wrong on both trees. It never passed in
   a full-file run; it passed in the class-only runs I made while writing it. Repair: the key is a serial number
   (`itertools.count`), never an address; `test_rig_cache_keys_are_never_reused` pins that; the sway control also
   asserts that the swayless rig is rejected as "sway not measurable". Both directions after the repair, in the
   full run: compliant accepted, no sway / no wind / 3.5 Hz sway rejected. Bars unchanged.
2. Probe `W7d` (frame clock at least 17 frames a second). Original failure on 488664f: 0.3 frames/s. Ruled:
   probe fault, as the implementer said. The probe set Moving picture off (`still`), under which
   `next_model.motion_allowed` is False (on main too), forced `layer.motion` on behind the controller's back,
   and then pumped the main loop, in which `o6_env.pump` refreshes the controller four times a second; each
   refresh calls `hours.update(..., motion=False)` and stops the clock. The same fault made the probe's
   screenshots show no weather at all (`env.shot` pumps first): the 488664f screenshot of Long chant with "almost
   no snow" was a picture of the weather switched off. Decisions:
   - Moving picture off does still the weather. That is main's behaviour (`motion_allowed`, unchanged by O20W),
     criterion 7 asks only that reduced motion stills it and nothing in O20W asks for snow over a picture the
     listener has stilled. New check `W7g` holds it (no motion, no frame clock under `still`).
   - Each room is entered with Moving picture on. New check `W0 <room>` requires that the window itself turned
     the weather on (motion allowed, snow, frame clock running), and the screenshot is taken then.
   - The oracles then run with Moving picture off as before (`LayerRig` draws the layer itself), so the
     measurements are the ones already validated and the room's video loop is not decoded during them.
   - `W7d` turns Moving picture on, waits a second, requires that the window has the weather running and counts
     frames over the elapsed time of a 3 s pump. Nothing is forced. The budget is unchanged: 17 frames a second.
     The room's video loop plays during it, as it does whenever a listener sees weather; the check reports the
     host's load average, because the probe runs at low CPU priority and a busy host slows it.
   Result of the corrected check on 488664f: it fails, and this time it is the implementation. 13.2 frames/s
   in the acceptance run (load average 8.8); 11.6-14.5 in fifteen more 3 s windows on Long chant and Northern
   quiet at load 3-7, at low and at normal priority. Same host, minutes apart, same rooms with their video loops
   playing: the base source (2.9.2's weather, 64f1fa3) keeps 18.6-20.9. With Moving picture off and motion forced
   (not a state a listener can reach) 488664f keeps 17.0-19.2, which is the implementer's "about 20 for the layer
   alone". So the loop is not what costs the clock; the new weather drawn over a playing loop is, on the probe
   host's software renderer. `W7c` (one frame built in 2.43 ms against 4.0) does not see it because it times
   building the nodes, not rendering them. `W7d` stays at 17 and stays failing until the window keeps its clock
   with the weather over a moving picture.
3. Presence floor (strengthening, asked for by the coordinator after the screenshot above). The criteria had only
   two floors: 0.05 % of the unmistakable sky covered per frame, and 100 flakes at once on Long chant by day, both
   counted at a difference of 8/255, which the eye does not see; the painted rooms and the night had none. New
   oracle `oracle_presence`, set from the criteria and my reference masks before measuring: a flake counts when it
   moves a channel by 24/255 or more (the second entry's line between a flake and a flicker); the median frame of
   12 over 45 s shows at least 60 of them (the old ceiling, which criterion 7 replaces because it was too little);
   and they reach at least 60 % of the cells (5 % of the width) that are at least half open air by my reference
   (60 % is the share of my unmistakable sky that the second entry lets a conservative release map keep).
   `test_7_the_weather_is_there_to_see_across_the_open_air` (compose; Long chant, Northern quiet, After hours;
   winter by day and at night) and probe `W1p <room> (winter, night|day)` on the window. Controls: 12 flakes, 150
   flakes at 14/255, 150 flakes in one quarter of the air and no flakes are rejected; 150 visible flakes accepted.
   Measured on 488664f, window (1200x800), winter night / day: Long chant median 144 / 185 visible flakes, 64 % /
   68 % of 22 cells; Northern quiet 200 / 243, 86 % / 88 % of 139 cells; After hours 284 / 304, 86 % of 162 cells.
   Compose at 958 px: Long chant 114 / 162, 88 % of 24 cells. So the snow is there on 488664f; it was the probe
   that hid it. Not settled here, for the coordinator: on Long chant the weather is held to the release's
   `sky.png` (criterion 6), which is 7.5 % of the painting, a band along the top. Snow in front of the distant
   plain would need a wider release map (O20K), and my reference would then be redrawn from the painting.
4. Long chant at the delivery resolution, without the implementer's `MIN_OPENING_RADII` rule (reproduced by
   setting it to 0): 93 px outside against 66 allowed in ten frames in winter (the review's 46 against 39 in six),
   all at x 0.004-0.044, y 0.023-0.026. The release's `sky.png` is open there down to y 0.0245 for x 0-0.049; my
   reference closed the whole top-left strip at y 0.012. Ruled: the painting shows storm cloud in that corner down
   to the far ridge, so the map is right and my drawing was short. `air` gains `rect(0, 0, 0.05, 0.026)`; the
   strip over the castle's spires (x 0.05-0.153) stays at y 0.012. With it: 0 px outside at 958 and 1915 px in all
   four seasons without the runtime rule. No O20K map fix is needed for this.
5. Suite cost: `test_listening_o20w_oracles.py` took about 300 s in every build. Slowest: tumbling 107 s, depth in
   the painted rooms 69 s, the sway control 27 s, depth on Long chant 26 s, pop-in 23 s; everything that does not
   track flakes is under 50 s together. Split, with nothing dropped or loosened:
   - `test_listening_o20w_oracles.py` stays automatic (26 tests, about 80 s on a loaded host): every criterion
     keeps a product test in the build. Criteria 1, 4, 6, 7, 8, rows and grid, gusts, density and presence are
     whole; of the tracking oracles it runs one series, Long chant in winter, for depth, the depth map, sway and
     pop-in.
   - `test_listening_o20w_tracking.py` is new and manual (`tests/suites-manual.txt`): depth and sway in the
     painted rooms, tumbling leaves and petals, pop-in in autumn and on After hours, and the controls of the three
     tracking oracles (`TrackingControls`, where `test_sway_control` now lives). It is part of O20W acceptance and
     runs when the weather or an oracle changes: `scripts/listening-dev.sh test test_listening_o20w_tracking.py`.
   - The window probe still runs depth, sway, rows and pop-in on all three rooms and tumbling in both seasons
     (`W2`, `W3a`-`W3d`, `W5a`), so the release's acceptance gate covers what left the build. What the build alone
     no longer catches: a depth, sway or pop-in regression only in a painted room, and tumbling.

#### 2026-12-08 (fourth entry), acceptance author: After hours' phantom post, Night drive, the roster, the sheet's labels

Judged on feat/o20w 2b32f26 (which has test/o20w 60a3d43). Two of these are my own errors; neither revision loosens a
bound to make the implementation pass (2b32f26 passed both originals).

1. After hours reference, the post at x 0.70-0.722. Original binding: `'solid'` held `rect(0.70, 0.60, 0.722, 0.74)`,
   and the two left rails ended at x 0.72. The painting has no post there: mean luminance in the rail gaps
   (y 0.61-0.635, 0.657-0.677, 0.70-0.735) is 71-136 across x 0.70-0.722, against 21-29 at the real posts, x 0.742
   and 0.778. I drew a fourth evenly spaced post that is not painted; the left rail's posts are at 0.184, 0.35 and
   0.516, then the corner post. Revised: the phantom post is removed (that strip is city between the rails, open
   air) and the two left rails are solid to x 0.74, where the painting carries them. The implementer had closed
   the strip in `src/weather/rooms.json` (the last After hours bar, x 0.711, width 0.023) to match my drawing; that
   bar should be removed. The oracles pass with or without it, so nothing here forces it.
2. Night drive. Original binding: `RAIN_ROOMS = ('room-midnight-library', 'room-night-drive')`, and
   `test_1_rain_windows_get_none` required no particle pixel there; the first entry's list says "rain windows
   (Midnight library, Night drive)". Wrong for Night drive: `visual_scenes` gives it a `glint` effect and the
   description "A quiet roadside stop after rain" (Midnight library has the `rain` effect), and the painting is an
   exterior with no rain falling, more than half of it dusk sky, hills and road. On main it had no weather only
   because it was in neither table. Criterion 1 puts weather where the painting shows open air; criterion 7's
   exemption is for a window that already shows rain; the escalation clause is for a room with no defensible open
   air, which this is not. The implementation followed my list (`rooms.json` says its "windows already show
   rain"), so the operator's sheet shows an open sky with nothing in it under a label that says snow. Revised:
   Night drive leaves `RAIN_ROOMS` and gets a reference (`air`, `solid`, `sky`) drawn from the painting under a 2 %
   grid: the roof's fascia and eave, the pillar and its base, the bins, the truck, the building, the benches and
   the wet ground are solid. New: `test_1_night_drive_weather_stays_in_its_open_air` (four seasons), Night drive in
   `test_7_the_weather_is_there_to_see_across_the_open_air`, probe `W1d` and `W1p night-drive` (night, day).
   The implementer's `test_listening_million.py` `test_no_weather_where_the_scene_already_shows_rain` lists Night
   drive beside Midnight library; it keeps Midnight library and drops Night drive.
   If the operator would rather keep Night drive bare, that is a product decision to record here, and these
   checks then move to `NO_WEATHER` with that reason.
3. The roster. Nothing checked that every room with open air shows its weather; three rooms were judged and
   the rest were not looked at. New `oracle_shows` and
   `test_1_every_room_shows_its_snow_in_open_sky_or_is_listed_without_weather`: each of the eight rooms and Long
   chant is either in `NO_WEATHER` with its reason (Midnight library: rain window; Velvet circuit: windowless) and
   draws nothing, or shows winter snow in its unmistakable sky by day and at night: visible pixels (24/255) cover
   at least 0.05 % of that sky per frame (the first entry's floor, at the visible difference) and at least five
   visible flakes have their centre in it in the median frame. Sky boxes added for Atomic lounge, Finnish
   discoveries and Wizard valley (no `air` drawing; their masks are still not judged). Controls: 150 visible
   flakes accepted; 150 at 7 % opacity and no flakes rejected.
4. The contact sheet's label named the season's weather even where the room drew none. It now says "none drawn in
   this room" when the frame equals the frame without weather.
5. The night columns and Long chant on the winter sheet, looked at for the coordinator: no revision. Measured on
   2b32f26 at 1200 px, winter, night / day, median over four frames: visible flakes After hours 290 / 304, Northern
   quiet 242 / 263, Atomic lounge 258 / 262, Finnish discoveries 203 / 230, Wizard valley 264 / 304, Long chant
   134 / 186; median peak difference 26-43 / 45-60 of 255; flake luminance over the plate under it +0.10 to +0.15
   / +0.16 to +0.21, the same ratio to the plate by day and at night (After hours 0.77 / 0.83, Northern quiet
   0.28 / 0.28). The night grade dims flakes and painting alike, which is criterion 4. The sheet's cells are
   560 px and its flakes 6-10 px in area: after the sheet's JPEG and a reduction to 35 %, the visible flakes left
   per cell are 20 / 81 (After hours), 36 / 105 (Northern quiet), 4 / 22 (Long chant); at 25 %, 3 / 22, 2 / 22,
   0 / 6. So the night looks empty at reduced size and is not at full size. Long chant is the faintest (night
   median peak 26, 23 at the sheet's width) and its snow is the band the release's `sky.png` allows, the top
   quarter of a 560 x 240 cell; the third entry's open point (a wider release map, O20K) stands.

On 2b32f26 with this entry: `test_listening_o20w_oracles.py` fails in three tests, all Night drive
(`test_1_night_drive_weather_stays_in_its_open_air`, 4 subtests; the roster, 2; `test_7_the_weather_is_there...`,
2: no particle pixel at all). Everything else passes, After hours with the redrawn reference and the other
six roster rooms by day and at night included.

#### 2026-12-11 (fifth entry), XMAS acceptance author: the three seasonal rooms

Source: the XMAS implementer's escalation E3 (`feat/xmas` `e2ca312`, the Christmas rooms; plan
`listening-room-christmas-rooms.md`, revision R4).

- Original failures: `test_1_every_room_shows_its_snow_in_open_sky_or_is_listed_without_weather` failed for
  `room-advent-window`, `room-jouluaatto` and `room-blue-hour-snow` at day and at night ("has no unmistakable sky
  drawn and is not in NO_WEATHER"): `SCENES` has three more rooms and `REFERENCE` had nothing for them.
  `test_8_the_contact_sheet_is_produced_for_every_room_season_and_hour` asserted `len(module.rooms()) == 9`.
- Reference masks added: `air`, `solid` and `sky` for the three rooms, drawn by hand from the committed paintings under
  a 1 % grid and colour profiles across the panes, independently of the implementer's `src/weather` masks and tuning.
  The two interiors' air is everything seen through the glass (the observer is indoors; the nearest flake falls just
  outside the pane, in front of whatever lies beyond), minus frames, mullions and everything inside the glass
  (candles and their flames, the candle arch, the sill things, cushions). Blue hour follows the outdoor rooms' rule:
  sky, ridge, the far village and church at the end of the lane (skyline, as After hours' city), the lane and the snow
  field; the near houses, spruces, fence, kick-sled and the two near lanterns are solid. The well-formedness check
  applies to them unchanged.
- Test 8 now expects the set of rooms to be every `room-*` in `SCENES` plus Long chant, and always to include the
  eight year-round painted rooms and Long chant: the seasonal rooms meet the same bar as the others, whatever the date.
- Not changed: every oracle, tolerance and number; the roster's bar (a room with open air shows its weather in its
  unmistakable sky, or is on `NO_WEATHER` with a reason). The three rooms are not on `NO_WEATHER`.

#### Superseded 2.9.0 million checks (revised, not deleted)

| Check | Status | Reason |
| --- | --- | --- |
| probe H4c "snow changes pixels only inside the painting's sky" | revised in place (same name) | The allowed area was the layer's own rectangles with a 1-2 px margin, so a rectangle over a tower passed. Now the hand-drawn After hours `air` mask plus the oracle tolerance. |
| probe H4b "at most 60 particles" | kept; its bound follows `room_hours.MAX_PARTICLES` | The ceiling is set by the frame-time budget (criterion 7); the old number lives in a constant, not in the check. |
| probe H4e "no snow in windows that already show rain" (reads `layer.seeds`, `layer.regions`) | kept while those attributes exist; replaced by `W7e` (pixels, Midnight library) | An implementation without regions or seeds needs the pixel form. The implementer may re-express the attribute check in the new API and keeps its intent. |
| `test_listening_million.py` `test_regions_come_from_the_paintings_own_skies`, `test_outdoor_sky_overrides_tuning_smoke` | superseded by `test_1_*` and `test_6_*` | They pin rectangle tables (`OUTDOOR`, tuning clouds). Per-room masks replace the tables. |
| `test_particles_never_leave_their_regions`, `test_the_window_draw_path_never_leaves_its_regions` | superseded by `test_1_*` and probe `W1*` | They test confinement to rectangles through the `regions=` argument and a clip recorder. They stay green while that API exists; when the implementer removes it they re-express the assertion (no changed pixel outside the allowed mask) in the new API rather than drop it. |
| `test_particle_counts_are_bounded_and_fireflies_glow_slowly` | kept | Its bound reads `MAX_PARTICLES`; the glow-rate check is unchanged. |

#### Notes

- The suite renders about 10 minutes of frames under load (a few minutes idle); the heavy cases share cached renders.
  If the operator wants it off the default run, list it in `tests/suites-manual.txt` with that reason.
- `compose` is the Pillow rendition of what the window draws; the probe applies the same oracles to the real layer,
  so a drift between the two shows as a probe failure.

## O20K: Long chant at the painting's resolution

1. worldwindow-kernel's `long-chant-ritual` scene gains a delivery output at the
   painting's native size (1915×821) or larger. It renders deterministically and passes
   the same gates as `review`.
2. A release record for that output carries the delivery master's SHA-256, and
   `listening-roomctl scene-import` verifies it. The release also carries the scene's
   `sky`, `envelope` and `depth` maps at native size, for O20W.
3. The bundled Long chant in listening-room is replaced by a delivery at least 1915 px
   wide: a visually lossless encode (state CRF/bitrate), a seamless loop, and a stated
   size bound. O13W's oracles and probe pass.
4. If the kernel's rules require the operator's review to promote a new output, the
   review package is prepared and the outcome stops there for the operator.

Ownership: the kernel change is in worldwindow-kernel, which is private (Claude workers
only). The import and bundle are in listening-room.
