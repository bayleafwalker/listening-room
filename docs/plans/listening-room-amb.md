# AMB: the room is the home, and the mechanics are demoted

Status: acceptance written (2026-12-15, branch `test/amb`), implementation not started.
Owner of this document and of its oracles: the independent acceptance author. Implementers own the design; they do
not edit the criteria, the probe or its expected list. Disagreement with a criterion or a seam goes to the
acceptance author (see "Escalate when"), never into a workaround.

AMB is two outcomes of the UX review landed together (decision D4): O-AMB "The room is the home" and O-CALM
"Demote the mechanics".

## Why

- Product direction (operator, 2026-12-11): Listening Room is a holistic ambiance, visual and experiential first.
  It is not a player in the Winamp sense. A room is its visuals (scene, light, motion, palette) as much as its audio.
- UX review 2026-12-11 (`_artifacts/listening-room/ux-review-2026-12-11/review.md`), executive summary items 2, 4,
  5, 6 and 7, findings IA-1 to IA-4, FL-4, ST-4, the target structure in section 3, and the draft criteria in
  section 5 items 4 (O-AMB A1-A5) and 5 (O-CALM A1-A6). Its evidence:
  - B4: after the idle fade Now still shows "Live radio", the station's name in display type, its source and a
    "Choose a scene" pill. The room's own name is absent.
  - D1, G1: a library track played from Listen gives a room named after the track, called "Your listening room" in
    the mini player, and the mini player at 360 px is a black panel.
  - `listening-next-ui/04-mix-open.png`, B3: the Mix sheet has Change…, Pause, Mute, Stop, a menu and sliders per
    layer, plus "Placement needs Hyprland".
  - `listening-listen-ui/01`: Listen has nine chips, of which Speakers and History are not scopes; there are two
    Histories.
- Roadmap wave 4 (`listening-room-roadmap.md`), decision D4: the vocabulary and structure change lands in one go,
  and the acceptance author updates the existing oracles. Decisions D1, D2, D3, D5 and D6 concern the phone, hosting
  and guests; nothing here touches them.

## Words (one meaning each, from the review's glossary)

- **Room**: a place with a scene, light, ambience and a music slot. It has a name of its own. It is never named
  after a track, an artist, an album, a station or a radio.
- **Music**: what fills the music slot, and the place where it is chosen (today's Listen).
- **Sound**: the sheet with the room's layers (today's Mix): Music, Ambience, Scene, Presenter. "Mix" is kept for
  music collections ("AudioMuse mix", "Instant Mix", "A mix").
- **Played**: the one page of what played, with its marks.
- **Now**: the room itself, as a page.
- **At rest**: a page as it shows with no menu, sheet or dialog open and the pointer still.
- **Ambient mode**: Now after the idle timeout (4 s today), with nothing asking for attention.
- **Finite music**: music that ends by itself: a track, an album or a playlist played without a station.
- **Shown**: visible to the listener in a window on screen. **In words**: a text of at least three words.

## Facts verified on main (`74ac876`)

- The switcher has two targets. `src/next_window.py:185-186` adds Rooms and Listen to the view stack; Now is a page
  of its own outside it. `show_now` with no room answers with a toast only, "You are not in a room yet"
  (`next_window.py:1078-1080`).
- A launch already lands on Now while a room is on: `next_model.launch_view` (`src/next_model.py:71-73`).
- The idle fade hides `controls` and `header` only (`next_window.py:1490-1496`, `IDLE_MS = 4000` at `:40`). The
  source chip, the room name, the now line and the "Choose a scene" pill sit in a text box that does not fade
  (`:467-493`). Reduced motion, "keep controls", an open sheet or dialog, a banner and an action toast stop the fade
  (`:1482-1488`).
- Music started with no room copies the active room, else the last one, else a room `'id': 'custom'` named "Your
  listening room" with no picture (`src/room_session.py:1449-1453`); an unnamed recipe is named "Your listening room"
  (`:1490`). The window then titles an ad-hoc room by what plays (`next_model.room_title`, `src/next_model.py:369-377`;
  `shown_name`, `:388-393`), and falls back to "Your listening room" in the hero (`:88`) and on Now (`:306`).
- "Choose a scene" is a standing button on Now for a room started from Listen (`next_window.py:484-487`,
  `listen_first` at `:659`).
- The mini player takes its art from the room's scene (`src/next_mini.py:267-272`); a room with no picture has none.
  The mini layout replaces the window below 560 px (`next_window.py:42`).
- Finite music from Listen ends in silence: the probe's track reaches its end, the music is "Paused", and Now says
  nothing new (run on main, check K4). "Start a station from this" exists behind a row's menu
  (`src/next_listen.py:1847`).
- Listen's scopes are All, Your stations, Radio, Library, Live channels, World radio, YouTube
  (`src/next_listen.py:39-40`) and a second group Speakers, History (`src/next_listen_more.py:26`).
- There are two Histories: the History chip ("remembered": plays, bookmarks, ListenBrainz;
  `next_listen_more.py:524-546`) and the History page behind the "History" links (`next_listen.py:545-558`, `:1145`;
  `src/next_listen_plays.py:93`). Its headings are "From what I chose" and "Inferred from what you chose"
  (`next_listen_plays.py:19`). Both pages go back with a button "‹ Listen" (`next_listen.py:293`, `:549`).
- The station page shows Energy, Familiarity, Voices and Range (`src/next_station.py:13-21`), "Over time"
  (`next_listen.py:407`), "When it runs out" (`:436`), the presenter with its budget (`:456-465`), fallbacks and
  "Show what's up next" (`:490`). Energy's choices are Calm, Any, Lively (`next_station.py:14-15`).
- The Mix sheet is titled "Mix" (`src/next_mix.py:397`) and opened by a button "Mix" (`next_window.py:510-513`).
  A layer row has Change…, Pause, Mute, Stop, a menu holding Stop, and a level (`next_mix.py:101-173`; run on main:
  Music 6 controls, Ambience 7, Scene 8). The Presenter row has "Mute" (`:47`). The Scene row shows Workspace 9,
  Here, On top, Small and "Placement needs Hyprland…" (`:185-195`; run on main, check U7).
- Preferences' pages are Connections, Sound and output, Scene and motion, Phone and desktop, Recordings, About
  (`src/next_prefs.py:494`, `:988`, `:1106`, `:1268`, `:1324`, `:1509`). AcoustID and bulk enrichment are on
  Recordings.
- The shortcuts are grouped General, Rooms, Now, Mix, Listen (`next_window.py:74-86`); Ctrl+1, 2, 3 are Rooms,
  Listen, Now (`:66-68`).
- Captions are shown above the title and the controls' fade leaves them alone (`next_window.py:496-503`;
  `listening-room-accessibility.md` criterion 9).

## Acceptance criteria

Each criterion states what the listener sees or hears. Accepted alternatives are named; nothing else is. The
letters in brackets are the probe's checks.

### The room is the home (O-AMB)

1. **Now is a destination.** While a room is on, the switcher offers Rooms, Now and Music, in that order, on Rooms
   and on Music. Pressing Now shows the room. A window opened while a room is on opens on Now. [S1-S3, L1]
2. **No room, no dead end.** With no room on, the window opens on Rooms. Asking for Now (its shortcut) is answered
   on the page, in words that were not there before, and not by a toast alone. The switcher's Now is then absent,
   insensitive, or leads to those words. Asking starts nothing. [P0, H1-H3]
3. **Music started with no room on is in a room.** The room has a name of its own: not the track, its artist, its
   album, the station or the radio, and not a generic name. Now shows that name and the music as a separate line.
   The session reports the same name (to the mini player, the hero, MPRIS and the control tool). [R1, R2]
4. **That room has a scene of its own.** The session's room has a scene with a still, Now shows it, and Now has no
   standing "Choose a scene". Which room or scene it is belongs to the implementer (a purpose match is O-PURPOSE's);
   joining the last room is accepted. [R3-R5]
5. **No "Your listening room".** No surface shows it: not Now, the mini player, the Rooms hero, the Sound sheet,
   Music, Played, Preferences, a tooltip, or the session's name of the room. Rooms saved under that name by an
   earlier version are shown under a real name. [V1]
6. **Music started while a room is on joins it.** The room keeps its name and its scene, and the new music is the
   music line. [J1-J3]
7. **Ambient mode.** After the idle timeout Now shows only the scene, the light and the room's name. No control is
   shown, and no chip, pill or music line. Any input brings everything back within 1 s. With captions on, a caption
   stays shown beside the room name. Ambient mode does not begin while a start is pending, a failure banner or an
   action toast shows, a sheet, popover or dialog is open, or "keep controls" or reduced motion is set (as today).
   [I1-I6]
8. **Keep it going.** While the last item of finite music plays, Now offers "Keep it going". Pressing it makes the
   music go on past the end with related music, and saves no station. [K1-K3]
9. **An end is never silent and unexplained.** When finite music ends with nothing pressed, either the music goes
   on by itself with related music, or Now says in words that it ended and keeps offering "Keep it going", also past
   the idle timeout. Both are accepted. Silence with nothing said is not. [K4]
10. **The mini player carries the room.** At 360 px the mini player shows the room's art (its still is recognisable
    in a screenshot), is not a dark panel, and names the room. This holds for a music-first room as for a built-in
    one. [N1-N3, twice]

### The mechanics are demoted (O-CALM)

11. **Listen becomes Music, with four scopes.** The Music index has exactly the scopes All, Stations, Library and
    Radio, and beside them one control "More sources", which offers YouTube, Live channels and World radio. Each
    still works from there. Speakers stays reachable under More sources until Play on exists (O-SCREENS moves it).
    [M1-M5]
12. **The station page shows Feel and Presenter.** Feel has Calm, Steady and Lively. Presenter has one off/on
    control. At rest the page shows no mood row (Energy, Familiarity, Voices, Range, Over time, When it runs out),
    no fallbacks, no "up next" and no presenter budget. "Fine-tune…" shows all of them, and they work as before.
    Choosing a Feel changes the station and starts nothing. [T1-T5]
13. **The Sound sheet is calm.** It is opened by a control named Sound and titled Sound. It has rows Music,
    Ambience and Scene (and Presenter). At rest a row shows at most four controls: one that turns that layer off and
    on, one level (Scene has none), one way to change what fills it, and one way to more. An outdoor ambience adds
    its Window. The off/on control silences that layer alone and brings it back; music that can resume does so
    where it was. No control is named Stop, Mute or Unmute, in a row or in its menu. Placement words and platform
    caveats ("Workspace 9", "On top", "Placement needs Hyprland") are not shown at rest: they are behind the Scene
    row's "more", and a caveat shows only for a placement that the session cannot do. [U1-U7]
14. **Advanced.** Preferences has an Advanced page and no Recordings page. AcoustID, bulk enrichment and the track
    metadata review are on Advanced and on no other page. [F1, F2]
15. **One Played page.** After something played, Music offers "Played", and nothing on Music is named History.
    Played lists what played and holds the marks (what was remembered or bookmarked, and ListenBrainz). Its headings
    and sentences speak to "you"; none says "I". Buttons may keep the listener's voice ("I chose this"). [D1-D5]
16. **One vocabulary.** No surface names a place "Listen" or the sheet "Mix": switcher, back buttons, tooltips,
    sentences, and the groups of the keyboard shortcuts say Music and Sound. [V2-V4]
17. **Count (a review metric, not a gate).** The controls shown at rest on Now, on the Sound sheet and on the Music
    index are counted on every run and reported at closeout against main's: Now 13, Sound 27, Music index 44. [X1]
18. **Browsing starts nothing.** The switcher, Now, Sound, More sources, Played, Fine-tune and Preferences send no
    command that starts or stops anything. [G1]

## Author-set limits

The idle timeout + 1.5 s for ambient mode; 1 s for the controls to come back; 12 s for music to go on after an
end; likeness 0.30 between a screenshot and the room's still (main: 0.68 on Now, 0.33 in the built-in room's mini
player, at most 0.27 for another room's still or a black panel); a nearly black share below 0.75 (G1: 0.90); what
drew a control at rest leaves at most 25% of its white pixels in ambient mode.

## Ownership

The implementer owns: which room and scene a music-first start joins; how Now, the switcher and the narrow layout
are built; what "Keep it going" starts and whether an unanswered end continues by itself; the look of ambient mode
(the room name "as a whisper"); the Feel mapping; how More sources, Fine-tune and a row's "more" open; the layout of
Played and of Advanced; module and function names; their own unit suites (`tests/test_*.py` that are not
`*_oracles.py`) and evidence probes, updated to the new expectations listed under "Existing tests and oracles".

The acceptance author keeps: this document, `tests/probes/listening-amb-acceptance.py`,
`tests/probes/expected/amb.checks`, and every revision of the existing acceptance probes, `*_oracles.py` suites and
expected lists (see the next section).

## What the oracles bind

Code names are not vocabulary. The probe keeps the seams that exist on main and that other probes bind, so the
implementer may not rename them without the author:

- `NextWindow.show_rooms()`, `show_listen()` (shows Music), `show_now()`, `open_mix()` (opens Sound),
  `open_preferences()`, `current_page()` (`'now'` while Now shows), `kick_idle()`, `get_visible_dialog()`, and the
  action `win.show-now`.
- `window.listen.tune_library(item)`, `tune_radio(item)`, `show_station(station)`, `show_index()`.
- `next_window.IDLE_MS`, `next_window.SHORTCUT_PAGES` (titles), `next_model.scene_assets(active, presets)` and
  `window.presets`.
- The session's snapshot: `active.name`, `active.room_id`, `active.picture.enabled`, `active.picture.preset_id`,
  `layers.music.status`, `layers.atmosphere.status`; the commands `enter`, `leave`, `station.save`.
- Hidden means not mapped, not visible, or a widget opacity (its own or an ancestor's) at or below 0.05, as main's
  fade does. Hiding by CSS alone leaves a control focusable and readable by a screen reader, and counts as shown.
- Read by meaning: a control's name is its label, else its tooltip; the switcher is the group of toggles holding
  "Rooms"; the scopes are the toggles on the line of "All"; a row of the Sound sheet is the largest container
  around a layer's title that holds no other layer's title; a row's off/on control is a switch, or a button whose
  name says off, on, pause, play or resume; "Keep it going" is a control whose name contains "keep it going" or
  "keep going"; "More sources", "Fine-tune…", "Played", "Sound", "Advanced", "Feel", "Calm", "Steady", "Lively" are
  exact.

## Oracles

- `tests/probes/listening-amb-acceptance.py`, run by `scripts/listening-dev.sh acceptance OUT amb` (manifest line
  `amb`), judged against `tests/probes/expected/amb.checks`: 69 checks. It writes screenshots, `amb-acceptance.json`
  and `amb-metrics.json` (the counts and every text read per surface) into `OUT/amb`.
- Screenshot oracles: R4 and N1 (the room's still is recognisable: correlation of coarse light-and-dark features
  over the crops a cover fit can show), N2 (not nearly black), I4 (what drew each control and text at rest is gone
  after the idle timeout).
- Against main `74ac876` (run kept in `_artifacts/listening-room/amb-2026-12/main-74ac876/amb`): 23 pass, 46 fail.
  Passing there, as premises and guards: P0, P1, P2, H2, H3, J1-J3, I1/I3/I5 (built-in room), I5 (music-first
  room), N1-N3 (built-in room), U2, U5, U6, T2, T5, L1, X1, G1. All others fail, as the outcome is not built.

## Existing tests and oracles that D4 changes

D4 changes what many shipped oracles pin. None of them is revised in this commit: they bind surfaces that do not
exist yet, and revising them now would break main. Each revision is made by the acceptance author on `test/amb`
against the implementer's branch, dated in the owning plan's revision log and in the `.checks` header, with the
replaced check kept as a comment. Three kinds:

- **B (behaviour)**: the expectation itself changes. The author alone revises it.
- **Bi (binding)**: the expectation stays; the probe finds a widget by an old word, index or key.
- **R (rename-only)**: only the check's prose says Listen or Mix.

The implementer updates the unit suites and evidence probes they own to the new expectation given here.

### Expected lists: checks whose expectation changes (B)

| List | Checks | New expectation |
|---|---|---|
| `next.checks` | 4f (four "Mix row menu … options" lines), 6g, 6h, 6i | A row has at most one "more"; it holds no Stop. Try again still shows only after a failure. |
| `next.checks` | 6c, 6d, 6l | Music and Ambience have a level and one off/on control; no mute. The off/on control sends a layer command and only that layer changes. |
| `next.checks` | 6f | Scene has one off/on control and no level; placement and Moving picture are behind "more". |
| `next.checks` | 6j | Opening Sound and a row's "more" sends no playback command. |
| `o10c.checks` | L3, L6 | The row's visible off/on control turns that layer off alone (L1, L2, L4, L5 keep their meaning: off and on again). |
| `o11c.checks` | R1 | Radio room: the Music row's off/on control is a visible control, and no Sound menu holds a single item. |
| `o6.checks` | 8k, 8l (three), 8m | No healthy layer offers Try again, and none offers Stop; a failed layer offers Try again where the row shows it. |
| `o6.checks` | 1l | The timed scopes are All, Stations, Library, Radio and the three under More sources. |
| `o6.checks` | 4j, 4y (six) | "appears under Stations". |
| `o12pr.checks` | P1 | Station detail shows a Presenter switch; the budget is under Fine-tune. |
| `o12pr.checks` | P1b-R2, P1c (added 2026-12-17) | Less talking and Music only are read under Fine-tune; their expectations stay. |
| `o12pr.checks` | P2-R1, P2b-R3 | The Presenter row has its level and one off/on control; turning it off leaves the music alone. |
| `uxq-s.checks` | P15 | The Presenter controls on a saved station are enabled (off/on, Less talking, Music only). |
| `o10h.checks` | F0-F6 | The Familiarity and Energy choices are read under Fine-tune; their expectations stay. |
| `o10l.checks` | G9 (three widths) | Three view targets, Rooms, Now and Music, are on screen while a room is on (two with no room on, if Now is absent then). |
| `o10l.checks` | N2 (two widths) | The four scopes and More sources are not ellipsized. |
| `o11s.checks` | G1 (four widths) | Same, for the Music scope row. |
| `o11s.checks` | C8, C11-R2 | The shortcut groups are named Music and Sound. |
| `o19h.checks` | F1, F2, F3, R2 | The shelf is "From what you chose". |
| `o19h.checks` | H1, H2, T1, T5 | A Played link on Music opens the Played page; the plays and the taste section are on it. |
| `uxq-l.checks` | P-L7b, L7, P-L9b | Music offers Played; every control named Played shows the plays. |
| `o3.checks` | 6a, 6c-R1, 1g, B, D (two) | "History" reads "Played". |
| `o3.checks` | 2b, 2e, 2f, 2f (late World answer) | The scope and shelf are named Stations; World radio is under More sources. |
| `o3.checks` | 4c, 4d, 4e-4s2, 5a-5q, 3a-3f, 5r2-5r5, C (mood groups) | The mood rows, Hold, the fallback list and the end choice are read under Fine-tune; their expectations stay. 4c and 4d add Feel at the top level. |
| `o3.checks` | 4aa, 5-paging (added 2026-12-17) | The Instrumental only hint is read under Fine-tune; its expectations stay. |
| `o4.checks` | 3h (added 2026-12-17) | Ambient mode fades the controls over 700 ms; the probe reads the opacity after the fade (opacity 0 stays). |
| `o4.checks` | 5i-R1, D (two "page recordings" lines) | Bulk Enrich and the layout check are on Advanced. |
| `o5.checks` | S17e-S17h | Speakers is reached under More sources; what it lists is unchanged. |
| `o5.checks` | S17i, S17j, S17s, S17k | Bookmarks and ListenBrainz are read on Played. |
| `o5.checks` | S17m, S17u | Range is read under Fine-tune. |
| `sts.checks` | L3, L5 | "Stations" for "Your stations". |

Checks that stay as they are, on purpose: `o16a.checks` K5 (the caption stays while the controls fade; criterion 7
agrees), `uxq-s.checks` 01c (the "not in a room yet" toast is never shown as the answer to a start), `o9-ux`
"never a black room" (criterion 4 strengthens it), `o2.checks` 2a (the mood chips are O-PURPOSE's), the ambience
mode's own scopes (`o6.checks` 3d, 3e), and the New station dialog (`sts.checks` B6: moods beside the shelves).

### Expected lists: word swap only (R)

Listen becomes Music and Mix becomes Sound in the check's prose: `next.checks` 13 lines, `o10c.checks` 8,
`o10l.checks` 20, `o11c.checks` 5, `o11m.checks` 2, `o11s.checks` 4, `o2.checks` 2, `o3.checks` 12, `o5.checks` 6,
`o6.checks` 10, `million.checks` 2, `phc.checks` 2, `sts.checks` 2, `uxq-l.checks` 2, `uxq-s.checks` 7. No line
changes in jqc, o10p, o10y, o11fo, o11ft, o11h, o13w, o14l, o16r, o16s, o18s, o20v, o20w, xmas.

### Acceptance probes and oracle suites (the author's)

| File | Kind | What it pins | New expectation |
|---|---|---|---|
| `tests/probes/listening-next-acceptance.py` (run by o2 and o5 too) | Bi, B | `open_mix` finds the button "Mix"; Now's control set names "Mix"; rows found by "… options"; 6c-6l as above | Finds "Sound"; rows by meaning; revised 6c-6l |
| `listening-o2-acceptance.py`, `listening-o4-acceptance.py`, `listening-o12pr-acceptance.py`, `listening-uxq-s-acceptance.py` | Bi | Press or find "Mix" | "Sound" |
| `listening-o4-acceptance.py` | Bi | `dialog.pages['recordings']` | The Advanced page |
| `listening-o5-acceptance.py` | Bi, B | Focus ring and Tab reach "Mix"; Library by scope index 3; `more_scopes` 0 and 1 for Speakers and History; Range on the station page; Ctrl+2 "Listen" | "Sound"; scopes by name; More sources; Played; Fine-tune; Ctrl+2 "Music" |
| `listening-o3-acceptance.py` | Bi, B | Scopes by the labels "Your stations", "Live channels", "World radio"; `show_history`; the six mood rows and fallbacks on the page | Stations; More sources; Played; Fine-tune |
| `listening-o6-acceptance.py` | B, Bi | 8k "each offers Stop"; scope keys `channels`, `youtube` in `scope_list` | No Stop; reached under More sources |
| `listening-o9-ux-acceptance.py` | B | L1 "titled by what plays", L2 `choose_scene`, L4 "Back to Listen", L15b, Q3 History in the scopes, H6 the Hyprland note in the Scene row | A room name of its own; no pill; "Back to Music"; Played; the note behind "more" |
| `listening-o10c-acceptance.py`, `listening-o11c-acceptance.py` | B | L3, L6, R1 | As in the table above |
| `listening-o10h-acceptance.py` | Bi | `mood_groups` on the station page | Under Fine-tune |
| `listening-o10l-acceptance.py` | B, Bi | G9 two targets; scope keys; N2 chip names | Three targets; new scopes |
| `listening-o10y-acceptance.py` | Bi | YouTube chosen through a scope key | Under More sources |
| `listening-o11s-acceptance.py` | Bi | Section names contain "listen" and "mix" | "music" and "sound" |
| `listening-o19h-acceptance.py` | B | "Back to Listen" marks the page; the "History" link; "From what I chose" | Played; "From what you chose" |
| `listening-uxq-l-acceptance.py` | Bi, B | Back button ends with "Listen"; the "World radio" chip marks Listen; the YouTube chip; History controls | "Music"; a scope that stays; More sources; Played |
| `listening-wp2-window-acceptance.py` | B, Bi | U3a, U3b "room named after what plays"; `mood_groups`; "Back to Listen" | A room name of its own; Fine-tune; "Back to Music" |
| `listening-o11m-acceptance.py`, `listening-million-acceptance.py`, `wp4-oracles.py`, `listening-sts-acceptance.py` | R | Prose | Word swap |
| `tests/test_listening_o10h_oracles.py` | R | Verdict strings "open Mix" | Word swap |
| `tests/test_listening_o19h_oracles.py` | B | "From what I chose" | "From what you chose" |

### Unit suites and evidence probes (the implementer's)

| File | Kind | What it pins | New expectation |
|---|---|---|---|
| `tests/test_listening_o9_ux.py:65-83` | B | An ad-hoc room is titled by its station; a room saved under a generic name is titled by what plays | A room has a name of its own; a generic saved name is replaced by a real room name, never by what plays |
| `tests/test_listening_next_model.py:75-91` | B | `now_text` names the room after its radio; the Mix summary | The room's own name; the Sound control's summary |
| `tests/test_listening_o10_control.py:179-237` | B | Pause and Stop side by side on a row; the menu holds Stop | One off/on control; no Stop |
| `tests/test_listening_uxq_l.py:522-530, 591-607` | Bi, B | `MORE_SCOPES`; the "remembered" scope, "All history", the history stack page | More sources; the Played page |
| `tests/test_listening_window_smoke.py:224-349` | Bi | `mood_groups` set directly on the station page | Under Fine-tune |
| `tests/test_listening_next_glance.py:132-140` | Bi | The History chip's model | Played's |
| `tests/test_listening_o11_control.py:57` | check | The Mix button's summary | The Sound control's summary |
| `tests/probes/listening-next-ui.py:176, 290`, `listening-session-ui.py:588-877` | Bi, B | "Mix" in Now's controls; Tab reaches "Mix"; scope indexes; Speakers, History, Range | "Sound"; scopes by name; More sources; Played; Fine-tune |
| `tests/probes/listening-listen-ui.py:379-566` | B, Bi | The six scopes by name and index; `press('History')`; the station page's rows | Four scopes and More sources; Played; Feel and Fine-tune |
| `tests/probes/listening-next-prefs.py:403-406, 598, 615` | B, Bi | Page titles end "Recordings", "About" | "Advanced", "About" |
| `tests/probes/listening-o9-ux.py:63-69` | B | 6b the pill is mapped; 6d "Back to Listen" | No pill; "Back to Music" |
| `tests/probes/listening-o10l-ux.py:69-167` | B, Bi | "Rooms \| Listen"; "Back to Mix"; scope by "Live channels" | Three targets; "Back to Sound"; More sources |
| `tests/probes/listening-o11s-ux.py:90-92` | B | Shortcut pages are General, Rooms, Now, Listen | The groups name Music and Sound |
| `tests/probes/listening-o11c-ui.py:89, 108`, `listening-o6-ui.py:546-551`, `listening-o6-timing.py:172-228`, `listening-o10y-ui.py`, `wp2w-ux-probe.py:83-97` | B, Bi | `row.halt`, `row.mute`, scope indexes, the YouTube scope key, a room named after its station | One off/on control; scopes by name; More sources; a room name of its own |

Also touched in spirit, and decided here: the ListenBrainz capability chip "History" in Preferences
(`test_listening_next_prefs.py:119`, o4 1f, o5 S17v) stays: it names what the service gives, not a place.
Ctrl+1, 2 and 3 stay Rooms, Music and Now (`o5.checks` S9a): the shortcuts are learned, and the switcher's order is
not theirs.

## Escalate when

- A criterion cannot be met without changing a phone, hosting or guest decision (D1-D3, D5, D6).
- A shipped criterion outside the tables above would have to fail (for example PHC's "Continue on phone" and the
  phone stream on Now, STS's unsaved runs and "no implicit save", the caption criteria, UXQ-S's pending and failure
  cards).
- A seam under "What the oracles bind" has to change, or a check reads the window in a way a sound design cannot
  satisfy.
- Turning a layer off cannot resume library music where it was.
- Music Assistant speakers cannot be offered under More sources.

## Not encoded

- The room name "as a whisper" in ambient mode, and the dissolve between rooms: a look, judged at review from the
  screenshots `amb-*-now-after-idle.png`.
- A purpose-matched room for a music-first start, and the purpose row (O-PURPOSE).
- Tab order and clipping at 360 px beyond the mini player (O-A11Y); the slim room bar on Rooms and Music (the
  review's structure; the switcher's Now is what criterion 1 requires).
- Play on, and the phone page's art (O-SCREENS, O-ROOM-PHONE, PHC-2).
- Preferences' Connections split, and About's version (O-ON).
- "Save as station" on saved items and station deletion (STS).
- Rooms saved as "Your listening room" by an earlier version: criterion 5 states it; the probe has no such fixture.
- A playlist or album as finite music: the probe plays one track.

## Open questions, with the author's recommendation

1. **Per-layer pause.** O10C L1-L5 gave each layer a visible pause and a visible stop. Criterion 13 folds them into
   one off/on control per row. Recommendation: accept; the keyboard keeps M and A (o11c M1, M3), and "off" resumes
   where it can.
2. **Speakers before Play on exists.** Recommendation: under More sources now (criterion 11, M4); O-SCREENS moves it.
3. **"From what I chose".** O19H named the shelf in the first person. Recommendation: "From what you chose"
   (criterion 15), with buttons keeping the listener's voice.
4. **Who makes the Bi and R edits to the author's probes.** Recommendation: the implementer may propose them as a
   separate commit that changes no expectation; the author reviews and lands them with the B revisions.

## Acceptance revisions

- 2026-12-15: first version. Sharpened from the review's drafts: O-AMB A1 into criteria 1 and 2 (the no-room case);
  A2 into 7 (what stops ambient mode, and the way back); A3 into 3-6 (the session's name, the scene, joining a room
  that is on); A4 into 8 and 9 (an unanswered end); A5 into 10 (both kinds of room, measured against the still).
  O-CALM A1-A5 into 11-15, with the row limit of four controls and the rule for caveats; A6 into 17, kept a metric.
  Added 16 (vocabulary, from D4) and 18 (a guard). Oracles run on main `74ac876`: 23 of 69 pass.
- 2026-12-17 (acceptance author, revising the shipped oracles on `test/amb` against feat/amb 6e54033): the table
  above gains rows the independent review found missing (review2 O1, O2): o12pr P1b-R2 and P1c, o3 4aa and
  5-paging (binding under Fine-tune), o4 3h (wait out the 700 ms fade). Strengthened (O3): next 6l-b requires a
  layer stored muted to be audible once its off/on control is turned on; it fails until the implementation clears
  a stored mute (review2 S1). o10h's fixture becomes a library station, since a radio station's page never shows the
  mood rows (also on main). o6 1l now times every selection it names, the mood choice included. Not revised, as
  implementation findings: o10c N10 and o11c R1/R2 (review2 B1), o14l (B2). Each revision is recorded in place in the
  expected list or probe, with the original quoted.
- 2026-12-17 (acceptance author, on the implementer's case `amb-2026-12/impl/o14l-case.md`): o14l Z becomes Z-R1 for
  the lit rooms. Criterion 7 fades Now's chips and music line too, and they cover midnight-library's and
  blue-hour-snow's light zones, so each capture mixed two looks. Z-R1 keeps Z's oracle and limits over frames with
  every faded part of Now at rest (as L2c-R1 did for the controls), with at least 20 such frames per capture; the
  original's numbers are still logged.
