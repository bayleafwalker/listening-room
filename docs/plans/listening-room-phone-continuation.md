# PHC: phone continuation that keeps playing and stays in view

Status: acceptance written (branch `test/phc`), implementation pending. Builds on O18S
(`docs/plans/listening-room-stations.md`); everything that plan's criteria say stays true unless a criterion here
says otherwise.

## Why

Operator reports, 2026-12-11:

1. A station started from a single song, handed to the phone with Now > "Continue on phone", played that one song on
   the phone and then nothing. Nothing in the app showed or controlled the phone stream afterwards.
2. After the station's playback finished on the desktop, "Continue on phone" was no longer offered at all.
3. A library song played from Listen (not a station) offered no way to continue on the phone.

Verified causes on main (`fe4ec97`):

- `desktop_link.handoff_body` sends the service the station's library sources, presenter and `end_policy` (default
  `stop`) and drops its `generation` (`{"kind": "audiomuse"}` is the New station option "Keep adding similar tracks
  (AudioMuse)", `station_engine.normalize`). The service refuses the key anyway (`mcp_service.Handler.handoff`: "a
  handoff station carries name, sources, presenter and end_policy only"), and `station_stream.Stream` plays only the
  tracks its sources list (`Library.tracks`), so a one-track station ends after that track: `_programme` stops it
  with "the station played its last track".
- The service already has Next and Stop for a station (`station_stream.Stream.skip`, `mcp_service.station_transport`)
  and the desktop token already starts and stops its own handoff (`POST`/`DELETE /desktop/handoff`), but the desktop
  token cannot read the handoff's state or press Next, and `next_phone.PhoneDialog` shows only the link and QR code.
- `next_window.NextWindow.render_now` shows the phone button only when `snapshot['station']` is set
  (`self.phone.set_visible(bool(snapshot.get('station')))`), so library music without a station never offers it, and
  neither does a room whose station has ended and left the snapshot.
  On the session double (the probe's scenario E), a station whose single track reaches its end (mpv's
  `eof_reached`, paused at the end as `--keep-open` leaves it) keeps `snapshot['station']`, so the button stays (E2
  passes on main); what the window says is "Music couldn’t start" with "Try again", which is wrong (E1 fails). The
  disappearance the operator saw was not reproduced there; E2 guards it.

## Operator direction (2026-12-11)

- A handed-off station never goes silent merely because its listed tracks ran out. Continuation is similar music:
  AudioMuse similar tracks first, Jellyfin Instant Mix as fallback. Whatever cannot continue is said, never silent.
  Only library audio leaves the machine (`station_engine.may_leave` stays the rule).
- While a phone stream runs, the desktop's Now page shows it and offers Next and Stop that act on the service, and
  says when it ends or cannot be reached. Minimal and calm: state in words plus Next and Stop, not a remote-player UI.
  The product is an ambiance setup, not a primary playback interface.
- Shared and cross-device: never assume one listener or one phone. Now says how many listen; Next and Stop say whom
  they affect.
- Whenever something plays, the phone control is there; for what cannot go it says why at the control. Prefer
  allowing over explaining (see Decision D3 for public radio).
- Use the existing desktop link and session patterns; do not widen token scopes silently.

Settled the same day (coordinator, following the operator's direction: phones always allowed, ambiance first,
cross-device and shared; the UX review `ux-review-2026-12-11` decisions D1-D3):

- **Public radio goes to the phone** as the station's own public stream address; nothing is relayed now.
- **A handoff is a move.** The desktop room's music pauses (its scene and ambience stay), with "Also keep playing
  here" and "Bring back here".
- **The link reaches the phone** by KDE Connect share to the paired phone, with the QR code as fallback, and opens a
  web player page with the room's picture and name (not a bare MP3), served by the service on the existing
  listener-token routes without widening scopes. That part is PHC-2 below: it adds a page, a share path and a
  pairing dependency, and PHC is already a service and a desktop change. Its criteria are written now.

## Decisions

Each gives its reason; "Escalate when" lists what reopens one.

- **D1. When a station continues.** A station continues with similar music when its `generation` is `audiomuse`,
  whatever its `end_policy`: "Keep adding similar tracks" is the explicit choice, and `end_policy` is a default the
  New station dialog never shows (`next_station.new_station` leaves it `stop`). A station whose generation is
  `collection` keeps O18S's meaning of `end_policy`: `repeat` repeats its listed tracks, `stop` ends after its last
  track with the reason in words. That is the one case that ends "merely because its tracks ran out", and it says so.
  Library music handed over without a station (criterion 14) is sent as `audiomuse`: it continues.
  **Superseded in part 2026-12-11** (coordinator decision on STS criterion 15; source: STS implementer escalation,
  `feat/sts` 88ba605): no station ends after its seed. A collection station of a song, an album or a playlist goes
  on with related music on the desktop (`station_engine.goes_on`), so its handoff is continuing (`audiomuse`) too,
  whatever its `end_policy`. A station the desktop does not continue (a genre or an artist: an Instant Mix already)
  goes as `collection`, and on the service a `collection` stream with `stop` still ends after its last track in words
  (criterion 5, unchanged). OD1 is closed by this; option (a) ("PHC-1(a)") no longer applies to those stations.
- **D2. Where an ended station resumes on the phone.** The offer stays while that station is the room's last music
  (until another room, station or music starts, or the room is left); there is no timer. A generated station resumes
  after its last aired track with its continuation: the request names that track with a position at or past its
  end, which O18S's contract already reads as "start the next track". A collection station that ended (Stop) starts
  again from its first listed track: the listener asked for it, and an immediate end would be silent.
- **D3. Public radio (settled 2026-12-11).** The control is present while radio plays; pressing it shows the radio's
  own public stream address (as text and QR code), which the phone opens directly: no service request, no token, no
  relay, so the stations plan's Decision 4 is untouched. Only for a source that `hub.valid_url` accepts, that is not
  a private favorite (`hub.private_favorite`) and that carries no credential in its query. A YouTube, Twitch,
  private or credential-bearing source never leaves; the control says why in words before anything is attempted.
  The probe holds this as one line (`RADIO_POLICY = 'link'`); `'explain'` would restore the earlier answer.
- **D6. A handoff is a move (settled 2026-12-11).** After a handoff the desktop's music pauses; the room, its scene
  and its ambience stay. "Also keep playing here" (in the dialog) keeps or resumes the desktop's music. "Bring back
  here" (on Now, while the phone stream is shown) ends the phone stream and plays its track here at the phone's
  position. This supersedes the stations plan's Decision 7 and O18S criterion 18's "the desktop's music keeps
  playing" (see Acceptance revisions).
- **D4. The desktop reads and controls only its own handoff, with its desktop token.** Two routes are added beside
  `POST` and `DELETE /desktop/handoff`: `GET /desktop/handoff` (the state) and `POST /desktop/handoff/next`. They act
  on `handoff-<session>` of the token's own session and nothing else. This is the authority the desktop token already
  has (it starts and stops that station); reading its state and skipping a track within it are not wider. No other
  station, no MCP tool and no listener token gains anything. The stations plan's interface contract and the MCP plan's
  token table must be updated to name the two routes (criterion 16); any other change of a token's reach escalates.
- **D5. The service's AudioMuse.** The service reads `AUDIOMUSE_URL` (and an optional `AUDIOMUSE_TOKEN`, sent as
  `Authorization: Bearer`) from its environment, as it reads `JELLYFIN_URL`. Without it the continuation uses Instant
  Mix only. AudioMuse is a hint: its ids air only after Jellyfin confirms them as `Audio` items of the library.

## Facts verified

- **AudioMuse-AI v0.8.8** (`github.com/NeptuneHub/AudioMuse-AI`, tag `v0.8.8`, `app_voyager.py`
  `get_similar_tracks_endpoint`): `GET /api/similar_tracks` with `item_id` (the media server's item id) or `title` and
  `artist`, and `n` (default 10), plus optional `eliminate_duplicates`, `mood_similarity`, `radius_similarity`. 200 is
  a JSON array of `{item_id, title, author, album, distance}`; 400 without an item; 404 `{"error": ...}` when the
  track is not in its index or nothing is similar; 503 or 500 `{"error": ...}` on its own failures. The route has no
  authentication of its own (`app.py` registers the blueprint with no `before_request`); a reverse proxy may add a
  bearer. The desktop already calls it (`online_services.audiomuse_similar`, `n=30`) and verifies ids through
  Jellyfin; it also accepts `{"results": [...]}`.
- **Jellyfin 10.10** (`github.com/jellyfin/jellyfin`, tag `v10.10.7`, `Jellyfin.Api/Controllers/InstantMixController.cs`,
  `Emby.Server.Implementations/Library/MusicManager.cs`): `GET /Songs/{itemId}/InstantMix`, `/Items/{itemId}/InstantMix`,
  `/Albums/{itemId}/InstantMix`, `/Playlists/{itemId}/InstantMix`, `/Artists/{itemId}/InstantMix`, with query
  `userId`, `limit`, `fields`, `enableImages`, `enableUserData`, `imageTypeLimit`, `enableImageTypes`; `[Authorize]`.
  The answer is `QueryResult<BaseItemDto>` `{Items, TotalRecordCount, StartIndex}`; 404 for an unknown item. For a
  song it is the song itself first, then up to 200 random audio items sharing its genres; a song with no genre gives
  the song alone. `limit` cuts the list.

## Acceptance criteria

Numbers in *italics* are bounds the author set; they are listed again in the oracle file's header.

### On the service

1. **A generated station continues.** A handed-off station with `generation: audiomuse` (a one-track station with
   `end_policy: stop` included, an album station included) goes on after its last listed track with similar tracks:
   the next track is on air within *3 s* of the last listed track's end, the stream stays open, and the change is
   as gapless as O18S criterion 9 (silence at most *1.0 s*, no stall over 3 s) when the last listed track lasts at
   least 24 s.
2. **AudioMuse first, asked as v0.8.8 answers.** With `AUDIOMUSE_URL` set, the service asks
   `GET /api/similar_tracks?item_id=<a track that aired>&n=<at most 100>` (with the bearer when `AUDIOMUSE_TOKEN` is
   set) and plays from its answer; Instant Mix is not asked while AudioMuse answers usable tracks.
3. **Only library audio.** An AudioMuse id airs only after the library confirmed it as an `Audio` item. Ids that
   are not in the library, are not audio (a video), or are not ids at all (a path, a URL, 300 characters, a number)
   are never fetched and never put in a request path. The seed AudioMuse gets is an aired track, never an album or
   playlist. Local-only sources stay skipped as in O18S.
4. **Instant Mix carries on.** When AudioMuse is not configured, cannot be reached, answers 404, 500, too slowly
   (given up within *10 s*), or with anything unusable (not JSON, an object without a list, more than 4 MiB, only
   hostile ids, an empty list), the service uses Jellyfin's Instant Mix of an aired track (`/Songs|Items/{id}/InstantMix`
   with `UserId` and a `Limit` of at most *200*, authenticated as every library request), skipping what already
   aired. A failed AudioMuse is said in the station status's `problems`, in words that name AudioMuse.
5. **What cannot continue ends in words.** A collection station with `end_policy: stop` ends after its last listed
   track and asks neither AudioMuse nor Instant Mix; its reason says it played its last track. A generated station
   whose sources find nothing new (AudioMuse finds nothing, Instant Mix has only the seed) ends within *30 s* of its
   last track's end with a reason that says similar music could not be found, and why. Either way the listeners'
   streams end within *5 s*; the station never airs silence instead of ending.
6. **No repeats.** No track airs twice within *40* aired tracks (`REPEAT_WINDOW`, as `station_engine.MAX_RECENT`),
   the seed and the listed tracks included. A station that has nothing left that is new ends as criterion 5 says.
   A collection station with `end_policy: repeat` keeps repeating its listed tracks, as before.
7. **Stopping wins over a continuation in flight.** When the handoff is stopped (`DELETE /desktop/handoff`) while
   the continuation is being fetched, the streams end within 5 s, a late AudioMuse answer fetches and airs nothing
   (no audio request after the stop), and the state says it stopped. When the link's token is revoked meanwhile, its
   streams end within 5 s and the link stays refused after the continuation arrives.
8. **Next is safe.** `POST /desktop/handoff/next` answers 200 and the next track is on air within *8 s* (after the
   continuation's sources answered). Ten presses within 2 s leave the station on air with its stream open, cause at
   most 13 AudioMuse requests and 13 audio fetches, and repeat no track. Next while the continuation is still being
   fetched keeps the station on air (the state stays available, bytes keep flowing) and plays the continuation when
   it arrives.
9. **The state, for the desktop.** `GET /desktop/handoff` answers 200 `{"station": "handoff-<session>",
   "available": true, "status": {...}}` while the handoff is on air, with O18S's station status keys (`station` its
   name, `title`, `artist`, `item`, `position`, `listeners`, `playing`, `problems`); `listeners` counts every open
   stream of both variants (two listeners read 2 within *3 s*). After it ended it answers `{"station",
   "available": false, "reason"}`, the reason in words, until the next handoff. Before any handoff it answers 200
   with `available: false` and a reason, or 404 with `{"error"}` in words.
10. **Shared, not one phone.** Several listeners on one handoff (both variants, or the same link on two phones)
    are one programme; the state counts each of them, and Next and Stop act for all of them. Nothing assumes a single
    listener (the oracle opens two; criterion 18 shows the count on the desktop).
11. **Only its own desktop token.** Both routes refuse with 401 no token, a listener token (the handoff link's own
    included), a client token (even one whose target is `station:handoff-<session>`), and a desktop token in the
    query string. Another session's desktop token sees no handoff of this session and its Next changes nothing here.
    No answer or log line carries a token (the AudioMuse bearer included).
12. **An ended station resumes on the phone (service side).** A handoff of a generated one-track station naming its
    track at a position past its end starts with a similar track, not the same one, and `starts` says which.
13. **What O18S does stays.** A handoff without `generation` starts as before (collection); a station key other
    than `generation` that O18S refuses is still refused; local-only sources are skipped and listed; the O18S
    oracles and probe pass (except the checks this plan supersedes, listed in Acceptance revisions).

### On the desktop

14. **Library music without a station continues on the phone.** While a library track, album or playlist plays
    without a station (started from Listen), Now offers "Continue on phone". The request is a station of what plays
    (the album or playlist, or the track itself) with `generation: {"kind": "audiomuse"}`, the playing item and its
    position (within *3 s*); nothing that may not leave is named. No station is saved on the desktop unless the
    listener chooses to.
15. **The control is always there while something plays.** For public radio it gives the radio's own public stream
    address as the phone's link (D3; never a service link, never a token), and the service is told nothing about
    the radio. For YouTube, Twitch or a private source it says in words, at the control and naming the kind of source,
    why it stays on this machine, before anything is attempted: no request reaches the service.
16. **Documented.** README and `CHANGELOG [Unreleased]` describe continuation (AudioMuse, then Instant Mix, then a
    stated end), the Now controls, `AUDIOMUSE_URL`/`AUDIOMUSE_TOKEN` on the service; the stations plan's interface
    contract and the MCP plan's token table name `GET /desktop/handoff` and `POST /desktop/handoff/next` (D4).
17. **The request carries the generation.** "Continue on phone" on a station sends its `generation`
    (`{"kind": "audiomuse"}` for an AudioMuse station).
18. **Now shows the phone stream, calmly.** After a handoff, with the dialog closed, Now shows within *6 s*: the
    station's name, the track the service reports, that it plays on the phone and how many listen (the service's
    `listeners`; 2 shows as 2). It follows a change of track or listeners within 6 s. It offers Next and Stop (label
    or tooltip mentions "phone"); with more than one listening they say they act for everyone listening (a
    confirmation is allowed then). Next sends one `POST /desktop/handoff/next` per press (five presses, at most five
    requests); Stop sends one `DELETE /desktop/handoff`. Now's words include "Playing on phone". When the service says
    the handoff ended, Now says so and why in words and offers no Next; after Stop it says the phone stream stopped.
    When the service cannot be reached, Now says so in words within *12 s*. Every request carries the desktop token
    in its header, none in its URL; the window uses no route but the four handoff routes. Next and Stop on the phone
    stream change nothing on the desktop, and the room (its scene and ambience) is never left or replaced.
19. **An ended station is not a dead end.** A one-song station goes on after its song with related music (Now does
    not say it ended), and "Continue on phone" hands it off as continuing from the playing item and position (within
    3 s). When a station truly ends on the desktop (a song station for which nothing related is found, a generated
    station whose similar tracks are used up, a genre station the desktop does not continue), Now says in words that
    it ended and why (not "Station queue exhausted"), and "Continue on phone" is still offered. Pressing it resumes
    as D2 says: a continuing station after its last track (that track, at a position within 3 s of its end or
    beyond) with `audiomuse`, never that song again from its start; a station handed off as `collection` from its
    start (no item, or its first track at 3 s or less).

20. **A handoff is a move.** Within *3 s* of the handoff the desktop's music is paused and the room is still on
    (no leave, stop or new start). The dialog offers "Also keep playing here"; choosing it has the desktop's music
    playing within 3 s.
21. **Bring back here.** While Now shows the phone stream it offers "Bring back here". Pressing it sends one
    `DELETE /desktop/handoff` and plays the phone's current track here (the service's `status.item`) at its
    position (`status.position`, within *3 s*, plus the time since), within *6 s*.

## PHC-2: the phone opens a page, by KDE Connect or QR (criteria written now, built after PHC)

Split from PHC (settled decision 3). Depends on O-PH0 (pairing) for the KDE Connect path; the QR path does not.

P1. **A player page, not a bare MP3.** The handoff's link opens a page on the service (on the stream routes'
    host, authorised by the same listener token, which grants nothing new) that shows the room's picture (its
    still; art may be published, O13W) and its name, the station and track now playing, an audio element on the
    `full` or `music` variant, and "Music only / with presenter". It plays in the phone browsers of O18S criterion
    19 without a plug-in. The bare MP3 links keep working for players.
P2. **Nothing private on the page.** The page carries no desktop or client token, no library URL, no local-only
    source and no file path; the listener token appears only where the stream needs it; a revoked token gets no
    page (401) within 5 s, as the streams.
P3. **KDE Connect share first, QR as fallback.** With a paired phone (KDE Connect, as `next_prefs` already knows),
    "Continue on phone" shares the page's link to that phone (`kdeconnect-cli --share`, no new pairing) and says so;
    with none, or when the share fails, it shows the QR code and the link as today, and says why it fell back.
P4. **Shared.** Several phones may open the page at once; each shows the listener count.

Not in PHC-2: carrying atmosphere and the presenter as separate layers (the whole-room outcome below).

## Review adoption (UX review 2026-12-11, outcome O-PC and section P8)

| Review item | In PHC | Why |
|---|---|---|
| A1 library music and public radio can go; YouTube/Twitch explained first | criteria 14, 15 | settled D1 |
| A2 "Playing on phone" with Next and Stop | criterion 18 | operator direction |
| A3 an ended station can still go | criterion 19 | operator report |
| A4 move by default, "Bring back here" | criteria 20, 21 | settled D2 |
| A5 the phone opens a page with the room's still | PHC-2 P1-P2 | settled D3; split for size |
| D3 KDE Connect share, QR fallback | PHC-2 P3 | settled D3; needs pairing |
| O-PH0 pairing in the app | not in PHC: a prerequisite outcome | it adds a pairing flow and a new approval on the service (an auth change); PHC uses `desktop-link.json`, as O18S |
| MD-3 one "Play on" picker | not in PHC | a window-wide change; PHC's controls must not preclude it |
| "Open on phone" deep link for YouTube/Twitch | not in PHC | criterion 15 explains instead; a later outcome may add the deep link |

## What the oracles bind

The implementer owns the design. The oracles need these fixed points:

- Service: the handoff body's `station.generation` (`{"kind": "collection"|"audiomuse"}`; absent means collection);
  `AUDIOMUSE_URL` and `AUDIOMUSE_TOKEN` in the service's environment; AudioMuse's and Jellyfin's routes as listed
  in "Facts verified"; `GET /desktop/handoff` and `POST /desktop/handoff/next` as criteria 8, 9 and 11 say (`/next`
  takes `{}` or no body); the status keys of criterion 9 (O18S's); `problems` for a failed AudioMuse.
- Desktop: `desktop_link.handoff_body(snapshot)` returns `(body, left)` as now, for a station snapshot and for a
  room snapshot with library music and no station (`room_session.Controller.snapshot()`); `None` for radio (the
  radio's own link, if D3 is chosen, is not a handoff). The window finds the service through `desktop-link.json`,
  as Play here does.
- Window, read by meaning: "Bring back here" is a mapped, sensitive button whose label or tooltip mentions
  "bring" and "back"; "Also keep playing here" is a mapped, sensitive control (check, toggle, switch, button or
  row) whose label, title or tooltip contains "keep playing here"; "Continue on phone" is a button whose label or tooltip is exactly that; the phone
  stream's Next and Stop are mapped, sensitive buttons whose label or tooltip mentions "phone" and "next" (or
  "skip"), and "phone" and "stop"; "Now shows X" means X is in a mapped label, title or subtitle; "in words" is at
  least three words that were not on screen before.

## Oracles

- `tests/test_listening_phc_oracles.py`: the real service on loopback with a fake Jellyfin 10.10 (Instant Mix, item
  lookups, audio; 401 without the MediaBrowser header) and a fake AudioMuse v0.8.8 (each failure mode), plus
  `handoff_body` against real controller snapshots (criteria 1-9, 11-14, 17). Run with
  `scripts/listening-dev.sh test test_listening_phc_oracles`. Class `Oracle` holds the fakes' and readers' self-tests;
  class `Unchanged` passes on main.
  On main `fe4ec97`: 7 pass (the self-tests, radio sends nothing, `Unchanged`), 23 fail, every one with
  `NOT IMPLEMENTED YET (PHC)`: the handoff refuses `generation` (HTTP 400 "a handoff station carries name, sources,
  presenter and end_policy only"), `handoff_body` drops the generation, and sends nothing for library music without
  a station. Before handing over, the author ran the suite against a throwaway reference stub (not committed: the
  two routes, `generation`, a continuation of AudioMuse then Instant Mix with library verification): all 30 passed.
  Deliberate violations each failed their checks: AudioMuse ids aired unverified (C3 twice and the garbage case),
  no repeat filtering (C6, C8), a continuation fetched 4 s late (C4's 3 s bound with no AudioMuse), and an audio
  fetch after a stop (C7).
- `tests/probes/listening-phc-acceptance.py`: the real window on a private Xvfb with a fake service (criteria 14,
  15, 17-21). PHC-2 has no oracle yet: its author writes one when PHC-2 starts. On main: 19 of 53 checks pass (premises and guards,
  listed in `expected/phc.checks`). The probe was not run against a reference window: the first implementation run
  is its first positive run, and a check that cannot pass for a harness reason is reported to the acceptance author
  (never adjusted by the implementer). Run with `scripts/listening-dev.sh acceptance OUTDIR phc`; the
  target is `tests/probes/expected/phc.checks`.

Author-set limits: `GAP_S` 1.0, `CHANGE_S` 3, `AUDIOMUSE_GIVE_UP_S` 10, `CONTINUE_LIMIT_S` 30, `END_S` 5, `STATUS_S` 3,
`REPEAT_WINDOW` 40, `SIMILAR_N` 100, `MIX_LIMIT` 200, `NEXT_S` 8 (service); `STATE_S` 6, `UNREACHABLE_S` 12,
`REQUEST_S` 3, `LINK_S` 5, `POSITION_S` 3 (window).

Not exercised: a real AudioMuse and a real Jellyfin (the integration owner's live check after deploy: hand a one-song
AudioMuse station to a phone and hear it continue for three tracks; stop AudioMuse and hear Instant Mix carry on);
the presenter during a continuation; the idle stop of a continuing station (O18S criterion 13 covers it); keyboard
and screen-reader use of the Now controls; the public-radio link (until OD2 is decided).

## Escalate when

- The continuation needs a token, a route or a scope not named in D4 or D5 (for example MCP tools for the desktop,
  or a listener token that can skip): stop and ask.
- AudioMuse or Jellyfin behave otherwise than "Facts verified" on the deployed versions (record the version and the
  answer).
- Any bound above cannot be met for a reason outside the implementation (say which, with measurements); bounds are
  not relaxed by the implementer.
- Making the desktop's own AudioMuse station continue past its 30 similar tracks looks necessary for criterion 19:
  that is a separate outcome.

## Operator decisions

OD2 (public radio) and the review's D2 and D3 were settled on 2026-12-11 (see Operator direction). Open:

- **OD1 (closed 2026-12-11, superseded by STS criterion 15).** Was: is a stored `stop` on a collection station
  explicit? (a) Yes: it ends after its last track and says so (recommended then). (b) No: it continues too. The
  coordinator's decision (STS 15: no station ends after its seed) takes (b) for song, album and playlist stations.
- **OD2 (settled, recorded).** Public radio: (a) its own public link, chosen; (b) a service relay, left for the
  whole-room outcome (needs the stations plan's Decision 4 reopened); (c) explain only, superseded.

## Future outcome, out of scope: the whole room on the phone, shared

A later outcome carries the whole room to phones: music plus atmosphere, the presenter's comments, and visuals,
for several people and devices at once. PHC must not preclude it:

- Variants stay named (`full`, `music`) and the desktop shows the service's `links` as given, so a third variant
  (for example a room mix with atmosphere) is an addition, not a change.
- The handoff body stays an object whose top level can grow (a future `room` or `layers` key beside `station`,
  `item`, `position`); the state answer stays keyed by `station` and `status` so a room's state can sit beside it.
- Listener counts and control are per stream, not per phone: several phones may join one handoff; per-person listener
  tokens (O18S `token add --listener`) remain the way to give someone their own revocable access; who may press Next
  or Stop is the desktop token's holder today, and a later policy may grant it to others explicitly.
- The Now controls stay a calm status line with two actions, so the room's visuals remain the subject of the window.

## Superseded drafts

Kept as written before the 2026-12-11 settlement, so the change is visible:

- PHC-1(a) (D1 and OD1 (a), superseded by STS criterion 15): "A station whose generation is `collection` keeps
  O18S's meaning of `end_policy`: ... `stop` ends after its last track with the reason in words." Criterion 19
  (draft): "When a station's last track ends on the desktop (a Stop collection station, ...) ... a Stop collection
  station from its start." The desktop now continues song, album and playlist stations; see the revision below.

- D3 (draft): "Until the operator chooses (OD2), pressing it may either show the radio's own public link ... or say
  in words why the radio stays here." Criterion 15 (draft) accepted either. Superseded by settled D1: the link.
- Criterion 18 (draft): "The room's own playback never changes: no session action stops, pauses or changes it."
  Superseded by settled D2 (criteria 20 and 21): the desktop's music pauses on a handoff.
- The UX review's optional drafts for a move and a player page were never in this plan's criteria; they became
  criteria 20-21 and PHC-2 directly.

## Acceptance revisions

- 2026-12-11, first issue, before any implementation. Includes the operator's additions relayed during writing:
  an ended station can be continued (criterion 19), library music without a station (criterion 14), the control is
  always present with words for what cannot go (criterion 15, which keeps O18S criterion 18's L1 "says why" for
  radio), calm minimal controls, and shared listening (criterion 18's "everyone listening").
- 2026-12-11, settled decisions D1-D3 (coordinator, from the operator's direction and the UX review), before any
  implementation: criterion 15 now requires public radio's own link; criteria 20 (move, "Also keep playing here")
  and 21 ("Bring back here") added; criterion 18 no longer requires the desktop to keep playing; PHC-2 written.
  O18S's probe checks H8 (the desktop keeps playing) and L1a-L1b (radio says why, no link) are superseded and marked
  as known failures in `tests/probes/expected/o18s.checks` with the reason; they pass on main and fail once PHC
  lands. The stations plan's Decision 7 and criterion 18 need the same revision in the implementation's docs
  (criterion 16).
- 2026-12-11, after the implementer's escalation on `feat/phc` 80230e8 (phc 53/53): the first settlement marked O18S
  L1a as superseded; its intent (explained in words, never silent) holds under D1, so it is a plain pass again in
  `expected/o18s.checks`, and the PHC probe gained check R2b (a sentence beside the radio's own link), a
  strengthening. L1b stays superseded. O18S H9 is read as covering the dialog's interval only; Now's later reads of
  `GET /desktop/handoff` are this plan's criterion 18 (G19 limits them to the handoff routes). Recorded in the
  stations plan's Revisions and beside H9 in its probe; no check was weakened.
- 2026-12-11, STS criterion 15 supersedes PHC-1(a) (coordinator decision; source: STS implementer escalation,
  `feat/sts` 88ba605). No station ends after its seed: a collection station of a song, an album or a playlist goes on
  with related music and is handed off as `audiomuse` from its playing item. Original failures on `feat/sts` 88ba605
  with the handoff following STS 15 (`handoff_body` using `goes_on` for songs too): probe E1 ("when One song ends,
  Now says it ended", Now showed the next track "Quiet study") and E3 ("resumes from its start", the request named
  track-2 at 7.7 s as AudioMuse); oracle `test_the_generation_goes_with_the_station` ("{'kind': 'audiomuse'} not
  found in ({'kind': 'collection'}, None)"). Re-aimed, not weakened: E now checks that a one-song station goes on
  and hands off its playing item and position; "ended in words", "still offered" and the resume rules run on
  stations that truly end: X (a song station for which nothing related is found; resumes after its last track),
  EG (unchanged) and GX (a genre station; restarts from its start). The oracle now requires song, album and
  playlist stations to go as `audiomuse` and a genre station as `collection`. The service side is unchanged:
  scenario `end stop` (a `collection` stream with `stop` ends after its last track) and the generated stations that
  end in words when nothing new is found stay as they were.
