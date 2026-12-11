# STS: Station starts (a new station is browse-first)

Status: acceptance written (2026-12-11, branch `test/sts`), implementation not started.
Owner of this document and of its oracles: the independent acceptance author. Implementers own the design; they do
not edit the criteria, the oracle suite, the probe or its expected list. Disagreement with a criterion or a seam goes
to the acceptance author (see "Escalation"), never into a workaround.

## Source

- Operator requirement, approved 2026-12-11: making a station from the Jellyfin library forces the listener to have a
  track or album in mind and search for it. New station must instead open on shelves to pick a starting point without
  typing: the listener's playlists, AudioMuse mixes, what they have been playing, a genre or an artist. Search stays
  as a fallback. Not-connected, empty and failing shelves say so in words. The station plays from that seed through
  the existing station engine, keeps the moods, and the existing seed kinds keep working.
- Operator report, 2026-12-11: the operator could not find a way to delete a station. Deleting exists only behind a
  row's "More actions" menu and on the station page, which is itself reached through that menu.
- Operator direction, 2026-12-11: the product is a holistic ambiance, not a library or playback interface. Starting a
  station is a few evocative choices (mood-led, with artwork, little typing), fewer and richer rather than exhaustive;
  the station looks and feels part of the room (art, names) in the dialog and on Now. The scope must not grow into a
  library browser.
- UX review 2026-12-11 (`/projects/dev/_artifacts/listening-room/ux-review-2026-12-11/review.md`, section 5 "O-SS",
  findings B2, B4, D1, E3, FL-1, flows F2 and F3). What was adopted is listed under "UX review adoption".

The state of main (`fe4ec97`, 2.14.0 with fixes): New station opens on "Stream link"; the library is reached only by
Search > Library with typed text; a station from one song plays the song and stops ("Keep adding similar tracks
(AudioMuse)" is an unchecked box); a playlist or album station stops after its last track ("Station queue
exhausted"); a Jellyfin genre or artist cannot be a station source (`station_engine._source` accepts only Audio,
Playlist and MusicAlbum); Delete is in a station row's "More actions" menu and Rename only on the station page.

## Words

- **Shelf**: a group in the New station dialog with a visible heading that names it, holding a few choices.
- **Choice**: something on a shelf the listener presses to make it the station's start.
- **Seed**: the library item (playlist, mix, genre, artist, album, track, or the plays it was built from) a station
  starts from.
- **Told / says**: text visible in a window on screen, where the listener is looking. stderr or a hidden window tells
  nobody. "In words" means a sentence of at least three words.
- **AudioMuse mix**: a Jellyfin playlist AudioMuse-AI made. AudioMuse 0.8.8 names them `NAME_automatic`,
  `NAME_automatic (N)` (clustering, split into chunks) and `NAME_instant` (made from its UI or chat). See "API facts".
- **Running station**: a station that has more than the current track to play.

## Criteria

Each criterion states what the listener sees or hears. Accepted alternatives are named; nothing else is.

### Browse-first

1. **New station opens on shelves.** Opening New station shows, without typing and without pressing anything, these
   shelves: (a) "Your playlists", (b) AudioMuse mixes, (c) from what you've been playing, (d) a genre, (e) an artist
   ((d) and (e) may be one shelf). Within 3 s of opening each shelf shows its choices or says why it has none (see 7-9).
   It does not open on "Stream link" (no link field is shown on opening), and no search field is shown or focused on
   opening. The mood choices (Energy and the others) are offered in the same dialog, beside the shelves.
2. **Search stays as a fallback.** A Search control is in the dialog; Library search finds a track and a station
   made from it plays. Pasted links, built-in radio, radio search, live channels and YouTube still make stations.
3. **Your playlists** offers the listener's own Jellyfin playlists and no AudioMuse mix. Playlists whose names merely
   resemble AudioMuse's (`automatic for the people`, `Road trip instant`, `My_automatic_backup`) are the listener's.
4. **AudioMuse mixes** is its own shelf, labelled as AudioMuse's (its heading says AudioMuse). It offers the AudioMuse
   mixes found in the library and none of the listener's own playlists. Mix names are shown without AudioMuse's
   technical endings (`Chill Evening`, `Chill Evening (2)`, `Late Night Drive`), and a station made from one is named
   that way.
5. **From what you've been playing** offers at least one start built from the local play history (2.14.0
   `play_history`: plays the listener chose, and recent plays). The station it makes plays only tracks that were
   played, tracks by their artists, their Jellyfin Instant Mix, or tracks AudioMuse 0.8.8's `similar_tracks` returns
   for them. Plays of radio, YouTube or Twitch in the history do not break it. It works without AudioMuse.
6. **A genre or an artist** offers genres and artists of the library. A station from one plays Jellyfin's Instant
   Mix of it (a running mix, not a fixed list), and Jellyfin was asked for that mix.

### Never silent

7. **Not connected.** Without Jellyfin, every shelf says where to connect it (mentions Jellyfin and Preferences or
   Connections). Without AudioMuse, its shelf either still offers the mixes found in Jellyfin or says where to connect
   AudioMuse; either way they never move to "Your playlists". A station from what was played still works.
8. **Empty.** In an empty library with no history, each shelf says what is missing (a sentence with "no", "none",
   "nothing", "yet" or "empty", naming playlists, mixes, plays, genres or artists) and does not call it a failure.
   A playlist with no playable track and a genre with no tracks are either not offered, or choosing or starting them
   says in words that they cannot play, and nothing plays.
9. **Failures in words.** When Jellyfin answers HTTP 500, an invalid answer, or cannot be reached, each Jellyfin shelf
   says so in words (could not, failed, error, unreachable, try again, ...) and does not call the library empty. With
   AudioMuse unreachable the shelves still show within 3 s, the AudioMuse shelf offers the Jellyfin mixes or says
   AudioMuse could not be reached, and a station from what was played still plays. A station start that fails (an
   Instant Mix answered with 500, garbage or HTML; a genre without tracks) is refused in words, never silently.
10. **Cancel while loading.** While shelves load (Jellyfin answering in 3 s) the dialog shows that they are loading.
    Cancel closes it at once; no request goes to Jellyfin from 0.6 s after; nothing from the shelves and no error
    appears afterwards; no station is created. Opening New station again shows the shelves. A station start that the
    listener leaves while its Instant Mix loads plays nothing later and makes no further request.

### Ambiance, not a library browser

11. **Few, rich choices.** Each shelf offers 1 to 12 choices at a time, also with 1551 playlists, 815 artists and 306
    genres; it is not a listing. The choices are shown with artwork (a picture, an image drawn from art, a drawn
    tile, or a tile styled as art). With the huge library the playlists shelf shows within 5 s and the window never
    stalls for more than 1 s while shelves load. A 5000-track playlist and a 5000-track genre start within 6 s.
12. **Names.** Names with markup characters (`<b>Bold</b> & <i>loud</i> "quoted"`, `Sigur Rós & <Friends>`) are shown
    as written where shown, never parsed or blanked. A 350-character name does not widen the dialog past the window.
    A station is named as the listener saw the choice (no ids, no technical endings), and Now shows it by that name.
13. **Plays from its seed.** A station made from any shelf, with a mood chosen in the dialog, is saved with that mood,
    plays within 6 s, starts with a track of its seed (playlist, mix) or its Instant Mix (genre, artist), and is a
    running station.

### Managing and continuing stations

14. **Managing stations is discoverable where stations are listed** (Listen > Your stations today). Delete and Rename
    for a station are findable without opening a "More actions" menu: a visible control on the list, or one press on
    the station itself (or on a Manage/Edit control) that shows them. Every station card also has a menu holding
    Delete and Rename (review A4). Delete asks first (nothing changes until the listener confirms); afterwards the
    station is gone and the listener is told: Undo, or a message saying it was deleted. Undo, when offered, puts the
    station back as it was. Rename takes a new name and the station is saved under it. Naming and placement are the
    implementer's.
15. **No station ends after its seed** (review A1, FL-1, E3). A station seeded from a song, album or playlist goes on
    after its own tracks, by default, with related music: AudioMuse's similar tracks when AudioMuse is ready, Jellyfin's
    Instant Mix of the seed otherwise. A station from one song is a running station. No opt-in "keep adding similar
    tracks" option is left off for the listener to find. Repeating the seed is not continuing.
16. **Create also starts the station** (review A3): after Create station the new station plays without another press.
17. **Library pages offer "Start a station"** (review A2): Listen > Library shows a "Start a station" control (words
    "start a station" or "station from") beside an album, without opening a menu, and it starts a station from that
    album within 6 s.
18. **No "Save as station" on a saved station** (review A5): while a saved station plays, neither Now nor Listen nor
    its card's menu offers "Save as station".
19. **Nothing leaves that should not.** Every Jellyfin request carries the MediaBrowser Authorization header and no
    token in the URL. AudioMuse is never sent the Jellyfin token, is asked only routes 0.8.8 has, and is never asked to
    change anything (no playlist creation, no clustering, no analysis).

## Author-set limits

3 s for the shelves (5 s with the huge library); 6 s for a station to play; 3 s for a message; 1 s for the longest
window stall while shelves load; 0.6 s after Cancel for the last Jellyfin request; 12 choices per shelf at a time.

## Source bindings (what the oracles need, and nothing more)

- **A genre or an artist is a station source in the shape the other library references have**:
  `{'provider': 'jellyfin', 'id': <the Jellyfin item Id>, 'type': 'MusicGenre' | 'MusicArtist', 'name': <its Name>}`
  (`type` is Jellyfin's own BaseItemKind, as `online_services._jf_item` already keeps for Audio, Playlist and
  MusicAlbum). `next_station.new_station(name, reference, moods)` takes it, `station.save` keeps it (and it survives
  a restart), `station.start` plays the item's Instant Mix. Why: saved stations are durable data that the session
  plays; the oracle suite judges the engine without the dialog only if it can build such a station. If the
  implementer wants another representation (for example a generation kind), raise it with the acceptance author first;
  the binding will be revised, not worked around.
- **Existing labels the probe presses**: "New station", "Create station", "Search", "Library" and "Your stations"
  (Listen's chip), the mood choice "Calm". These are today's words; renaming one is an escalation, not a failure to
  hide.
- **Session commands the probe and oracles use**: `station.save`, `station.start`, `station.list`, `inspect` (its
  `station.current`, `upcoming`, `recent`, `definition`, `errors`), `layer` with `{'layer': 'music', 'action':
  'next'}`, `music`, `leave`, `history.list`. All exist on main.
- **The reading rules** of the probe (its docstring): shelf headings are labels matching the shelf's words; a choice is
  a button, an activatable list row or flow-box child, or the one start button in its row. A layout the probe cannot
  read but that meets the criteria (for example tabs) is an escalation.

Everything else (widgets, layout, wording, how history resolves to library tracks, how mixes are recognised, whether a
library "Start a station" saves or asks, how continuation is represented) is the implementer's.

## API facts verified

- **Jellyfin** (`jellyfin/jellyfin` tags v12.4, the version the JQC fake models, and v10.10.7, read 2026-12-11 from
  `Jellyfin.Api/Controllers/InstantMixController.cs` and `Emby.Server.Implementations/Library/MusicManager.cs`):
  `GET /Items/{itemId}/InstantMix`, `/Songs/{itemId}/InstantMix`, `/Albums/{itemId}/InstantMix`,
  `/Playlists/{itemId}/InstantMix`, `/Artists/{itemId}/InstantMix` (itemId a GUID; 404 for an unknown item), and the
  obsolete but present `/MusicGenres/{name}/InstantMix`, `/MusicGenres/InstantMix?id=`, `/Artists/InstantMix?id=`.
  Query: `userId`, `limit`, `fields`, `enableImages`, `enableUserData`, `imageTypeLimit`, `enableImageTypes`. Answer:
  `QueryResult<BaseItemDto>` (`Items`, `TotalRecordCount`, `StartIndex`). The mix is the audio of the item's genres,
  at most 200, in random order (MusicManager `Limit = 200`, `ItemSortBy.Random`). Listings: `GET /Genres` (current),
  `/MusicGenres` (obsolete), `/Artists` and `/Artists/AlbumArtists` (obsolete in 12.4, "use GetPersons", still served),
  `/Items?IncludeItemTypes=MusicGenre|MusicArtist|Playlist`, `/Playlists/{id}/Items`.
- **AudioMuse-AI v0.8.8** (`NeptuneHub/AudioMuse-AI`, tag v0.8.8, commit `2aa55b5c`): clustering names its Jellyfin
  playlists `f"{final_name}_automatic"` and, when chunked, `"<that> (N)"` (`tasks/clustering.py`); and deletes every
  playlist ending in `_automatic` before a new run (`tasks/mediaserver.py delete_automatic_playlists`). Playlists made
  from its UI and chat are `f"{name}_instant"` (`tasks/mediaserver_jellyfin.py create_instant_playlist`).
  `docs/ALGORITHM.md` says the same. Read routes useful here: `GET /api/similar_tracks?item_id=|title=&artist=&n=`
  answers a bare list of `{item_id, title, author, album, distance}` (404 with `{"error"}` for an unanalysed track);
  `GET /api/playlists` answers the clustering playlists by name; `GET /api/config` (the app's health check).
  `GET /api/sonic_fingerprint/generate` exists but builds from the media server's top-played songs with Jellyfin user
  credentials passed to AudioMuse, so it is not local history and would hand AudioMuse a token: criterion 19 excludes
  sending it the token. There is no `/api/health`. The fake answers 404 for any route 0.8.8 lacks and records it.

## UX review adoption

Adopted (review section 5, O-SS): A1 no station ends after its seed (criterion 15); A2 "Start a station" visible on
library pages (17); A3 Create also starts it (16); A4 every station card has a menu with Delete and Rename (14);
A5 no "Save as station" on a saved station (18); New station does not open on "Stream link" (1); F3's shelves (1-6).

Left out, with reasons:
- A6, music with no room lands in a purpose-matched room: the coordinator put it in a later ambiance outcome; it is
  not trivial (room choice by purpose and time of day is a design of its own).
- A4's "Delete in a header menu on the station page": placement is the implementer's; criterion 14 judges
  discoverability where stations are listed.
- A5's "no settings change saves implicitly" and F3's "Not saved" tag for unsaved runs: only the "Save as station"
  part is encoded (V1). An implicit-save oracle needs a defined "unsaved run" first; see "Decisions".
- F3's "Play on…" (phone): outcome O-PC. The glossary renames (IA-2): not this outcome.

## Escalation

Raise with the acceptance author (through the coordinator), do not work around:
- a source binding or a pressed label above that the design wants to change;
- a shelf layout the probe cannot read (tabs, a carousel the probe cannot reach) that meets the criteria;
- a Jellyfin or AudioMuse behaviour the fakes get wrong (with the source line that shows it);
- the operator decisions below, if the implementation needs one settled before they are.

## Decisions for the operator

1. **What "liked" means for "From what you've been playing".** 2.14.0 has no "liked" mark on plays. It has the
   `chosen` mark (the listener named the item; taste "From what I chose") and per-station "More like this" artists.
   Options: (A) chosen plays plus "More like this" artists; no new data (recommended); (B) add a "liked" mark to plays
   (a history schema change, and a control to set it); (C) Jellyfin favourites (`UserData.IsFavorite`), a different
   source. Criterion 5 accepts any of them; "liked" is not encoded until this is decided.
2. **Plays recorded by 2.14.0.** They hold the name, the artist and a hash of the Jellyfin id, not the id. A history
   shelf can match them to library tracks by name and artist and confirm the hash, or count only plays recorded after
   the upgrade. The probe records its plays through the running session, so either passes; recommended: match old
   plays, so the shelf is not empty on the first day.
3. **AudioMuse mixes without AudioMuse connected.** Criterion 7 accepts showing them (they are Jellyfin playlists) or
   pointing to AudioMuse's connection. Recommended: show them.
4. **"Start a station" from a library page: saved or not.** Review F3 suggests an unsaved run with a "Not saved" tag
   and an explicit Save. Criterion 17 judges only that it starts. Recommended: start an unsaved run, and encode
   "no implicit saves" once that is decided.

## Acceptance

- Oracle suite: `tests/test_listening_sts_oracles.py` (criteria 2, 6, 8, 9, 10, 11, 13, 15, 19 at the session, with
  the fakes and the fixture library the probe also uses). Run: `scripts/listening-dev.sh test test_listening_sts_oracles`.
- Window probe: `tests/probes/listening-sts-acceptance.py`, manifest name `sts`, target `tests/probes/expected/sts.checks`.
  Run: `scripts/listening-dev.sh acceptance OUTDIR sts` (17 scenarios, each in its own process; about 6 minutes).
  Screenshots `sts-shelves.png` and `sts-now-F*.png` are written for the reviewer's look at art and names.

| Criterion | Probe checks | Oracles |
|---|---|---|
| 1 | B1 (five shelves), B2, B3, B6, B7 | |
| 2 | B4, G1, G2, G3 | StillWorks.test_the_existing_seed_kinds_still_make_stations |
| 3 | S1a, S1b, A2 | Oracle.test_the_audiomuse_naming_rule_is_audiomuse_0_8_8s |
| 4 | S2a-S2d, F2-e | |
| 5 | S3a, F5-a..d, A3, D3 | |
| 6 | S4a, S4b, F3, F4 (-g Instant Mix asked) | InstantMix (genre, artist, restart) |
| 7 | N1 (five shelves), A1, A3 | |
| 8 | E1 (five shelves), Z1, Z2 | StillWorks nothing playable; InstantMix genre without tracks |
| 9 | J1, J2, D1, D2, D3 | InstantMix.test_jellyfin_failing_during_a_mix_is_told_in_words |
| 10 | X1-X6 | InstantMix.test_leaving_while_the_mix_loads_plays_nothing_later |
| 11 | B5, R1 (five shelves each), H1, H2, H3 | huge playlist (guard), huge genre |
| 12 | M1, M3, F*-e, F*-f | |
| 13 | F1-F4 a-d | StillWorks playlist, album, moods; InstantMix moods |
| 14 | K1-K7 | |
| 15 | A1 (dialog) | Continues (playlist, album, song with and without AudioMuse) |
| 16 | F1-h .. F4-h | |
| 17 | L1, L2 | |
| 18 | V1 | |
| 19 | W1, W2 | StillWorks.test_audiomuse_never_sees_the_jellyfin_token, InstantMix wire |

Guards that pass on main and must keep passing: the oracle class StillWorks, probe checks P1-P3 (premises), B3, B6,
G1-G3, B4 (search fallback), M1, W1, W2 and the "C ..." checks.

## Not encoded

- "Liked" plays (decision 1) and old-format plays (decision 2) as separate checks.
- Art on Now beyond the station's name: the room's own scene is always a picture there, so a picture proves nothing;
  the reviewer looks at `sts-now-F*.png`.
- Mood-led shelves beyond "the moods are beside the shelves": whether a shelf is ordered or titled by mood is a
  design judgement for review, not an oracle.
- Implicit saves other than "Save as station" (decision 4).
- Keyboard-only operation and the screen reader's reading of shelves.
- A real Jellyfin or AudioMuse server: the integration owner's live check.

## Acceptance revisions

None yet. Revisions are recorded here with their date, source and the original failure; criteria are strengthened,
never weakened.
