# Listening Room: the programme to the long-term goal

Approved by the operator on 2026-12-06 as the full programme ("approved for full
program … aim to complete full backlog"). The coordinator is the integration owner.

## Goal

A calm, offline-first listening space that keeps the hour, the season and your
devices. Every room has its own generated picture, light and sound. New rooms arrive
as WorldWindow releases, not hand work. A programme follows the listener from the
desktop to the phone and the car, and agents can drive it over MCP with explicit
grants.

Done when:
- every "million" idea that needs no hardware, network partnership or new renderer
  (ideas 1–6 of `listening-room-million.md`) has shipped;
- WorldWindow scene releases import into rooms without hand edits (one beyond
  long-chant-ritual proves it);
- the programme phases P2–P4 of `listening-room-programme.md` have shipped, with the
  device checks of P3 recorded by the operator;
- the workstation runs the released version.

## Pixel scenes across time

The [scene architecture and delivery plan](listening-room-scene-time.md)
covers the optional world format, desktop playback and authoring research.
LR-T01 through LR-T03 give Talvisatama and Kipinäkoski two histories each.
LR-T04 adds visual history editing and pixel inspection. LR-T07
[records and replays corrections](../runbooks/pixel-reviews.md) and
[compares three workflows](../../experiments/lr_t07/README.md) on three
new paintings. The [authoring workflow](../runbooks/scene-authoring.md)
now shares a compiler, iterative judge and project archive between the
editor and CLI. It includes a local model adapter, batch processing and a
portable visual proof. Human correction time and end-to-end costs remain unmeasured.
The [LR-T08 critic trial](../../experiments/lr_t08/README.md) trains a
local scorer and compares four approaches on 60 decisions. The scorer
remains experimental pending independent timed authoring. [Registered variants](../runbooks/registered-artwork.md)
and [shared visual histories](../runbooks/scene-room.md) are opt-in. Track the dependencies in
[Vuoro](https://github.com/bayleafwalker/vuoro/issues/406). Existing
WorldWindow import and programme outcomes keep their own acceptance checks.

## Outcomes

Each outcome has its own plan (acceptance, ownership, escalation) written by an
independent acceptance author before implementation, as O13W and O14L did. Model
tiers follow agentops routing: fast-build / standard-build / hard-build.

| Id | Outcome | Source | Tier | Depends on | State |
|----|---------|--------|------|------------|-------|
| O15D | Programme doc reflects what shipped (P1 in 2.7.0) | programme | direct | – | wave 1 |
| O16A | Accessibility: scene descriptions as accessible labels, presenter captions, high-contrast check | million #6 | fast-build | – | wave 1 |
| O16R | Arrival and ritual: a first-run doorway that picks a room for the hour and season, an arrival chime, a closing bell on the sleep timer, presenter scripts that know the hour | million #4, #5 | fast-build | – | wave 1 |
| O16S | Spatial soundscapes: procedural bed events placed in stereo (Haas/ITD), slow orbits, a Headphones toggle | million #3 | standard-build | – | wave 1 |
| O17K | WorldWindow kernel storm rework (EC-A) to its frozen criteria, ending in a review package; the operator rejected the integrated storm on 2026-11-24 and the rework stalled after 2026-11-25 | worldwindow-kernel | hard-build (Claude only: private repo) | – | wave 1 |
| O17W | A storm room from the `wizard-valley-storm` WorldWindow release | O13W path | fast-build | O17K, then the operator's review and promotion | held |
| O18M | MCP on the LAN: service beside the library on appservice, per-client tokens, read/compose/perform/configure grants, the desktop session's outbound connection | P4 (first half) | hard-build | – | wave 1 (plan) |
| O18S | Station streams: headless station on appservice, full and music-only variants, authenticated LAN/WireGuard listeners, "Continue on phone" | P2 | hard-build | O18M's service skeleton | wave 2 |
| O19H | Play history marks (chosen / station / someone else), inspectable and correctable preferences | P4 (last bullet) | standard-build | O18M | wave 2 |
| O19C | Car and phones: Android/Android Auto and Jolla playback of the P2 stream, offline pre-rendered programme download | P3 | standard-build | O18S | wave 3 (device checks by the operator) |
| O19O | Public MCP route for claude.ai and ChatGPT: kotona.app name via cloudflared, OAuth 2.1 (Authentik first) | P4 (second half) | hard-build | O18M | wave 3 (protected appservice change: the operator confirms the exposure before it is applied) |
| O20V | Video plays in the main window, with a Pop out toggle (operator feedback 2026-12-06) | `listening-room-feedback-2026-12-06.md` | hard-build | – | wave 1b |
| O20W | Weather in situ: masks, depth, wind, local light (operator feedback) | same | hard-build | O20K's maps for Long chant | wave 1b |
| O20K | Long chant at the painting's resolution, with maps in the release (operator feedback) | same | standard-build (kernel: Claude only) | – | wave 1b |

## Wave 4: the room as the home (UX review 2026-12-11)

Source: `_artifacts/listening-room/ux-review-2026-12-11/review.md` §5-6. Continued by the
operator on 2026-12-15 ("Continue with full roadmap"). Decisions D1-D6 are taken as the
review recommends, because they follow from the operator's direction (holistic ambiance;
the phone is always allowed or explained; cross-device, cross-purpose, shared). Coordinator
decision, 2026-12-15:

- D1: public radio goes to the phone as its own public URL now (b). Decision 4 is amended
  to (c), relaying public radio to the owner's own authenticated devices, when O-ROOM-PHONE starts.
- D2: a handoff to a personal device is a move (b). "Also keep playing here" is in Play on.
  Home speakers and screens are always added, never moved.
- D3: KDE Connect sends the link to the paired phone, with QR as the fallback (b), plus a web player page.
  There is no native app until O-SHARED proves a need for one.
- D4: the vocabulary and IA change lands in one go (O-AMB with O-CALM). The acceptance author
  updates the existing oracles.
- D5: the service on appservice hosts shared and travelling rooms; the desktop hosts desk-only rooms (b).
- D6: guests get, by default, volume on their nearby speaker, Next, More/Less and suggesting music.
  The host keeps the room, timer, Leave and scene, and can widen guest rights per room.

| Id | Outcome | Source | Depends on | State |
|----|---------|--------|------------|-------|
| AMB | The room is the home, and the mechanics are demoted (O-AMB + O-CALM, D4) | review §5.4-5 | – | wave 4a |
| PH | Phone pairing in the app, and the phone opens a page (O-PH0 + PHC-2, the rest of O-PC) | review §5.1, §5.3; PHC-2 | – | wave 4a |
| HYG | Pre-existing failures: o20w W7e-g, o11s C10, the embedded-video flake, STS minor 4, XMAS criterion 37 | gates of 2.16.0 | – | wave 4a |
| PUR | Purposes configure the room (O-PURPOSE) | review §5.6 | AMB | wave 4b |
| A11Y | Keyboard and narrow width (O-A11Y) | review §5.7 | AMB | wave 4b |
| ON | Bring your own music, with About's version (O-ON + UXQ-P) | review §5.11, UXQ | AMB | wave 4b |
| RPH | The whole room on the phone (O-ROOM-PHONE, D1(c), D5) | review §5.8 | PH | wave 4c |
| SCR | Other screens and speakers (O-SCREENS) | review §5.9 | RPH | wave 4d |
| SHR | A shared room (O-SHARED, D6) | review §5.10 | SCR | wave 4e |

## Operations

- Switch the workstation to gitops-nixos main after each release that the pin picks
  up (needs the operator's sudo).
- The restic backup and its recovery rehearsal must not collide on the repository
  lock (incident 2026-12-06 08:37).

## Closeouts

Each outcome's closeout records accepted criteria, review findings, repairs, coordinator
effort and elapsed time (estimates labelled), in its plan's revision log.

## Scene research follow-up

The [scene plan](listening-room-scene-time.md) retains the prerequisites.
T01–06, the T07 automated pilot and the T08 automated comparison are complete.
T08 P3 research also completed the [frozen live replay](../../experiments/lr_t08/results/jev-live/v1/README.md)
after the automated comparison. All 60 answers scored offline with paired
controls. Revert its evidence PR without spending again. The [T08 P3 phase and abstention study](../../experiments/lr_t08/phase/README.md)
is complete. Research compared rows, trained and graph scores, adjacent and
multiscale links on 144 native loops. Both localisers restored 24/72 faults
and abstained on 36/72 legal loops. No promotion. Revert the phase PR to
remove the study.

T05 P2 art after T02 shipped the [registered pack proof](../../experiments/lr_t05/proof.json).
Both packs restore their earlier frames by switching the active selection.
T06 P2 runtime after T03 shipped the [two-client recovery proof](../../experiments/lr_t06/evidence.json).
To leave shared time, use the unmodified local history. Neither rollback grants
write access. The [T09 automated study](../../experiments/lr_t09/README.md)
ran on simulated histories. Promotion still depends on T07 and hour-long
listener preference. Keep authored schedules.

All work below remains open. Evidence paths are proposed under experiments/.

| Work and owner | After | Acceptance | Evidence | Rollback |
|---|---|---|---|---|
| T07 P2 human cost · authoring | T07 pilot and correction capture | [Harness rehearsed](../../experiments/lr_t07/human/README.md), human block open. Randomise method-blind sessions on fresh paintings, natural references and real rejected proposals. Separate preview votes from edits. Group by painting and family. Record active and idle time, retries, rejection, accepted output, actual charges and time to acceptance | lr_t07/human | Disable capture and restore original proposals |
| T08 P3 advisory trial · editor | Phase and human cost | Compare rules alone with local advice and only justified graph or Jev alternatives. Show suspect region, explanation, reversible patch and abstention. Bound retries and stop on regression or no gain. Require lower held-out correction effort and zero protected writes | lr_t08/editor | Manual undo and rules only |
| T09 P3 prediction · research | T06 and T07 | Compare timers, semi-Markov dwell and constrained 1D event tokens referencing spatial entities. Test long silence, calibration, censoring, fork isolation, causality and hour-long preference. Freeze accepted events and prove identical offline seeks without predictor | lr_t09/events | Replay frozen history with timers |
| Unnumbered spatial research · authoring research | T07 effort baseline | Compare one-shot sparse programs, layout first, registered motion fitting and a small specialist under equal briefs and human budgets. Train on consented corrections with family and style holdouts. Predict material masks, protected edges, phase, speed, occlusion and light links. Ablate graph refinement before joint still, motion and event proposals with T09. Prove single-track edits without repaint and deterministic offline model-free playback | spatial/holdouts | Keep plate, editable score, behaviour graph and history independently versioned and replaceable. Stop at parity with simpler methods |
