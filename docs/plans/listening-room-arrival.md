# O16R: Arrival and ritual

Proposed 2026-12-06 (coordinator). Ideas 4 and 5 of `listening-room-million.md`, built on 2.9.0's "rooms keep
the hour" and the per-room scores. Three small ceremonies around a listening session, none of which needs the
network or a voice actor. The first launch greets a new listener with a **doorway**: a room chosen for the
hour and season, entered with one action, skippable, never shown again unless asked. Entering a room rings a
soft synthesised **arrival chime**, and when the sleep timer ends a **closing bell** rings out and fades for a
long time; both are generated on this computer like the scores. The **presenter**'s scripts know the hour and
the season, so a late-night link does not talk about the afternoon.

## Acceptance

### A. The doorway

1. **First run proposes.** On the first launch of a state that has never been launched or used (no
   doorway record, no saved session or last room), the window shows the doorway within 3 s of appearing and
   before any room is entered: the proposed room's name, a line in plain words that names the hour or the
   season, one button whose label begins "Enter" and one whose label is "Skip" or "Not now". No room is
   entered and no music starts until the listener acts.
2. **Chosen for the hour and the season.** The proposal is a built-in (or installed) room, the same for the
   same hour and season, and its phase and season are those `room_hours` reports for the same moment (the
   southern hemisphere swaps the seasons). Across the hours of a day the proposals are not all one room (at
   least 3 distinct rooms over 24 hours on a fixed date, at least 4 over the grid of 24 hours and four
   seasons). With no usable time zone the clock decides (as `room_hours` does) and the proposal is still a
   valid room with a plain-words reason.
3. **One action enters.** Pressing the Enter button enters the proposed room exactly as Rooms'
   "Enter room" does: Now shows that room and its music starts. No other action is needed.
4. **Skippable.** Skip (the button, or Escape) closes the doorway, enters nothing, starts no music, and leaves
   the window on the page it would have shown without a doorway.
5. **Never on later launches.** After the doorway was shown (entered, skipped, or the window closed with
   it open) a later launch with the same state does not show it, and a state that was already in use before
   this version (a saved session or last room, no doorway record) never shows it at all.
6. **On demand.** A control labelled "Find me a room", reachable from Rooms, opens the doorway at any time
   with a proposal for the current hour; using it leaves the once-only record as it was.

### B. Chimes

7. **Arrival chime.** Entering a room (from Rooms, the doorway or `listening-roomctl enter`) with chimes
   on and sound available rings one arrival chime, 0.8 to 6 s long, after the room's music crossover
   has finished (see 12), at most 4 s after it (at most 1 s after entering when no music was playing). Entering
   the room already on Now rings nothing. Browsing and previewing a room in Rooms rings nothing.
8. **Closing bell.** When the sleep timer (wind-down) runs to its end, one closing bell rings, 8 to 40 s long,
   its last 4 s a monotonic fade to below -60 dBFS, starting no earlier than 2 s before and no later than 3 s
   after the music reaches silence. A timer the listener cancels, or a manual Stop, rings no bell.
9. **Loudness bounded.** Relative to a room score's about -23 dBFS (RMS), every chime and bell has a sample peak
   at or below -6 dBFS and a loudest 400 ms RMS between -40 and -20 dBFS (never more than 3 dB above a score's
   average level, never inaudible), no DC offset (mean under 0.005), a start that rises from silence and an end
   that has faded to silence (no click at either edge).
10. **Local and deterministic.** `listening-roomctl chime arrival|closing [--room ID] --out FILE.wav` writes the
    chime the application plays (integer PCM WAV) in under 5 s, with no network and no position, and the same
    request writes identical samples.
11. **Levels, mute, switch.** A chime is never louder than the room volume allows (its level at most the room
    volume's fraction) and is silent, without a delayed ring after unmuting, when the room volume is 0 or the
    music layer is muted. Preferences has a switch "Arrival chimes" (default on); off rings neither chime nor
    bell, takes effect at once and survives a restart. No chime in a preview (the existing preview silence).
12. **No clash.** An arrival chime never sounds while two music players are audible (the room-change
    dissolve's crossover), nor over the closing bell. If the sleep timer ends during a room change, the bell still
    follows 8's timing from the end of the crossover (or, when the room change cancels the timer as it did before
    this outcome, no bell rings and none rings later); at most one bell per timer and never a bell and an arrival
    chime together. With reduced motion (no dissolve) the chime still rings.

### C. Presenter scripts know the hour

13. **Hour and season in the request.** The request the presenter sends to its language endpoint for a
    segment carries the current phase of the day in words (night, dawn, morning, day or afternoon, evening,
    dusk or golden hour, as `room_hours` reports it for that moment) and the season in words (the southern hemisphere
    swapped), and nothing else new: no coordinates. With no usable time zone the clock-derived phase is
    carried. It changes with the hour and the season. The captured metadata the request already carried is
    still carried; with no captured metadata no request is sent (the hour alone never starts one).
14. **Failure stays music-only.** With the presenter's endpoint down or refusing, the segment is a quiet drop
    ("language unavailable") within the call's timeout plus 1 s, with no exception and no effect on playback;
    hour context that cannot be worked out (no time zone, unreadable zone data) never blocks or fails a segment.

### D. Visible, documented, nothing else breaks

15. **Inspect.** `listening-roomctl inspect` reports `arrival`: `doorway` (`state` one of `pending`, `shown`,
    `entered`, `dismissed`; `proposal` with `room`, `phase`, `season` and `reason`) and `chimes` (`enabled`,
    and `log`, a list of `{kind, room, outcome, reason, level, started, duration}` where `kind` is `arrival`
    or `closing`, `outcome` is `played` or `skipped`, `level` is the effective level 0 to 1 it was started at, and
    `started` is epoch seconds). Every `played` entry starts exactly one player process and every `skipped` one
    starts none.
16. **Existing guarantees hold.** The presenter's budget, repeat window and music-only fallback; the preview's
    silence; the timer; scene dissolve and music crossover (2.9.0); the full suite and the existing acceptance
    probes give no new failures attributable to this outcome.
17. **Documented.** README (the tour and the preferences), CHANGELOG `[Unreleased]` and a note in the
    programme plan's P1 describe the doorway, the chimes, the switch and the hour-aware presenter.

## Ownership

- Acceptance author (independent): tests/test_listening_o16r_oracles.py, tests/probes/listening-o16r-acceptance.py
  and its expected checks (tests/probes/expected/o16r.checks, the manifest line). Owns the adversarial scenarios
  (no usable time zone, southern hemisphere, a timer ending during a room change, a muted master, the presenter's
  endpoint down, a second launch after the doorway was dismissed, an upgrade from existing state, chime loudness)
  and records any criterion revision below; never weakens a criterion to pass.
- Implementer: everything under src/, nix/, README, CHANGELOG and implementation tests. Owns the design,
  decomposition and repair, including how the proposal is chosen and what the chimes sound like.
- Integration owner: the coordinator. Merges to main, runs the full suite, the acceptance probes and the nix
  build, and releases.

## Surfaces the oracles read

Where behaviour has to be observed from outside, the plan names the surface (as O14L named `living_light`); the
implementer is free to build whatever lies behind it:
`listening-roomctl inspect` (`arrival`, criterion 15); `listening-roomctl chime` (10); buttons labelled "Enter ..."
and "Skip" or "Not now" on the doorway, "Find me a room" in Rooms, a switch "Arrival chimes" in Preferences; the
presenter's existing connection settings (`presenter_llm`, `presenter_voice`) and `Presenter.prepare`.

## Escalate when

- A criterion conflicts with an existing guarantee (preview silence, the timer, the crossover, the presenter's
  "only captured metadata" rule).
- A chime cannot be generated locally within 5 s on the dev host, or cannot be kept within the loudness bounds
  while staying audible.
- The first-run state cannot be told from an upgrade without asking the listener.
- A named surface cannot be provided (say what could replace it).
- The doorway would show in every existing probe's fresh window. The implementer keeps those probes passing
  (for example by letting the shared fixture `tests/probes/o6_env.py` start from a launched state) and gives this
  outcome's probe a way to start from a state that has never launched; record the choice below as a revision.

## Acceptance revisions

### 2026-12-06, acceptance author: no criterion changed; how the open measurements are read

No criterion is revised. Where the plan says "about" or leaves a measurement open, the oracles
(`tests/test_listening_o16r_oracles.py`, `tests/probes/listening-o16r-acceptance.py`) read it as follows:

- Loudness (9): the peak over all samples; "loudest 400 ms RMS" is the maximum of 400 ms windows (hop 100 ms) of the
  channels' mean power. -20 dBFS is 3 dB above a room score's -23 dBFS average; -40 dBFS is the audibility floor. A start
  "rises from silence" when the first millisecond is at most a quarter of the peak; an end "has faded" when the last
  20 ms are at most 0.002. The bell's "steady fade" allows 0.5 dB of rise from one second to the next over its last 4 s,
  and its fade from the loudest window to 30 dB below takes at least 4 s.
- Timing (7, 8, 12): "the crossover" is the span during which two or more music players are audible (above 5 % of full) at
  once, ended when the count next drops below two; no overlap (a cut, or no music) means no crossover. "The music reaches
  silence" is the first reading with no player audible after the wind-down began. A reading holds until the next one.
- "Sound available" and "muted" (11): the room volume (0-100) at 0, or the music layer muted. The probe drives the room
  volume (the session's `room_volume`); a chime's `level` is the effective level 0 to 1 it was started at.
- A room change that cancels a running wind-down (12): read from inspect's `timers` after the change; if `wind_down` is
  gone, no bell may ring then or later; if it survived, the bell follows the crossover.
- Process cross-check (15): a played entry must have exactly one new non-music player process (the probe's fake
  systemd-run log, units not named `listening-hub-radio*`) within 1.5 s of its `started`; a skipped one none.
- Hour words in the presenter request (13): per phase, any of night; dawn, sunrise, first light; morning, golden;
  day, afternoon, midday, noon; evening, golden, sunset; dusk, twilight, evening (the lists are in the oracle module). A night
  request must not say afternoon, midday or noon and a day request must not say night; the other three seasons' names
  must not appear. "No coordinates": no `lat`/`lon` text in the request.
- Checks that hold trivially while nothing rings or nothing is shown (a skipped log, no doorway) count only once the
  feature has been seen (a chime played in the run, inspect reporting the doorway), so they fail on a build without it.

Not exercised by the probe: Escape on the doorway (Xvfb has no window manager; the Skip button is tested), a real sound
card (the players run with `--ao=null`), a window closed while the doorway is open, "no network" for the chime beyond the
netguard that covers the oracle suite's child processes.

### 2026-12-06, implementer proposal, for the acceptance author's check: the shared fixture starts launched

No criterion changed. The doorway shows in every fresh window, so `tests/probes/o6_env.py` (the one fixture change made,
as the plan's escalation section allows) now writes the doorway record `state/listening-hub/arrival.json` as
`{"doorway": "dismissed"}` before the controller starts, so every existing probe starts from an already-launched state.
`Env.never_launched` selects the other start: `LISTENING_PROBE_LAUNCHED=0`, or by default a probe script whose file name
contains `o16r` (so `listening-o16r-acceptance.py` starts never-launched without a change to it); `LISTENING_PROBE_LAUNCHED=1`
forces launched. Where the application keeps the state the probe carries between children: the doorway record and the
"Arrival chimes" switch live in `$XDG_STATE_HOME/listening-hub/arrival.json` (inside the state folder the probe saves), not in
the controller's session file.

### 2026-12-06 (later), acceptance author: probe fixes after the first implementation run, and the fixture decision

No criterion changed.

- B7b (original): `since` was taken before `rig.enter_ui`, which pumps about 2.5 s before pressing Enter, and the chime was
  required within 1 s of it (criterion 7, no music playing). Cause: the reference time was the start of the probe's own
  navigation, not the entering. Fix: the reference is the moment the application asks the session to `enter` (the probe wraps
  `service.execute` for that call); the 1 s bound is unchanged.
- A3 (original): the probe's check name had drifted from expected/o16r.checks and no longer required the music. Fix: one
  name, "... Now shows it and its music is playing", requiring Now, an `enter` command, the proposed room and the music layer
  playing (criterion 3 unchanged).
- C checks (original): names carried the child's index and exit code ("C again-6 ... (exit 0)"), so the same check could be
  listed under another name after any exit status. Fix: stable names without index or exit code ("C the again dismissed child
  ran its checks and exited without crashing"; the exit code moves to the detail), all seven listed in o16r.checks.
- Fixture (`tests/probes/o6_env.py`, implementer): accepted. Writing the doorway record as dismissed before the controller
  starts is the escalation section's allowed route; never-launched is chosen by `LISTENING_PROBE_LAUNCHED=0` or a probe file
  name containing `o16r` (every o16r child re-executes this file, so it applies). Residual coupling noted: the record's file name
  and shape are the implementer's, so the probe's `upgrade` and state-carrying children rely only on the state folder, not on it.

### 2026-12-06 (release), acceptance author: the changelog check accepts the release that shipped it

- Original check: `Documentation.test_changelog` (`tests/test_listening_o16r_oracles.py`) read only `## [Unreleased]` for the
  doorway, the closing bell and the presenter.
- Original failure: the 2.11.0 release build (2026-12-06). The release moves the entries under `## [2.11.0] - 2026-12-06` and
  leaves `[Unreleased]` empty, so the test failed on the release edit, not on the product.
- New check (as O14L's and O16A's): one section counts, `[Unreleased]` or the first release after 2.10.0 (the heading directly
  above `[2.10.0]`); it must carry all three words as before. No other section counts. No other O16R test reads the CHANGELOG
  by section.
