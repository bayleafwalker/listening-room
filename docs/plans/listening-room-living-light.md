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

(none yet)
