# O14L: Living light

Proposed 2026-12-04 (coordinator). Every room's painting already names its light
sources: the scene tuning in `src/scene_tuning/*.json` marks `electrical`, `candle`,
`fire`, `glint` and `shimmer` zones for the motion engine. Today those lights flicker on
a fixed loop that knows nothing about the music. This outcome makes them listen: while
music plays and the room is on Now, its lamps, neon, candles and firelight swell with
the music's loudness and catch its onsets. A second part makes changing rooms continuous:
the scene dissolves into the next one and the music crosses over instead of cutting.

## Acceptance

### A. Lights that follow the music

1. **Level.** While music plays, the app reads the music player's momentary level at
   10 Hz or more, from the music player's existing mpv IPC socket (for example a labelled
   `ebur128`/`astats` audio filter read through `af-metadata`). No new listening socket,
   no network, no second decoder of the stream. Ambience, the presenter's speech and
   the sound bed do not drive the lights; only the music does.
2. **Response.** On Now, with music playing, the room's light zones brighten with the
   level and rise briefly on onsets. Pixels outside the light zones (with their feather)
   never change because of it. Louder passages give a brighter mean in the zones than
   quiet ones of the same track; with the music paused, stopped or silent the zones settle
   to the unmodulated scene within 1.5 s.
3. **Comfortable by construction.** The modulation never exceeds a bounded gain (a zone's
   mean luminance at most about 25 % over its rest), never produces more than 3 rises
   per second whatever the input (WCAG 2.3.1 general flash threshold), and has no
   step faster than a smooth attack (no single-frame jump). A synthetic worst case
   (full-scale clicks at 10–20 Hz) holds these bounds.
4. **Every room.** All built-in rooms with light zones in their tuning respond. A scene
   without tuning (an imported or bundled WorldWindow loop such as Long chant) gets light
   zones derived from its own still: its brightest compact regions, feathered, covering a
   bounded fraction of the frame (at most about 15 %), never the whole frame. A room
   with no usable zones simply does not modulate.
5. **Off is off.** Reduced motion, a new Preferences switch "Living light" in Scene and
   motion (default on), the room not being on Now, the window hidden or minimised, or no
   music: no sampling, no timers, no modulation, no wakeups. Turning the switch off takes
   effect immediately and restores the plain scene.
6. **Cheap.** With Living light active on Now, the GTK thread spends on average under
   3 ms per second on it, and the process tree's CPU rises by no more than 3 % of one
   core over the same scene with it off (measured on the probe host, label the numbers).
7. **Visible in inspect.** `listening-roomctl inspect` reports `living_light`: its state
   (`active`, `idle`, `off` with the reason: preference, reduced motion, no zones, no
   level), the sample rate it achieved and the zone count of the current room.

### B. Continuous room changes

8. **Scene dissolve.** On Now, changing from one room to another cross-dissolves the
   previous scene into the next over 0.6–1.5 s. No frame in between is black, blank or
   the bare window background. With reduced motion the change is immediate (no dissolve).
9. **Music crossover.** Entering another room while music plays fades the old music out
   and the new one in so that there is no silent gap longer than the new stream's own
   start-up, and never both at full level. If the new source fails, the old one is kept
   (the existing "previous state is kept" guarantee holds). The fade length matches the
   dissolve.

### C. Nothing else breaks

10. **Existing guarantees hold.** Scene loop shedding (2.7.0), clean Ctrl+C on Now
    (2.7.1), imported scenes (2.8.0), preview silence and inertness, the timer and the
    Mix all behave as before; the full suite and the existing acceptance probes give no
    new failures attributable to this outcome.
11. **Documented.** README (the tour and the preferences), CHANGELOG `[Unreleased]` and a
    short note in the visuals plan describe Living light, its switch and the dissolve.

## Ownership

- Acceptance author (independent): tests/test_listening_o14l_oracles.py,
  tests/probes/listening-o14l-acceptance.py and its expected checks. Owns adversarial
  scenarios (synthetic level feeds, worst-case flash input, pixel confinement) and
  records any criterion revision below; never weakens a criterion to pass.
- Implementer: everything under src/, nix/, README, CHANGELOG and implementation tests.
  Owns the design, decomposition and repair.
- Integration owner: the coordinator. Merges to main, runs the full suite, the
  acceptance probes and the nix build, and releases.

## Escalate when

- The level cannot be read from the existing music player without a new socket or a
  second decoder.
- A criterion conflicts with an existing guarantee (shedding, Ctrl+C, preview silence).
- The CPU or GTK-thread budget cannot be met on the probe host.

## Acceptance revisions

### 2026-12-04, acceptance author: no criterion changed; how the open measurements are read

No criterion is revised. Where the plan says "about" or leaves the measurement open, the oracles
(`tests/test_listening_o14l_oracles.py`, `tests/probes/listening-o14l-acceptance.py`) read it as follows,
so the implementer can see the bar before the first run:

- Light zones (2, 4): the tuning's `electrical`, `candle`, `fire`, `glint`, `shimmer` effects (polygon,
  or rect when there is none; a fire's `spill` polygons), mapped onto the on-screen scene by cover fit.
  "With their feather" allows 3 x the tuning feather x the painting's short side + 3 px around each.
- Level reads (1): IPC lines to the music player's socket naming metadata/lavfi/ebur128/astats/af, or
  mpv property events carrying lavfi values; 10 or more a second while active, none in any off state (5).
- Gain (3): a zone's mean luminance at most 28 % over its rest ("about 25 %" with 3 points tolerance).
  A rise is a climb of max(2 %, 3 x the scene's own flicker) with hysteresis; at most 3 in any second.
  "No single-frame jump": no rise may have 85 % or more of its height inside one capture interval.
- Settle (2): within 1.5 s back inside max(1 %, 3 x the scene's own flicker) of rest, on pause and when
  the track itself goes silent.
- Dissolve (8): from the first frame that leaves the old scene to the first that reaches the new one;
  every frame between must fit a blend of the two (a frame that is dark, uniform or fits no blend is
  "black, blank or the bare window background"). Immediate (reduced motion): no blended frame.
- Crossover (9): mpv's own `volume`/`mute`/`pause`/`idle-active` give each player's level; "full" is
  90 % of its level; a fade has two or more intermediate readings; "matches the dissolve" is within
  max(0.3 s, 30 %) of the measured dissolve, for both the fade-out and the fade-in.
- Cost (6): the GTK (main) thread's and the process tree's (app + music mpv) CPU, with Living light on
  minus off, alternating twice over 8 s windows on the probe host.
- Derived zones (4): the share of the frame that brightens consistently over three music/paused pairs,
  above twice the share that changes between paused windows alone (Long chant's own lightning).

Not exercised by the probe: "minimised" (Xvfb has no window manager; hidden is tested) and "no timers,
no wakeups" beyond what the IPC traffic and the pixels show. Observation for criterion 11: the visuals
plan's direction says "No spectrum analyzers, fake audio reactivity ... or flashing effects"; its note
on Living light should reconcile that sentence rather than sit beside it.

### 2026-12-05, acceptance author: L2c superseded by L2c-R1 (equal chrome state)

- Original check: `L2c pixels outside the light zones (with their feather) do not change with the music`,
  `oracles.confinement` over two on/off pairs of time-averaged frames (off1 20 s from 2.5 s after pause,
  on1 17 s from 1.5 s after play, off2 16 s from 4 s after pause, on2 8 s from 1.5 s after play).
- Original failure (f23a0e5 and the runs before it): moving-block share 0.125 to 0.29 against 0.01; every
  flagged block on Now's controls row (play/pause button, Mix chip, volume bar), none near a lamp.
- Evidence (verified by the author): each transport command changes Now's shown state and calls
  `kick_idle`, which sets the controls and header to opacity 1 for `IDLE_MS` = 4 s before `fade_out`
  sets 0 (no CSS transition). The on captures start 1.5 s after play, so 2.5 s of on1 and of on2 carry the
  controls; off2 starts after the 4 s settle capture, when they have gone; off1 carries them for its first
  1.5 s, with the other icon (play vs pause). The per-capture mean images of that run show the
  controls in off1/on1/on2 and not in off2. The controls' presence also raised off1's rest std on that
  row above 1.5, so those blocks were judged as "moving" scene. The difference measured the probe's own
  commands, not the music.
- New check: `L2c-R1 pixels outside the light zones (with their feather) do not change with the music
  (on and off compared with Now's controls and header hidden in both)`. Same captures, same oracle and
  limits; each mean image and the rest std (`motion`) are taken only over frames for which
  `controls.get_opacity() == 0 and header.get_opacity() == 0` held at that grab and the one before
  (one frame of slack for the redraw). Every capture must keep at least 20 such frames, or the check
  fails as not measured. No region is masked: the controls row is now compared like with like and, its
  rest std falling to the scene's, is held to the static 2-level limit instead of the moving 6-level one,
  so the measurement is stricter there. The oracle's leak-detection unit tests
  (`ConfinementOracle` in `tests/test_listening_o14l_oracles.py`) are unchanged, and a new control check,
  `L2c-R1 control: ...`, runs the same oracle on the same filtered frames with 3 levels added outside the
  zones to the on means and requires it to fail, so the revised measurement is shown to see a leak.
- First run on f23a0e5 + this revision: original L2c FAIL (moving share 0.1935, no static block flagged,
  worst static delta 0.35); L2c-R1 PASS. Frames kept (with controls hidden, of all): off1 1073/1165,
  on1 855/1008, off2 951/958, on2 325/469: the skipped spans (about 1.6, 2.6, 0.1 and 2.5 s) match the
  4 s idle fade after each command.
- Second run (with the control): original L2c FAIL (moving share 0.1974); L2c-R1 PASS with moving share 0.0,
  no static block flagged (worst consistent static delta 0.0); the control FAILS the oracle as required
  (check PASS). o14l: 43 passed, 1 failed (1 known: the original L2c).
- The original L2c still runs and is listed as a known failure (`!L2c [ORIGINAL, superseded by L2c-R1]`).

### 2026-12-05, acceptance author: revision at release (2.9.0)

- Original check: `Documentation.test_changelog_unreleased` (`tests/test_listening_o14l_oracles.py`) read only the
  `## [Unreleased]` section for "Living light" and "dissolv".
- Original failure: integrate/wow is released as 2.9.0; the release moves the entries to `## [2.9.0] - 2026-12-05`
  under an empty `[Unreleased]`, so the test failed ("CHANGELOG [Unreleased] describes Living light") on the
  release edit, not on the product.
- New check (as o13w's at 2.8.0 and o11ft/o11fo's at 2.7.1): one section, `[Unreleased]` or `[2.9.0]`, the release
  that shipped it, must carry both "Living light" and the dissolve; no other section counts (with the entry under a
  `[2.9.1]` heading instead the test fails). The required words are unchanged.
- Other readers checked with the release edit applied locally: the probes that read the CHANGELOG (o10c C6k, o11c
  X5, o11h C1, o11m N1, o11s H1) take everything above an older release (2.4.0 or 2.5.0) and are unaffected;
  o11ft N3 and o11fo C1 look for 2.7.1 entries; o13w's test looks for 2.8.0; million and o5 have no CHANGELOG check.

### 2026-12-11, XMAS acceptance author: the probe's premise covers the seasonal rooms

- Source: the XMAS implementer's escalation E4 (`feat/xmas` `e2ca312`; plan `listening-room-christmas-rooms.md`,
  revision R5).
- Original check: `Fixtures.test_premises` (`tests/test_listening_o14l_oracles.py`) asserted that the tuned rooms with
  light zones are exactly `after-hours`, `atomic-lounge`, `midnight-library`, `night-drive`, `northern-quiet`,
  `velvet-circuit` and `wizard-valley`.
- Original failure: the three Christmas rooms ship tuning with light zones, as XMAS criterion 17 requires, so the list
  had three more entries (`advent-window`, `blue-hour-snow`, `jouluaatto`).
- New check: the seven year-round rooms plus every recipe with a `season` in `room_catalogue.RECIPES`; a seasonal room
  without light zones fails it. Finnish discoveries is still the one tuned room without zones, Long chant still has no
  tuning. No bound or oracle changed. Note for the probe: `listening-o14l-acceptance.py` walks `tuned_rooms()`, so it
  now also visits the seasonal rooms; out of season they cannot be entered (XMAS D1), which the probe's June pin
  will show if it tries.

### 2026-12-11 (second entry), XMAS acceptance author: seasonal rooms in the window probe

- Source: the coordinator's escalation B2 for XMAS (`feat/xmas` `5f59144`).
- Original failure: `listening-o14l-acceptance.py`'s light child entered every tuned room from `tuned_rooms()` on the
  probe's June pin; Advent window refuses entry out of season (XMAS decision D1), the child raised `SessionError` and
  seven `Z` checks went missing.
- Revision: the light child's criterion 4 loop now leaves out the seasonal rooms (recipes with a `season`); the
  year-round rooms, their order and their checks are unchanged. A third child, `season`, runs with
  `LISTENING_HOURS_AT=2026-12-20T13:00:00+02:00 Europe/Helsinki` (every Christmas room offered, daylight) and applies
  the same check and bar to each seasonal room (`Z advent-window`, `Z jouluaatto`, `Z blue-hour-snow`), after its
  premise `S0` (every seasonal room is offered at the pin). New expected checks: `S0`, the three `Z`, `C season`.
- The `season` child turns Follow the hour off before it enters the rooms. With it on, December snow kept the window's
  main loop busy under Xvfb (the 4dbd57f effect) and crossed the outdoor zones: in a control run on 2026-12-11 the
  year-round Atomic lounge and Night drive failed the same `Z` check in that child (`no level`, negative rise); with
  it off they passed. That matches the light child's June midday (a day grade, no weather). The `Z` detail now also
  names inspect's reason.
