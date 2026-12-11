# XMAS: Christmas rooms (Advent window, Jouluaatto, Blue hour)

Status: acceptance written (2026-12-11, branch `test/xmas` from main `1f3d026`), implementation not started.
Owner of this document and of its oracles: the independent acceptance author. Implementers own the design; they do
not edit the criteria, the oracle suite, the probe or its expected list. A criterion that turns out wrong is raised
with the acceptance author and revised here, with its original kept.

## Source

- Operator decision 2026-12-11: ship all three rooms designed in the XMAS design set (`concepts.md`), with the
  integration design in the same set (`integration.md`). Where they differ, `concepts.md`'s accents, bells and
  verified streams win (its section "Reconciliation with integration.md").
- Priorities: (1) **Advent window** (`advent-window`) by about 20 December 2026; (2) **Jouluaatto** (`jouluaatto`)
  for 23-26 December; (3) **Blue hour** (`blue-hour-snow`) may follow after Christmas and may stay into February.
- Product direction: Listening Room is a holistic ambiance setup. A room is its scene, light, motion and palette as
  much as its audio, so the visual criteria below are first-class, not polish.

The criteria are grouped so the rooms can be accepted one at a time: the shared criteria (1-30) hold for every room
that has landed, and each room adds its own (31-40). See "Acceptance gates per room".

## Words

- **Christmas room**: one of `advent-window`, `jouluaatto`, `blue-hour-snow`. **Year-round room**: the nine rooms of
  main `1f3d026`, in their order: midnight-library, night-drive, northern-quiet, velvet-circuit, after-hours,
  atomic-lounge, finnish-discoveries, wizard-valley, long-chant.
- **Known** rooms: every recipe in `room_catalogue.RECIPES`. **Offered** rooms: what `room_catalogue.rooms()`
  returns, and every surface that browses from it (Rooms grid, Surprise me, the mini player, the `menu` of
  `listening-roomctl`, the accessibility list, entry by id).
- **Local date**: the date of the current instant in the listener's time zone: the zone named in
  `LISTENING_HOURS_AT` when it is pinned and the zone is known, else the system zone. With a pinned instant whose zone
  is absent or unknown, the date in the pinned timestamp's own offset.
- **Advent Sunday**: the first Sunday of Advent, the Sunday on or before 3 December (2025-11-30, 2026-11-29,
  2027-11-28, 2028-12-03).
- **Season window**: the whole local days a room is offered, both ends included. A window may wrap the new year:
  on 3 January 2026 the window that began on Advent Sunday 2025 is current.
- **Pins** used below (all `LISTENING_HOURS_AT`): *in season* `2026-12-20T18:00:00+02:00 Europe/Helsinki` (night,
  winter, snow), *June* `2026-06-21T13:00:00+03:00 Europe/Helsinki` (the probes' default; day, summer, no weather).
- **Says / tells**: text the listener can see in a window that is on screen.

## Criteria

### Shared: the season

1. **Known all year, offered in season.** `RECIPES` holds all three Christmas rooms all year. With the in-season pin
   `rooms()` offers each exactly once; with the June pin it offers none of them, and the nine year-round rooms are
   offered in their existing order with their existing content. The Rooms grid, the mini player and the menu follow
   `rooms()`. Imported local rooms still come after every built-in room.
2. **Edges by whole local days (Helsinki).** Advent window and Jouluaatto: `2026-11-28T23:59:59+02:00` out,
   `2026-11-29T00:00:00+02:00` in, `2027-01-06T23:59:59+02:00` in, `2027-01-07T00:00:00+02:00` out. Blue hour:
   `2026-11-30T23:59:59+02:00` out, `2026-12-01T00:00:00+02:00` in, `2027-01-06T23:59:59+02:00` in; its end is
   criterion 39.
3. **Advent is recomputed every year.** `2027-11-27` out and `2027-11-28` in; `2028-12-02` out and `2028-12-03` in;
   `2025-11-29` out and `2025-11-30` in; `2026-01-03` in (the window of Advent 2025 wraps the new year). Nothing is a
   fixed 1 December or 29 November.
4. **Another time zone.** The listener's zone decides, not UTC and not the offset written in a pin:
   `2026-11-29T04:30:00+00:00 America/New_York` (New York 28 November 23:30) out, `2026-11-29T05:30:00+00:00
   America/New_York` in; `2027-01-07T04:30:00+00:00 America/New_York` (New York 6 January 23:30) in,
   `2027-01-07T05:30:00+00:00 America/New_York` out; `2026-11-28T11:30:00+00:00 Pacific/Auckland` (Auckland 29
   November 00:30) in. A pin with no zone or an unknown zone (`Not/AZone`) uses its own offset's date.
5. **A malformed season is never fatal.** A recipe whose `season` is malformed (an unknown anchor, `13-40`,
   `02-30`, a missing end, numbers instead of strings, a string or list instead of a mapping) is not offered;
   `rooms()` raises nothing; every other room is offered as before; the problem is logged in at most one line per
   `rooms()` call and at least once. A recipe with no `season` is year-round. `RECIPES` is never modified.
6. **Midnight while open.** With the window and the mini player open and the clock moving from `2027-01-06T23:59:30`
   to `2027-01-07T00:00:30` (Helsinki): within 60 s, without a restart, Rooms no longer offers the two rooms whose
   window ended; `rooms()` answers by the new date at once. A listener inside Advent window at that moment stays in
   it: music, scene and lighting continue, Now and the mini player still show the room's name and picture, and no
   error is shown.
7. **Entering out of season (operator decision D1, recommended default encoded).** Out of season, `enter` with
   `room_id` of a Christmas room (session command, `listening-roomctl enter`, a desktop or phone link) is refused
   with one plain line that names the room and the day it returns, recomputed for the next window ("Advent window is
   here from 28 November" when refused on 7 January 2027; "... from 29 November" when refused on 21 June 2026). It
   does not say "Room not found". Nothing starts: no music, no picture, no lighting scene.
8. **Saved rooms survive the season.** A room saved from a Christmas room in season is, out of season, listed under
   Yours with its name, poster and the line "saved from <room name>" (as `saved_entry` writes it for any room),
   enterable, and plays its saved source, scene and atmosphere. Its stored recipe is unchanged by the season ending.
   Renaming and deleting it work as for any saved room.
9. **Preparation stays possible all year; phones do not collect clutter.** Out of season the Christmas rooms are
   still accepted by `scene-import --room ID`, listed for a lighting scene in Preferences, and have their score and
   chime. `online_services.remote_commands()` never lists a Christmas room, in season or out (integration.md 1.2:
   a phone command "Enter Advent window" in July is clutter). Year-round rooms keep their commands.
10. **The doorway knows the season.** "Find me a room" / the doorway proposal (`inspect` `arrival.doorway.proposal`):
    on 20 December 2026 at 18:00 and at 15:30 (Helsinki) it proposes a Christmas room that is offered then; on 23, 24
    and 26 December evenings it proposes Jouluaatto (criterion 36); it never proposes a Christmas room outside that
    room's window (21 June, 28 November 20:00, 7 January 18:00, 15 January 18:00 and 15 January in Sydney), and
    never Blue hour after 6 January even when Blue hour is offered into February (so O16R's January pins keep
    proposing year-round rooms).
11. **Builds pass in December and in June (acceptance revision R1).** The unit and oracle suites
    (`tests/run_suites.py`, the package checkPhase) and the window suites see the June pin unless the caller sets
    `LISTENING_HOURS_AT`, so the room-list oracles of O13W, O16A and O16R mean the same in a December build as in
    June. Existing oracles are not edited to accept seasonal rooms (R2 only scopes one premise to year-round
    recipes). The package build passes with the build host's clock in December and in June, and the built assets
    (loops, stills, posters) do not depend on the build date.

### Shared: the room as a place (each Christmas room)

12. **The painting.** `src/artwork/<room>.jpg` (or `.png`), original, at least 1440 px wide, 16:9 within 1 %, no more
    than 900 KB; the new repository bytes for the room (plate, masks, tuning, prompt record) no more than 1 MB. The
    painting shows open air (window panes or sky) where December's snow can fall, at least one warm light source near
    the focal point, and keeps its focal element in frame at `cover_rect` focal (.5, .42) in the 360 px card and at
    3440x1440. It is complete as a still: lit candles are painted lit; nothing is carried by motion alone.
13. **Validated in the package build.** `SCENES['room-<room>']` exists with title, accent, description, motion,
    audio_tone, plate, effects and `rigid` regions; `src/validate_vistas.py` passes for it (1440x810, 480 frames,
    20 s, 24 fps, silent, still equals plate, background static, seamless loop, rigid structure stable).
14. **Motion is slow and never flashes.** Two to four kinds of motion from the motion engine's kinds (a kind may have
    several rectangles, one per lamp; at most 12 rectangles, existing rooms use 2-10), inside the painting. In the
    built loop, no effect rectangle's mean luminance rises (by 5 % or more of its median) more than
    3 times in any second: the O14L bound (`living_light.MAX_RISES_PER_SECOND`, WCAG 2.3.1). No effect is faster
    than candle flicker (0.5-2 Hz); fire and glow swell over seconds; no synchronised flicker.
15. **Snow only in the open air.** `src/weather/<room>-open.png` and `-depth.png` exist (made by
    `scripts/weather-masks.py` from `src/weather/rooms.json`), so `room_weather.maps_for('room-<room>')` has maps.
    In winter, `room_hours.compose` (what Now draws) puts snow only inside the open map (O20W's 1 px plus 0.4 %
    tolerance and stray allowance) and visibly so (at least five visible flakes in the open air in the median frame).
    For the two interiors the open map is the window panes only (2-35 % of the painting); for Blue hour at least 35 %.
    The painting contains no falling snow (lying snow is fine): the December overlay owns falling snow (review record,
    criterion 29). In the window, on the in-season pin with motion on, the weather layer runs snow in the room. On
    29-30 November the app's season is still autumn; whatever the overlay draws then stays in the open map too.
16. **Reduced motion is fully still.** With reduced motion on, the room shows its still: no snow drawn, no effect
    motion, no living-light change; two captures of the scene 3 s apart are identical (within 1/255 mean).
17. **Living light has somewhere to live.** `src/scene_tuning/<room>.json` names at least one light-kind zone
    (`candle`, `fire`, `glint`, `shimmer`, `electrical`), at least one of them warm and within the middle 60 % of
    the painting; the zones together cover at most 15 % of the painting. The modulation is O14L's, unchanged (its
    bounds are tested there for every tuned room).
18. **The hour grades it.** Under `room_hours.compose` at night, dusk and day the grade is visibly applied (night's
    mean luminance at least 8 % below day's; dusk's tint moves the mean colour by 2/255 or more), and at night the warm zones' mean luminance is at
    least 1.5 times the frame's mean: the light still reads. Screenshots at the three hours are evidence for review.
19. **Card, preview, Now and mini player, wide and narrow.** In season, at 1440x1000 and at 360 px wide: the room's
    card is whole across, its name not ellipsized, its poster drawn; the preview opens with the room's name; Now shows
    the scene; the mini player shows the room's name. Screenshots of each are evidence for review.
20. **Accent.** `SCENES` accent is a `#rrggbb` that keeps `#111114` text at 4.5:1 or more, and differs from every
    other room's accent by CIE76 ΔE 5 or more (at a glance, side by side on Rooms). Operator decision D4 covers
    the two concept accents that fail this today. Playing is also said in words (unchanged behaviour).
21. **Screen-reader description.** `accessibility.AUTHORED['<room>']`: authored (not the fallback), within O16A's
    length bounds and at most 600 characters, plain text, not the card text, unlike every other room's, and naming
    what is painted (two or more of the room's own elements).
22. **Copy.** Name, subtitle and description in the house tone: place, light, sound, then the source named once; no
    exclamation marks; none of "festive", "magical", "cosy vibes"; no characters or brands named.
23. **Its own chime and score.** `room_score.PROFILES['<room>']` exists with the lead `concepts.md` names (Advent
    window `glass`; Blue hour and Jouluaatto `bell`), a key no other room uses, and `listening-roomctl chime
    arrival|closing --room <room>` renders within O16R's audio bounds. No sleigh bells anywhere.
24. **Entering feels like arriving.** Entering from another room uses the existing dissolve and music crossfade (O14L
    criterion 8 and 9 hold for this room) and rings the room's arrival chime once when chimes are on.
25. **A stream that is down leaves the room running.** When the room's source fails to start (404, timeout, refused),
    the room is still entered: its scene, snow, lamps and ambience run; Now says in plain words that the music could
    not start (or the source is unavailable); there is no retry storm (existing reconnect bounds).
26. **Missing art falls back.** When the room's built-in view is not available (asset missing, imported override
    damaged), the room shows its next view with a poster; nothing raises. `validate_vistas.py` fails the build when a
    shipped asset is missing.
27. **An imported scene can replace the view.** `listening-roomctl scene-import RELEASE --master MP4 --room <room>`
    works in and out of season; in season the imported scene is the room's view; a scene that ships no `sky.png` gets
    no snow drawn over it (the room's own masks do not follow the import).
28. **Sound beds are synthesised.** The room's suggested atmosphere is an existing bed (`fireplace`, `forest-wind`)
    or a new bed made by `render_atmospheres.py` from synthesis only, listed in `atmosphere_catalogue.SOUNDS` with its
    provenance; no recorded sample of any licence enters the repository.
29. **Provenance and licence.** The plate has a record in `src/artwork/prompts-*.json` (room id, file, prompt,
    generation method) under `src/artwork/LICENSE` (CC0); the prompt names no artist, studio, franchise, brand,
    character or "in the style of"; the painting shows no Santa or other mascot, no licensed character, no text or
    logo, no real recognisable place, no people. A review record in this plan (section "Review records") states, for
    the full-size still: no falling snow painted, none of the above, composition at 360 px. Streams are linked, never
    recorded.
30. **Told.** The CHANGELOG (`[Unreleased]` or the release that ships them) names the Christmas rooms and when they are
    offered; the README's room list mentions them as seasonal.

### Advent window (`advent-window`), by about 20 December

31. **Recipe and music.** Name "Advent window"; first view `room-advent-window`, then a year-round view; source
    `somafm-christmas-lounge` = `https://somafm.com/christmas.pls` (kind `radio`, the SomaFM `.pls` style of the
    catalogue, website on somafm.com); alternative `somafm-jolly-soul` = `https://somafm.com/jollysoul.pls` in the
    catalogue; tags include Christmas. Season `advent` to `01-06`. Suggested bed `fireplace`.
32. **Scene.** The window seat and stove at dusk: effects `candle` (the sill candles), `fire` (the stove glass) and
    optionally `steam`; light zones on the candles and the stove; open map = the window panes; accent per criterion 20
    (the concept's candle amber `#E3A866` measures ΔE 1.2 from Atomic lounge's `#e4a767`; see D4).
33. **The candles count the week (operator decision D3 for any fallback).** On Now and in the preview, with motion on
    and with reduced motion on, the number of lit Advent candles is: 1 in the first week of Advent (2026-12-03), 2 in
    the second (2026-12-07), 3 in the third (2026-12-14), 4 from the fourth Sunday (2026-12-21) through Christmas
    (2026-12-25) to 6 January (2027-01-06). Measured by meaning: against the four-candle picture, week *k* differs in
    exactly 4-*k* separate small regions, each darker than in the four-candle picture, together under 1 % of the
    scene; 25 December and 6 January equal the fourth week. The card poster may show four candles. A static
    four-candle plate is accepted only by operator decision D3, recorded as a revision here.

### Jouluaatto (`jouluaatto`), for 23-26 December

34. **Recipe and music.** Name "Jouluaatto"; first view `room-jouluaatto`; on 24, 25 and 26 December its source is
    `yle-radio-suomi` = `https://icecast.live.yle.fi/radio/YleRS/icecast.audio` (kind `radio`); on its other days
    it is `yle-klassinen` (existing). `yle-vega` (`.../YleVega/icecast.audio`) is optional. Its card names the source
    it plays that day. Season `advent` to `01-06`. Suggested bed `fireplace` (or a synthesised `jouluaatto-tupa`).
35. **Scene.** The tupa window: effects `candle` (table candle; the hillside candle field), `smoke` (sauna chimney),
    `glow` (sauna window); light zones on the kynttelikkö and the table candle; open map = the window panes. The
    himmeli is still in this release unless a region loop ships; if it ships it turns once per 60-90 s, stops under
    reduced motion and passes criterion 13. Accent per criterion 20 (the concept's straw `#D8B46A` measures ΔE 3.3
    from Velvet circuit; the concept's own alternative `#E6C27A` applies; see D4).
36. **Featured 23-26 December.** On 23, 24, 25 and 26 December (local date) Jouluaatto is the first room named on
    Rooms (the hero or the first card, on a fresh profile with no room to return to), and the doorway's evening and
    night proposal (criterion 10). On 27 December it is no longer first.
37. **Christmas Eve's subtitle (optional).** If the subtitle changes on 24 December it reads "Joulurauha at noon"
    before 12:00, the Declaration line only from 12:00 to 12:30 and only while Radio Suomi plays and Yle's 2026
    schedule confirms the channel, and the default subtitle otherwise and on every other day.

### Blue hour (`blue-hour-snow`), after Christmas if need be

38. **Recipe and music.** Name "Blue hour"; first view `room-blue-hour-snow`; source `181fm-christmas-soundtracks` =
    `https://listen.181fm.com/181-xsoundtrax_128k.mp3` (direct MP3, kind `radio`); alternative
    `181fm-christmas-classics` = `https://listen.181fm.com/181-xtraditional_128k.mp3`; description says "from
    181.FM". Suggested bed `forest-wind` (or a synthesised `snow-hush` with at most one bell stroke a minute).
39. **Its own window (operator decision D2).** From 1 December to 6 January, or to the last day of February
    (29 February in a leap year; 1 March out). If it stays after 6 January its source from 7 January is
    `yle-klassinen` and its card no longer says Christmas Soundtracks; the doorway never proposes it after 6 January
    (criterion 10).
40. **Scene.** The snowed-in lane at kaamos: effects `candle` (lanterns, 2-3 rects), `smoke` (chimneys), `glint` (at
    most one sparkle every few seconds); open map is the sky and lane (at least 35 %); accent `#8FB4DE`; one frame of
    weather for this room at 3440x1440 builds within `room_hours.FRAME_BUDGET_MS` (p95) in the window.

## Acceptance gates per room

| Gate | Must pass | May still fail (NOT YET) |
|---|---|---|
| Advent window | 1-30 for `advent-window` and the shared mechanism (5, 11), 31-33 | everything named for `jouluaatto` and `blue-hour-snow` |
| Jouluaatto | the Advent gate, 1-30 for `jouluaatto`, 34-37 | Blue hour's |
| Blue hour | all | none |

Oracle test classes and probe check names carry the room (`Advent*`/`AW`, `Jouluaatto*`/`JA`, `BlueHour*`/`BH`;
shared mechanism `Season*`/`S`), so a gate is read from the run without interpretation. A room that has not landed
fails with `NOT IMPLEMENTED YET (XMAS): <room> ...`, never with an error.

## Acceptance

- Oracles: `tests/test_listening_xmas_oracles.py`. Run: `scripts/listening-dev.sh test test_listening_xmas_oracles`.
  The loop checks (13, 14) need the built assets the dev script provides; without `LISTENING_HUB_ASSETS` they skip.
- Window probe: `tests/probes/listening-xmas-acceptance.py`, manifest name `xmas`, target list
  `tests/probes/expected/xmas.checks`. Run: `scripts/listening-dev.sh acceptance OUT xmas`.
- Build gate (criterion 11), for the integration owner before tagging:
  `nix shell nixpkgs#libfaketime -c faketime '2026-12-20 18:00:00' scripts/listening-dev.sh test` and the same
  with `'2027-06-21 13:00:00'`, then `nix build .#listening-hub` (the sandbox's clock is the host's: run it in
  December and record it).

| Criterion | Oracles (class) | Probe checks |
|---|---|---|
| 1 | `*Season.test_offered_in_season_only`, `SeasonMechanism.test_year_round_rooms_unchanged` | S1, S2, AW/JA/BH-1 |
| 2-4 | `*Season.test_edges`, `test_advent_every_year`, `test_time_zones` | |
| 5 | `SeasonMechanism` | |
| 6 | `SeasonMechanism.test_midnight_in_one_process` | S6a-S6e |
| 7 | `*Entry.test_refused_out_of_season` | |
| 8 | `*Entry.test_saved_room_survives` | S8 |
| 9 | `*Year.test_*` | |
| 10 | `Doorway.test_in_season_evenings_*`, `Doorway.test_never_outside_the_window` | |
| 36 | `Doorway.test_jouluaatto_is_proposed_*` | JA-36a, JA-36b |
| 11 | `PinnedSuites` (R1), O16A premise (R2) | |
| 12-18, 20-23, 28-29 | `*Scene`, `*Loop` | AW/JA/BH-15, -16, -18 |
| 19 | | AW/JA/BH-19* |
| 24 | | AW-24 |
| 25 | | AW-25 |
| 26, 27 | `*Fallback` | |
| 30 | `Records` | |
| 31-40 | `*Recipe`, `*Scene`, `AdventCandles` (premise only) | AW-33*, BH-40 |

### What the oracles bind

Beyond main, the oracles assume only what `integration.md` and `concepts.md` name: the three room ids and their view
ids `room-<id>`; the source ids and URLs of the verified stream list; the recipe field `season` as integration.md
1.1 writes it (`{'from': 'advent' | 'MM-DD', 'to': 'MM-DD'}`), read only for criteria 5 and 39; `rooms()` answering
by `LISTENING_HOURS_AT` at the time of the call; `room_hours.compose` (O20W's OC1); `room_score.PROFILES`;
`accessibility.AUTHORED`; `online_services.remote_commands()`; the session's `enter`, `save` and `inspect`. The
probe reads the window by meaning (cards from `window.rooms.card_for`, the largest mapped `Scene`, visible labels,
`window.hours.status()`), as O11S, O10P and O20W do.

### Author-set numbers

- Plate at most 900 KB, room total 1 MB (existing plates are 0.49-0.75 MB; integration.md estimates 0.6-0.8 MB).
- 5 % relative change counts as a flicker rise (criterion 14); 3 rises a second is O14L's bound, not mine.
- Open map 2-35 % for an interior, at least 35 % for Blue hour; light zones at most 15 % (O14L's derived-zone bound).
- Grade: night at least 8 % darker than day; dusk's tint at least 2/255 mean colour change (dusk is a hue shift, its
  luminance is within 0.5 % of day's in the existing rooms); warm zones at least 1.5 times the frame mean at night
  (the existing rooms are not bound by it; one of them measures 1.41).
- Open air: the existing outdoor rooms' open maps are 28-33 % of their paintings; Blue hour's is to be larger.
- Calibration (2026-12-11): the generic visual oracles of criteria 14-18 were run against the accepted rooms on
  main with the built assets. The flicker bound and the snow oracle pass for every room that has masks; the
  numbers above that the existing rooms do not all meet are marked as such.
- ΔE76 5 between accents: well above the just-noticeable 2.3, the smallest step that reads at a glance.
- Midnight: 60 s (integration.md 1.4) plus 5 s for the probe's own pump.
- Candles: a changed region is a component of more than 12/255 luminance difference; regions together under 1 %.

### Author-chosen seams

- The probe drives the real controller the way the window does (its poll). A season change that is noticed only in
  the session socket server's loop would not be seen there; if the design needs that, raise it.
- Out-of-season entry is judged at the session's `enter`; the CLI and the links reach the same command.
- Snow is judged against the room's own open map, plus the review record: the paintings do not exist yet, so there
  is no hand-drawn reference mask as O20W has. When a plate lands, the acceptance author adds a reference `air` mask
  drawn from it (revision), and the snow check uses it.

## Not encoded

- Criterion 9's Preferences lighting list and `scene-import --room` out of season are encoded only for
  `scene-import`; the lighting list reads `RECIPES` today and is checked by hand.
- Criterion 11's December package build: the build gate above, run by the integration owner; not a suite.
- Criterion 12's composition and 29's content rules: the review record (a person looks at the full-size still, the
  360 px card and the 3440x1440 crop).
- Criterion 24's dissolve and crossfade: O14L's probe measures them for all rooms; this probe checks the chime.
- Criterion 37: optional and copy-only; reviewed by hand if shipped.
- Home Assistant scenes and presenter personas: optional and later (integration.md 2.2); no criterion.
- Real audio and real streams: nothing here reaches the network. The verified streams were checked from the dev
  host on 2026-12-11 (concepts.md); the integration owner re-checks them on release day.

## Operator decisions

Each has a recommended default that the oracles encode; choosing another option is a recorded revision here.

- **D1 Entering a Christmas room by id out of season.** (a) Refuse with one line naming when it returns (recommended:
  saved rooms are the year-round path; links and phone commands stay honest). (b) Allow explicit entry all year and
  only hide it from browsing (criterion 7 then becomes "enters and plays"; saved-room criteria unchanged).
- **D2 Blue hour's end.** (a) 6 January. (b) The last day of February, with Yle Klassinen from 7 January
  (recommended: the operator said it may stay into February; it is a winter room more than a Christmas one). The
  oracles accept either, read from the recipe; the doorway never proposes it after 6 January in both.
- **D3 Advent candles fallback.** (a) Date-switched candles as criterion 33 says (recommended; it is the room's
  reason to come back each week). (b) A static four-candle plate for 2026, candles by week in 2027; criterion 33 then
  stays open as a known failure with this decision named.
- **D4 Accents that look the same as an existing room's.** Measured: Advent window `#E3A866` vs Atomic lounge
  `#e4a767` ΔE 1.2; Jouluaatto `#D8B46A` vs Velvet circuit `#d6b671` ΔE 3.3 (the concept's alternative `#E6C27A`:
  about 5). (a) Keep the concept hexes (criterion 20 then fails on purpose and is revised with this decision).
  (b) Keep the concept's hue families and pick values that pass (recommended; for example Advent `#ECB460`, ΔE ≥ 10
  from every room, contrast 9.6:1; Jouluaatto the concept's `#E6C27A` if it measures ≥ 5, else `#ECC06C`). The
  implementer picks within (b); the oracle measures.

## Escalation (implementer to acceptance author or operator)

- No image generator is available to make the paintings under CC0 as `src/artwork` records them.
- A painting cannot show open air without painting falling snow, or the focal element cannot survive the 360 px crop.
- The build cannot pass in December without changing what an existing oracle means.
- A verified stream stops answering before release.

## Existing tests that name the nine rooms

Acceptance oracles: O13W (`BUILTIN_ROOMS`, `rooms()` lists), O16A (scenes list; premise revised as R2), O16R (doorway
proposals). With R1 they see June and are not edited. Implementer unit tests that will need the implementer's update
once the recipes exist, keeping their meaning for the year-round rooms: `test_listening_million.py`
`ScoreTests.test_every_built_in_room_has_a_hand_chosen_profile` (sets of `RECIPES` and `PROFILES`),
`test_listening_rooms.py` (`RECIPES[-1]` is Long chant; nine choices), `test_listening_scene_import.py`
(`len(rooms()) == len(RECIPES)`, which no longer holds out of season).

## Evidence on main (`1f3d026`, 2026-12-11)

- Oracles: 110 tests, 11 pass (premises, R1 `PinnedSuites`, the year-round guards of criterion 1, the doorway's
  "never outside the window"), 99 fail, every one with `NOT IMPLEMENTED YET (XMAS)`; no errors. O16A with R2:
  35 tests, OK.
- Probe: 73 checks, 21 pass (every part ran, the June guards, the year-round premise, P25), 52 fail: the Christmas
  rooms do not exist ("Room not found", no card, no capture), plus S19 (below). Verdict: FAIL, 0 new, 0 missing.
- Calibration of the harness against year-round rooms that exist (`XMAS_PROBE_CALIBRATE`, the author's switch, not
  in the manifest run): card, preview, Now, mini player, chime, snow with motion on, reduced motion still and a
  stream that is down all pass for Northern quiet and After hours; the generic oracles of criteria 14-18 pass for
  the rooms with masks (see "Author-set numbers").

## Evidence on `feat/xmas` (`39ca932` merged with this branch, 2026-12-11)

- Oracles: XMAS 113 tests, 112 pass, 1 fails: `BlueHourScene.test_snow_stays_in_the_open_air_and_shows` (407 snow
  pixels outside the reference air, 68 allowed). The implementer's open map for Blue hour includes the near red
  house's chimney (its upper right half, x 0.08-0.12, y 0.19-0.24) and the mid ice lantern beside the lane (x 0.36-0.39,
  y 0.68-0.74), and snow is drawn over both. An implementation defect (the map in `src/weather/rooms.json`), not
  an oracle change. O20W 28 OK, O14L 37 OK, O10H 46 OK (1 skip).
- Probe (`acceptance OUT xmas`): 73 passed, 0 failed, 0 new, 0 missing.

## Found on main while writing this

- **360 px Rooms is wider than the window (O11S B3 fails on `1f3d026`).** At 360x800 on a fresh profile every room
  card is 432 px wide from x = 16, so its right side is cut off; O11S's own probe check B3 fails the same way
  (`scripts/listening-dev.sh acceptance OUT o11s`, 2026-12-11). This probe's `S19` guard repeats it, and criterion
  19's 360 px card checks (`AW/JA/BH-19e`) cannot pass until it is fixed. It is a regression for the integration
  owner, not a Christmas criterion to relax.
- **A season change seen only through the window's poll.** Under Xvfb's software renderer the snow's frame clock can
  keep the main loop busy past the window's 0.9 s poll, so a setting changed while snow runs is drawn late (the
  4dbd57f effect). The probe therefore turns reduced motion on before the window opens (part `reduced`) and keeps
  Moving picture off except where motion is judged; the midnight check (criterion 6) still waits on the window's own
  refresh, with Moving picture off.

## Review records

For each plate: reviewer, date, the still at full size, the 360 px card and the 3440x1440 crop looked at, and the
findings for criteria 12, 15 (no painted falling snow) and 29.

Common to the three (reviewer: the XMAS acceptance author, plate reviewer; 2026-12-11; plates as committed on
`feat/xmas` at `e2ca312`, 1672x941 JPEG). Looked at: each plate at full size, the window panes or sky cropped at
native resolution to look for flakes, a 3440x1440 crop made as `cover_rect` does (full width, rows from 0.42 of the
spare height), and a narrow centre crop scaled to 328 px as a stand-in for the 360 px card (the app's own card at
360 px is the probe's AW/JA/BH-19e screenshot, not this). The three prompts in `src/artwork/prompts-christmas.json`
were read in full: they name forbidden terms only to exclude them (revision R3) and name no artist or studio.

- **`advent-window`: pass.** 466,685 bytes. Criterion 12: a timber room at dusk with a three-sash small-paned window
  over a window seat; through it a snow-laden apple tree, a fence, a neighbour's house with one warm window and an
  open violet-blue sky. Warm sources at the focal point: four beeswax candles on the sill, painted lit (the flames are
  composited by `scripts/xmas-art.py`, as the provenance says; the still shows them lit), a paper star and the
  stove's ember glass. At 3440x1440 the candles, the panes and the stove stay in frame (blanket and window head
  trimmed); in the narrow card the window, the four candles and the star read. Criterion 15: no falling snow, streaks
  or suspended flakes in any pane; the snow is lying (branches, fence, ground, frost at the pane corners); the only
  vapour is the mug's steam, indoors. Criterion 29: no Santa, mascot or character, no text or logo (mug and book are
  plain), no people or pets, no recognisable place.
- **`jouluaatto`: pass.** 476,661 bytes. Criterion 12: a log tupa at night; two casements show a spruce, an oat sheaf
  on a pole by the gate, the frozen lake, a red log smoke sauna with a lit window and smoke, a far hillside of small
  lights and a few stars. Warm sources at the focal point: the seven-light candle arch on the sill (seven lights,
  counted, with their reflections in the glass) and the table candle; the large straw himmeli hangs upper left. At
  3440x1440 the arch, the sauna, the himmeli and the table candle stay in frame (the pastries are cut to their top
  edge); in the narrow card the arch, the sauna light and a corner of the himmeli read. Criterion 15: no falling
  snow in either casement; the specks in the sky are a few stars, the bright marks above the arch are its flames'
  reflections in the glass. Criterion 29: no Joulupukki, tonttu or any figure, no text, packaging, flag or crest, no
  people. Observation, not a failure of these criteria: the hillside lights read as a far village's windows as much
  as a field of grave candles.
- **`blue-hour-snow`: pass.** 400,858 bytes. Criterion 12: a snowed lane with footprints and a sled track between
  falu-red and ochre board houses, to a small plain white church with one lit window under a forest ridge and a large
  open sky graded to a thin apricot seam (no moon, no stars); spruces right, a kick-sled at the fence, chimney smoke.
  Warm sources near the focal point: three readable ice lanterns (near, mid, far) and the windows. At 3440x1440 the
  lane, the church, the lanterns and the sled stay in frame; in the narrow card the lane, the church and the mid and
  far lanterns read (the near lantern falls outside it). Criterion 15: the sky is a clean gradient, no flake, streak
  or haze of falling snow anywhere; all snow is lying. Criterion 29: no people, characters, sleigh or signage, no
  text or logo; the church and village are generic, not a landmark I can recognise. Observation: the eye level is
  near the lane rather than the high viewpoint the prompt asked for; not a criterion.

## Acceptance revisions

- **R1 (2026-12-11, before implementation; source: integration.md risk 1, the December hang fixed in 4dbd57f).**
  `tests/run_suites.py` sets `LISTENING_HOURS_AT` to the June pin unless the caller set it (empty still means the
  real clock), as `tests/probes/o6_env.py` and `scripts/listening-dev.sh` already do for the window. Original
  failure (anticipated, not observed): with the Christmas rooms in `RECIPES`, a December build's unpinned suites
  list them in `rooms()` and fail O13W `UseTests.baseline`, O16A `test_scenes_lists_each_room_once` and, for a Blue
  hour proposed in January, O16R `test_the_proposal_is_a_room_and_agrees_with_room_hours`. No oracle's assertion
  changed; their condition is now fixed instead of the build date. Observed failure under the pin (full suite,
  2026-12-11): `test_listening_weather.py` `WindowLayerTests.test_a_view_without_maps_is_asked_again_after_a_while`
  failed (`[] != ['scene-not-yet-imported']`) because June midday has no weather to ask for; unpinned it had passed
  only in the months with weather. The test now pins a winter evening for itself (`patch.dict` on
  `LISTENING_HOURS_AT`); its assertions are unchanged.
- **R2 (2026-12-11, before implementation).** O16A `Premises.test_nine_builtin_rooms_with_card_text` read every
  `{'id': ..., 'name'` in `room_catalogue.py`, so any seasonal recipe failed it in every month. It now reads the
  recipes without a `season` field; the original expression is kept in a comment. On main it finds the same nine.

- **R3 (2026-12-11, after the plates landed; source: implementer escalation E1).** Criterion 29's prompt check.
  Original failures on `feat/xmas` `e2ca312`: `*Scene.test_provenance` raised `AttributeError` (it iterated
  `data.get('assets', [])` over every `src/artwork/prompts-*.json`, and the pre-existing `prompts-exteriors.json`
  stores `assets` as a dict keyed by room id, with `method` for the generation method), and once past that,
  `assertNotRegex(prompt, FORBIDDEN_PROMPT)` failed all three rooms because the verbatim prompts name forbidden
  terms only in exclusion clauses ("no Santa, Joulupukki, tonttu or elf figures", "copyrighted or trademarked
  designs", "Avoid: ... Moomin-like figures"). Why: the records are verbatim and must stay honest, and an exclusion is
  not a request. Now: `prompt_records` reads both shapes; `requested_terms` reports every forbidden term outside an
  exclusion clause (a negation, "no / without / avoid / not / never / nor" or an `Avoid:` line, runs to the end of
  its clause and is closed early by any word that makes it a request again: with, featuring, but, except, an article,
  ...). The term list is unchanged. New controls `PromptCheck`: the real exclusion forms pass, and eleven requests
  still fail (a plain request, "in the style of", a request after a semicolon, after "but", "featuring", "except",
  "and a", a term before the negation, after an `Avoid:` line's full stop, behind an article, and on another line).
- **R4 (2026-12-11, after the plates landed; source: implementer escalation E3 and the seam "Author-chosen seams").**
  Reference air masks. Original state: the snow check judged against the room's own `src/weather/<room>-open.png`,
  which shows only that the weather follows the implementer's mask; O20W's roster test failed for the three rooms at
  day and night ("has no unmistakable sky drawn and is not in NO_WEATHER") and its sheet test asserted nine rooms.
  Now: the acceptance author drew `air`, `solid` and `sky` reference masks for the three rooms from the committed
  paintings (in O20W's `REFERENCE`, not copied from `src/scene_tuning` or `src/weather`); the interiors' air is the
  glass minus mullions and everything inside the glass, Blue hour's follows the outdoor rooms' convention. The XMAS
  snow check (`*Scene.test_snow_stays_in_the_open_air_and_shows`) now judges against the reference air with O20W's
  tolerance and stray allowance (stricter: a too-generous open map now fails); `test_open_air_maps` still checks the
  implementer's maps exist and their share. O20W's sheet test now expects every room in `SCENES` (the eight
  year-round painted rooms, Long chant and each seasonal room) instead of `len == 9`. Recorded in O20W's own revisions
  (`listening-room-feedback-2026-12-06.md`, fifth entry).
- **R5 (2026-12-11; source: implementer escalations E4, E5).** Two older oracles named the year-round rooms only.
  O14L `Fixtures.test_premises` asserted exactly seven lit tuned rooms and failed on the three seasonal rooms' light
  zones (criterion 17 requires them): it now expects the seven plus every recipe with a `season`, so each seasonal
  room must be lit too (recorded in `listening-room-living-light.md`). O10H
  `test_nothing_else_in_the_tuning_changed` compared the set of tuning files with main's and failed on the three new
  files (criterion 32 requires them): a seasonal room's own file is now allowed, nothing else may be added, and every
  file main had must still ship unchanged (O10H has no plan here; the revision is in the oracle's docstring).
- **E2 (2026-12-11, no oracle change).** `*Scene.test_review_record` failed for the three rooms because this plan
  had no review record. The plate reviewer viewed the plates and wrote the records above; the oracle is unchanged.

- **R6 (2026-12-11, after implementation; source: coordinator escalation B1).** Criterion 26's oracle
  (`*Fallback.test_missing_art_falls_back_with_a_poster`). Original failure: all three rooms failed only in the
  package build (`nix build .#listening-hub`): `checkPhase` runs `tests/run_suites.py` without
  `LISTENING_HUB_ASSETS`, so `ambience.ASSETS` was `src/assets`, every rendered view was unavailable and there was
  no year-round view to fall back to; under `scripts/listening-dev.sh test` it passed. Why: the oracle judged the
  environment it happened to inherit, not the app with its assets. Now the oracle points `ambience.ASSETS` at the
  rendered assets for its own process (`LISTENING_HUB_ASSETS` if set, else the `./assets` link the build makes) and
  fails with an actionable message if none exist anywhere. Not a skip; the assertions are unchanged.
- **R7 (2026-12-11, after implementation; source: coordinator escalation B2).** O14L's window probe walked every
  tuned room on its June pin; Advent window refuses entry out of season (D1), the light child raised `SessionError`
  and seven `Z` checks went missing. The year-round rooms keep their checks in the light child unchanged; a new
  `season` child pinned to 20 December 13:00 Helsinki enters each seasonal room with the same criterion 4 check
  and bar (`Z <room>: its light zones brighten ...`) after a premise check `S0` that every seasonal room is offered
  at the pin. Expected list `tests/probes/expected/o14l.checks` gains `S0`, the three `Z` checks and `C season`.
  The `season` child turns Follow the hour off: in December the hours layer's snow starves the window's main loop
  under Xvfb (the 4dbd57f effect) and crosses outdoor zones. Measured on 2026-12-11 with Atomic lounge and Night
  drive as controls in that child: with it on, the controls failed too (`no level`, or a negative rise); with it off,
  they passed, so the condition matches the light child's June midday (no weather). Recorded in
  `listening-room-living-light.md`.

## Decisions taken (coordinator, 2026-12-11)

Following the operator's direction (holistic ambiance first; ship all three rooms, Advent window first):
- D1: (a) out of season, entering refuses in words, naming the room and when it returns.
- D2: (b) Blue hour stays as a winter room to the end of February, with Yle Klassinen from 7 January; the doorway
  never proposes it after 6 January.
- D3: (a) the Advent candles count the Advent week by date.
- D4: keep the concept's colour families with distinct values meeting ΔE >= 5 (e.g. #ECB460, #ECC06C); the
  implementer chooses the final values within the criteria.

Scene art route: the existing room art was made with Codex's built-in image tool (src/artwork/prompts-*.json). The
three paintings are made the same way by a separate Codex worker from concepts.md, with prompts and provenance
recorded beside them; the implementer tunes and packages them.
