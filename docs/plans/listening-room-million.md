# If we had a million: the most delightful listening space on a desktop

Proposed 2026-12-04 (feat/million). A thought experiment with a working end: imagine a
studio with a $1M budget, rank what it would make by wow per effort, find the part of
each idea that software alone can deliver, and build the best two now.

Out of scope here because others are building them: Living light (scene lights that
follow the music), the scene dissolve and music crossover on room change, and
WorldWindow scene import.

## What the money would buy, ranked by wow per effort

| # | Idea | What $1M commissions | Wow | Effort with money | The software core (no money) |
|---|------|----------------------|-----|-------------------|------------------------------|
| 1 | **Rooms that keep the hour** | A painter makes dawn, day, dusk and night plates of every room plus seasonal variants; a VFX house adds weather passes | High: the room outside your window matches the one on screen | Medium | Compute the real sun position from the system timezone's own coordinates (in the tz database, no location permission); grade the scene by the light of the hour and draw seasonal weather (snow, leaves, petals, fireflies) procedurally in the room's own windows and skies |
| 2 | **An original score for every room** | Composers write adaptive, stem-based scores per room; a session orchestra records them | High: the room has a voice of its own, and it works offline | High | A seeded generative composer: per-room key, mode, tempo and instrument palette; additive pads, bell/plucked/felt-piano voices and a drone, a circular reverb so the loop is seamless; rendered locally on first use |
| 3 | Binaural, spatial soundscapes | Ambisonic field recordings, HRTF mixing, head tracking | High on headphones, invisible on speakers | High | Place the procedural beds' events in stereo space with Haas/ITD panning and slow orbiting; a "headphones" toggle |
| 4 | Showpiece onboarding | A title sequence, a narrated first-room ritual, a hand-drawn tour | Medium-high, once | Medium | A first-run "doorway" that chooses a room for the hour and season (builds on 1) |
| 5 | Narrative and ritual layer | Writers and voice actors: arrival greetings, stories between tracks, a closing ritual | Medium-high | High (voice talent) | A synthesised arrival chime and a closing bell with a long fade when the timer ends; presenter scripts that know the hour |
| 6 | Accessibility as a feature | Audio description of every scene by a describer, captioned presenter, a high-contrast set | Medium (high for those who need it) | Medium | Scene descriptions as accessible labels, the presenter's text as captions |
| 7 | Companion device | An e-ink bedside display, a knob, a phone app | Medium | Very high (hardware) | The existing phone/desktop bridge and the Waybar popover |
| 8 | Parallax and living 3D scenes | Depth-painted plates, a real-time renderer | High | Very high | Depth estimated from the plate, slow camera drift (touches the Scene widget others are changing now) |
| 9 | Smart-home light sync | Hue/LIFX partnerships | Medium | Medium | Out: needs the network and devices |

1 and 2 give the most wow for the least effort and are both mostly code once the
money is taken out: the art is already there, and synthesis replaces the session
musicians. They are also visible and audible in the first minute: the room is already
showing the hour when you enter it, and the score is one button away on Now. 3–6 are
good follow-ups; 7–9 need hardware, the network or the Scene widget.

## Chosen now

### A. Rooms keep the hour

On Now the room is graded by the real light outside: cool and deeper at night, a blue
hour at dawn and dusk, warm low sun at golden hour, untouched by day. The season adds
weather in the room's own windows and skies: snow in winter, falling leaves in autumn,
drifting petals in spring, fireflies on summer nights. Rooms names the hour.

Acceptance:

1. **The sun, locally.** The sun's elevation, sunrise and sunset are computed from the
   date, the time and the coordinates the tz database gives the system timezone
   (`zone1970.tab`/`zone.tab`), with no network and no location request. Sunrise and
   sunset are within 10 minutes of published values for Helsinki, Sydney and New York on
   fixed dates; polar day and polar night are handled (no sunrise, no error). With no
   usable timezone the clock alone decides (night 22–06, day otherwise), and inspect says so.
2. **Phases and seasons.** The hour is one of night, dawn, golden morning, day, golden
   evening, dusk (by sun elevation); the season is winter, spring, summer or autumn by
   month, swapped in the southern hemisphere.
3. **Visible grade, bounded.** On a fixed test scene the night grade lowers mean
   luminance by 10–35 %, golden hour warms it (mean red rises relative to blue), and day
   changes mean luminance by under 3 %. No grade colour exceeds 0.45 alpha. The overlay
   never takes input (clicks and keys reach the controls beneath).
4. **Weather in the right places.** Particles are drawn only inside the room's sky or
   window regions: the rain, cloud and smoke regions of its scene tuning, the upper sky
   of outdoor rooms without them, and nowhere for a windowless room. Pixels outside the
   regions never change because of particles. At most 60 particles, and fireflies
   pulse at no more than 1 Hz (well under 3 flashes per second).
5. **Motion rules.** Reduced motion keeps the static grade but draws no particles and
   runs no frame clock. Leaving Now, hiding the window or turning the preference off
   stops the frame clock. The grade is recomputed at most once a minute.
6. **A switch.** Preferences → Scene and motion → "Follow the hour and season"
   (default on). Off removes the grade and weather at once.
7. **Named.** The Rooms page shows the hour in words, for example "Evening in Helsinki ·
   sunset 15:12 · winter".
8. **Inspect.** `listening-roomctl inspect` reports `room_hours`: phase, season, sun
   elevation, sunrise/sunset, place and whether coordinates or the clock decided.

### B. Every room has its own score

Each room has an original generative score, composed by code from a seed: its own key,
mode, tempo and instruments. It renders on this machine the first time you ask for it,
needs no network, and plays as the music or under it as ambience.

Acceptance:

9. **Original and reproducible.** `room_score.render(room_id)` is deterministic: the
   same room and score version give identical samples. Every room id gets a score (the
   nine built-in rooms have hand-chosen profiles; any other room, such as an imported
   one, gets a seeded profile). Scores of different rooms differ in key or mode and in
   timbre (pitch-class profile and spectral centroid differ measurably).
10. **Listenable.** Stereo, at least 120 s, a seamless loop (the wrap-around step is no
    larger than an ordinary step in the signal), RMS near −23 dBFS (±3 dB), peaks at or
    below −3 dBFS, no DC offset, nothing above 3 rises per second in level.
11. **Offline and cached.** First use renders into `$XDG_CACHE_HOME/listening-hub/scores/`
    in under 15 s on the dev host with no network; later uses reuse the file; a
    half-written file is never played (atomic replace); a stale version is re-rendered.
12. **Reachable in the first minute.** On Now, the Mix's Ambience row offers "Room score"
    when no ambience plays; Listen's offline sounds list the room scores; when the room's
    music fails to start, the failure card offers "Play the room's score". Choosing it
    starts it with the existing local-source path, so stop, mute, volume and the timer
    work unchanged. The preview stays silent.

### Both

13. The full suite (`scripts/listening-dev.sh test`) and `nix build .#listening-hub`
    pass. README (tour, preferences) and CHANGELOG `[Unreleased]` describe both.
14. Evidence: screenshots of a room at day, golden hour and night, and in each season,
    and short audio renders of several scores, under the session scratchpad.

## Results (2026-12-04, feat/million)

- Unit oracles: `tests/test_listening_million.py`, 26 tests, all pass (criteria 1–4, 6, 8–12 at the data level;
  published sunrise/sunset for New York, Sydney, Helsinki and London within 10 min; polar day and night).
- GUI acceptance: `scripts/listening-dev.sh acceptance OUT million`, 22 checks, all pass
  (`tests/probes/expected/million.checks`): grade luminance and warmth on the real window, weather confined to the
  painting's windows, frame clock only with motion and on Now, the switch, the Rooms line, the Mix's Room score,
  Listen's score list and the failure card's Play the room's score.
- Criterion revision, H4c (weather confinement on the screenshot). R0 mapped the painting's windows from widget
  bounds without the window frame's offset in the screenshot and failed (6 stray pixels, then 109 with a looser
  clip). R1 adds the surface offset (`get_surface_transform`) and keeps a 1–2 px antialiasing margin; the
  implementation also changed from a GSK clip to arithmetic clipping of each dot, so confinement no longer
  depends on the renderer. The unit oracle (Pillow rendition, zero tolerance) was unchanged throughout.
  The screenshot oracle's terms: a pixel changes when its summed RGB difference between two shots 1.5 s apart
  exceeds 24; only the top 50 % of the window is judged; regions are mapped with `cover_rect` at scale 1
  (no HiDPI on the probe's Xvfb). R2 (review): weather moved to After hours (Midnight library's windows show
  rain and now get none), and a zero-tolerance unit oracle drives the real `HoursLayer._weather` draw path with
  a recording snapshot (1e-3 px for Graphene's float32).
- Criterion revision, 10 (seamless loop). R0 compared the wrap's step with the 99.9th percentile of all steps
  and passed scores whose drone partials did not complete whole cycles in the loop (after-hours ran 13874.79
  cycles), so the phase jumped at every wrap: a click. A tighter step percentile does not discriminate (the
  fixed renders' wrap steps sit at 0.5–1.2 times the local 90th percentile, the broken ones at 0.4–1.5). R1
  fits a linear predictor on the 4000 samples before the wrap and compares its worst residual across the wrap
  with the 99th percentile of its residuals before it: the broken full-length scores gave 3.2–34 on eight of
  nine rooms (northern-quiet's jump happened to be small, 0.9), the fixed ones stay below 1.5; the limit is
  2.5, with an injected 55.37 Hz partial as the positive control. The drone now rounds each partial to
  k/seconds, and the score version is 2, so cached v1 scores are re-made.
- Review fixes (R2, 2026-12-04): TZ is used as given (TZ=UTC, TZ=, CET, EST5EDT name no place and the clock
  decides); UTC and Etc/* zones never name a place; sunrise and sunset are formatted in the named zone, so DST
  days are right; Finnish discoveries' weather falls in its open sky (outdoor skies override tuning), outdoor
  skies were narrowed by eye to clear the tree crowns, and rain windows
  get no weather; a score of any room id (an imported room's too) keeps its name and kind; cache cleanup matches
  only `<id>-v<n>.(ogg|wav)` and removes crashed renders' temporary files after five minutes; room ids are
  `[a-z0-9-]`; a render stops within 0.1 s of its cancel; the output format is looked up once. The probes run
  through `scripts/listening-dev.sh` see a fixed hour (`LISTENING_HOURS_AT`, a summer afternoon in Helsinki:
  no grade, no weather), so pre-existing screenshots no longer depend on the wall clock.
- Scores: render 1.6–2.1 s per room on the dev host, RMS −23.0 dBFS, peaks −4.4 to −6.8 dBFS, 150 s, about
  1.5–1.9 MB each as Ogg Vorbis. Whether they are *good* music is a listening judgement the oracles cannot make.

## Acceptance revisions

### 2026-12-05, acceptance author: o5 S7 Rooms hero counts its labels, judges the hour line, and keeps its pill

O5 (`tests/probes/listening-o5-acceptance.py`) has no plan with an "Acceptance revisions" section; the hero's hour
line that changed its checks comes from this outcome (criterion "the Rooms line"), so the revision is recorded here.

1. Label count. Original checks: "S7 Rooms hero (last room ROOM): every text >= 4.5:1 (12 labels)", one per room, the
   count written into the name. Original failure (integrate/wow): the hero's hour line (`RoomsPage.hero_hour`) is a
   13th label, so the verdict reported the eight entries missing and the same checks new under "(13 labels)".
   New checks: "S7 Rooms hero (last room ROOM): every text >= 4.5:1, the hour line among them (@@ labels)". The count
   is a measured span, as the Waybar popover's has been since O11-CONTROL phase 2. The 4.5:1 bound on every hero
   label is unchanged, and the check now also requires `hero_hour` to be shown and judged among the labels, so the
   hour line cannot drop out of the measurement unnoticed. (A first run that looked up the page-title
   `hour_line` instead failed all nine rooms on that clause, which shows the clause bites.) The original names stay
   as a comment in `tests/probes/expected/o5.checks`. Long chant's five S7 checks (ninth room) are added to the
   expected list, so they are required rather than merely allowed as new.
2. Measurement. `contrast_of` photographed the backdrop with each label at opacity 0, which also hides the
   label's own CSS background. aa7b774 put the hero hour line on a 60 % black pill drawn by the label itself, so
   the oracle still compared its white text with the bare sky: on the merge of aa7b774 it read
   "Afternoon in Helsinki · sunset 22:49 · summer" at 4.34:1 over Wizard valley, the pill not in the picture.
   The revised measurement hides only the glyphs and their text shadow (`color: transparent; text-shadow: none`
   at user priority), so a label's own background stays as the backdrop its text is read against. Labels without
   a background measure as before. The ORIGINAL measurement still runs for the hero and prints as an uncounted
   SUPERSEDED line with its worst label.
3. Result on the merge of aa7b774 (test/oracle-rev 0bea230 + this revision): o5 243 passed, 12 failed (the 12
   known), 0 new, 0 missing. S7 Rooms hero passes for all nine rooms with the hour line judged (13 labels each);
   Wizard valley's hour line reads 4.57:1 on its pill (the box's 90th percentile still takes the bare sky at the
   pill's rounded corners, so the reading is conservative; the bare-sky ORIGINAL reading is 4.34:1, SUPERSEDED
   FAIL). Keeping labels' own backgrounds also lowers Now's "Live radio" chip from about 8:1 to 5.6:1 (atomic lounge)
   and 5.8:1 (Finnish discoveries): its text is now read against its own chip, as it is seen; both still pass.

### 2026-12-05 (later), acceptance author: o5 contrast photographs in the widgets' own coordinates

- Original measurement: `grab(window)` took the screen from (0, 0) to the window's width and height, and
  `contrast_of` cropped it at each label's `compute_bounds(window)`.
- Original failure (found by the coordinator, verified by the author): a client-side-decorated window's content
  starts inside its surface's shadow margin. On the probe's Xvfb `get_surface_transform()` is (5, 5) for a
  1190x790 window on a 1200x800 surface, so every crop sat 5 px up and left of its label. A probe-own window with a
  solid magenta 40x30 box at (100, 60) showed it on screen at (105, 65); the old grab finds 875 of its 1200 pixels
  inside its bounds. The hero hour line's box took a 5 px strip of bare art along its top and left, which set its
  90th percentile: wizard-valley read 4.62:1 (4.34:1 with the original whole-label hiding) while its text sits on
  the pill.
- New measurement: `grab` offsets the screen box by `widget_origin` (the native's surface transform plus the
  widget's place in its native; Xvfb has no window manager, so surfaces sit at the screen's origin). New check
  "S7 calibration: a solid widget measured through the contrast grab fills exactly its own bounds (pixels map to
  widget coordinates)": the magenta box must fill all 1200 pixels of its bounds with none in the 2-px ring; its
  detail also reports the unaligned grab's count (875) as the negative control. The first revision's unaligned
  reading and the original reading still print as SUPERSEDED lines for the hero, and a NOTE gives every room's
  hour-line ratio under all three. S8's focus-ring grabs use the same mapping; their readings did not change.
- Hour line, aligned / unaligned (first revision) / original: midnight-library 20.28 / 18.94 / 17.79,
  night-drive 19.82 / 15.82 / 14.65, northern-quiet 19.72 / 14.80 / 13.80, velvet-circuit 19.91 / 17.49 / 14.67,
  after-hours 19.66 / 17.33 / 13.83, atomic-lounge 19.03 / 10.76 / 10.18, finnish-discoveries 18.07 / 6.88 / 6.77,
  wizard-valley 16.84 / 4.62 / 4.34, long-chant 19.67 / 15.23 / 12.61 (main 1f506a9, 60 % pill; the bound 4.5:1 is
  unchanged). o5: 244 passed, 12 failed (12 known), the calibration check new and passing.
