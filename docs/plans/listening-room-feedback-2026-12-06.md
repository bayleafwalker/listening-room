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
