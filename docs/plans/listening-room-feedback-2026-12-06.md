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
