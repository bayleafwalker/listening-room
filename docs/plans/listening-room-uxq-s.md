# UXQ-S: the room's state is told honestly

Proposed 2026-12-10 (acceptance author). Source: the exploratory test of 2026-12-10 against main `f57355c`
(release 2.14.0), findings UXQ-01, UXQ-02, UXQ-03, UXQ-05, UXQ-06, UXQ-09 and LC-3. The findings, their logs and
screenshots are the artifact set `/projects/dev/_artifacts/listening-room/exploratory-2026-12-10/` (`findings.md`,
`logs/`, `shots/`); the reproduction probes are `tests/probes/uxq/` on branch `explore/uxq` (16f2c94). Each finding
reproduced twice there. The sibling outcome UXQ-L (links and Listen) has its own plan.

## The outcome

Whatever the room is doing, the window in front of the listener says so, and what it offers works:

- a start that is still connecting stays visible and reachable after the listener goes back to Rooms, and its failure
  is told where the listener is;
- a timer never ends silently, and never leaves the music at a faded level;
- a failed ambience is named, and Try again retries it;
- a control that cannot work says so before it is pressed;
- a badge says "Playing" only for a room that plays;
- the mini player on its own tells that the room service is dead.

## Decisions: where a finding offers alternatives

1. **UXQ-01, a pending start on Rooms.** Rooms must show it and give one way on: a control for it on Rooms (open or
   cancel), or the same card again, or Ctrl+3 leading back to the start. Any one passes. Nothing at all fails.
2. **UXQ-02, a wind-down interrupted by Pause or Break.** Either the wind-down continues (still shown, and it stops
   the music at its end), or it is cancelled visibly (a message says so) and the music level is back where it was.
   Both pass. The timer vanishing without a word fails; the level left faded fails, with or without a message.
3. **UXQ-05, timers that exclude each other.** Either both orders keep the same timers, or a timer that has to end
   is said to end. The implementer chooses which timers can run together; the order must not decide it.
4. **UXQ-06, Presenter controls without a saved station.** Disabled (or absent) with the reason shown in the Mix, or
   made to work. An enabled control that answers "Choose a saved station first" fails.
5. **UXQ-09, the badge of a room that is not playing.** The wording is the implementer's ("Paused", "Here", ...). It
   must not be "Playing", and the card must still be marked as the listener's room.
6. **LC-3, a dead service with only the mini player.** The news may be in the mini player or in any window the
   implementation makes visible (bringing the main window back passes). A toast on a hidden window does not count.

## Acceptance

Each criterion is a result the listener can see or hear, reached through the window, the session's commands and the
fixture's fake players. "Says" means text in a visible window: a toast or standing text.

### A slow start the listener walked away from (UXQ-01)

1. While a room is still connecting and the listener has gone back to Rooms (Back or Esc), Rooms shows within 2 s
   that a start is in progress.
2. From Rooms the pending start can be reached again or cancelled: by a control Rooms shows for it, by choosing the
   same card, or by Ctrl+3.
3. Ctrl+3 during a pending start shows the start or says it is still connecting. It never says "You are not in a
   room yet".
4. Choosing another room meanwhile either takes effect or is answered with a message that names only controls
   present on that page (today's answer says "press Back" on a page with no Back).
5. When the start fails while the listener is elsewhere, the failure is reported where the listener is within 3 s.
6. Rooms does not badge a room "Playing" when its music failed to start. (Also UXQ-09.)

### Timers (UXQ-02, UXQ-05)

7. After Pause then Play half-way through a wind-down, the listener knows where the timer stands: it is still shown
   running, or a message said it was cancelled.
8. After Pause then Play half-way through a wind-down, the level is honest: the wind-down goes on and stops the
   music at its end, or the music level is back at the level it had before the wind-down (50 in the fixture).
9. The same holds after Break 10 min followed by Timer > Cancel (window), and after Break followed by Play (session).
10. Dim the scene then Wind down leaves the same timers running as Wind down then Dim the scene.
11. A timer that ends because another starts is said to end. This covers a dim ended by a wind-down and any timer
    ended by Break: the timers are still listed, or a message says they were cancelled.

### Mix (UXQ-03, UXQ-06)

12. When an ambience choice fails to start, the Mix's Ambience row names what failed (the room score) and that it
    couldn't start. It does not read "None".
13. Once the cause is gone, Try again starts the choice that failed: the session plays it and the Mix shows it.
14. While the cause remains, Try again leaves the failure told (or is refused with a reason); the Mix does not fall
    back to "No ambience".
17. In a built-in room and on a radio tuned from Listen, no enabled Presenter control answers "Choose a saved
    station first"; where the controls cannot work, the Mix says before any press that the presenter needs a saved
    station. On a saved station the controls keep working.

### Rooms badge (UXQ-09)

15. A paused room's card does not say "Playing".
16. A paused room's card is still marked as the listener's room, and says "Playing" again once it plays.

### The mini player on its own (LC-3)

18. With the main window closed and only the mini player open, a dead room service is told in a visible window
    within 12 s.
19. A mini-player control used while the service is dead is disabled, or its failure is told in a visible window.
20. 15 s later the mini player still does not look live (the news stands, or its play control is disabled); once
    the service answers again the news clears within 25 s.

## Where each criterion is checked

| Criterion | Finding | Probe check (`tests/probes/listening-uxq-s-acceptance.py`) | Unit oracle (`tests/test_listening_uxq_s_oracles.py`) |
|---|---|---|---|
| 1 | UXQ-01 | 01a | — |
| 2 | UXQ-01 | 01b | — |
| 3 | UXQ-01 | 01c | — |
| 4 | UXQ-01 | 01e | — |
| 5 | UXQ-01 | 01d | — |
| 6 | UXQ-01, UXQ-09 | 09b | — |
| 7 | UXQ-02 | 02a | — |
| 8 | UXQ-02 | 02b | `WindDownAndPause.test_pause_then_play_half_way` |
| 9 | UXQ-02 | 02c | `WindDownAndPause.test_break_then_play_half_way` |
| 10 | UXQ-05 | 05a | `TimerOrder.test_the_same_timers_run_whichever_was_chosen_first` |
| 11 | UXQ-05 | 05b, 05c | — |
| 12 | UXQ-03 | 03a | — |
| 13 | UXQ-03 | 03b | `AmbienceRetry.test_retry_starts_the_choice_that_failed_once_the_cause_is_gone` |
| 14 | UXQ-03 | 03c | `AmbienceRetry.test_retry_that_fails_again_keeps_the_failure` |
| 15 | UXQ-09 | 09a | — |
| 16 | UXQ-09 | 09c, 09d (guards: they pass on main) | — |
| 17 | UXQ-06 | 06a, 06b, 06c; P15 guards the saved station | — |
| 18 | LC-3 | LC3a | — |
| 19 | LC-3 | LC3b | — |
| 20 | LC-3 | LC3c, LC3d | — |

The probe's `P..` checks are its premises (the fixture is in the state the check assumes) and its `C ...` checks say
a scenario ran without crashing; both pass on any build. The unit suite's class `Oracle` is the same for the session.
The probe's docstring says how the surface is read; no page object, widget attribute or handler is named.

Run: `scripts/listening-dev.sh test test_listening_uxq_s_oracles` and
`scripts/listening-dev.sh acceptance OUTDIR uxq-s` (about six minutes; `expected/uxq-s.checks` is the target list).

Author-set limits: a state shows within 2 s of its cause; a failed start is reported within 3 s; a dead service is
told within 12 s (the main window's banner takes about 3 s today) and still 15 s after; the news clears within 25 s
of the service's return; "back at 50" is 50 ± 1 on the Mix's Music level slider and in the session's own figure. The
wind-down used is 24 s in the probe and 6 s in the unit suite, sent with the command the window's "Wind down 30 min"
sends.

## Ownership

- The acceptance author owns this plan's criteria, `tests/test_listening_uxq_s_oracles.py`,
  `tests/probes/listening-uxq-s-acceptance.py`, `tests/probes/uxq_s_session_server.py`,
  `tests/probes/expected/uxq-s.checks` and the `uxq-s` manifest line. The implementer does not edit them; a check
  believed wrong is escalated with evidence, and any change is recorded under Acceptance revisions.
- The implementer owns the design: where the pending start shows on Rooms, which timers coexist, the wording.

## Escalate when

- a criterion cannot be met without changing what a session command means for other clients (MPRIS, MCP, the CLI);
- "the wind-down continues through Pause" and "is cancelled with the level restored" both turn out wrong for a case
  not listed here (for example a wind-down interrupted by leaving the room);
- a check reads the surface in a way a sound implementation cannot satisfy.

## Not encoded, and known gaps

- **Esc** (UXQ-01): the probe presses the header's "Back to rooms". The finding reports the same result for Esc; real
  key events are not sent by any probe of this repository.
- **The hero's "In the room"** after a failed start (UXQ-01): not judged. The session does hold the room; whether
  the hero should say so is left to the implementer. The card's badge is judged (criterion 6).
- **Real audio**: "the music never stops" and "the level stays at 25" are the fake player's state and the Mix's
  slider, not sound.
- **A real `listening-session.service`** (LC-3): the probe kills a stand-in process that runs the real socket server
  over the fake players. systemd restarts are not exercised.
- **Criterion 11 at the session**: how the listener is told is the window's business, so only the probe judges it.
- **Break then Cancel at the session** (criterion 9): Timer > Cancel is composed by the window; the unit oracle uses
  Break then Play.
- UXQ-04, UXQ-07, UXQ-08 and UXQ-10 are not part of this outcome.

## Results before implementation

Against main `f57355c` (this branch is main plus the acceptance files):

- Unit suite: 9 tests, 4 pass (class `Oracle`), 5 fail by assertion, 0 errors.
- Probe: 56 checks, 33 pass (18 premises, 13 scenario-ran checks, guards 09c and 09d), 23 fail as defects; no
  scenario crashed. The verdict against `expected/uxq-s.checks` is FAIL, as it must be before the fix.

## Acceptance revisions

None yet. A revision is recorded here with its date, the evidence that prompted it, the original check and the
source it was derived from. Criteria are strengthened, never weakened to pass.
