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

## Acceptance revisions

(none yet)
