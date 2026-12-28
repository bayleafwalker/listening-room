# Changelog

All notable changes are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Changed
- Night replaces all six offline sounds on speakers and headphones. Forest wind
  has rustling leaves and a quiet brook, the train has a steady wheel rhythm
  and café conversation sits farther back. Opening the window all the way
  restores the full frequency range. The [catalogue check](docs/runbooks/audio-review.md)
  flags abrupt peaks and loop problems.
- A saved MCP station of several tracks now plays all of them in order; the desktop played one of them per start.
  Update the desktop app before the MCP service: an older app refuses these stations.

### Fixed
- Stable Audio result retrieval accepts a documented HTTP 200 with the exact
  seed and valid audio when the promised finish-reason header is absent. The
  receipt records the observed missing header instead of asserting SUCCESS.
- The MCP tool `search_library` also finds music by artist name; it matched titles only.

### Security
- The MCP service bounds what `compose` may save: names of at most 300 characters, source links of at most 2048, at
  most 200 stations and 200 rooms, and 4 MiB for each of their files. Saved data over a limit still loads, lists and
  can be deleted.
- Source links with backslashes, spaces, control characters, user information or unusual host names are refused.
- Tool answers carry names and titles without control characters, bidirectional overrides or invisible tag
  characters, and the server's instructions say such text is data written by others.
- The public listener no longer offers `list_history` or `list_taste`.
- Public rate limits count an IPv6 address by its /64 and add `limits.failed_auth_total_per_minute` for all addresses
  together. A token accepted within the last hour is not refused because of other callers' bad tokens; it is still
  checked on every request.
- A request line and its headers are limited to 64 KiB, and the public listener to 128 connections at once.
- Log lines show unprintable characters escaped.

### Added
- Stations an assistant makes over MCP appear in the app by themselves, under Your stations, marked "From Claude" and
  "New", and a toast offers to open one. They stay on the service: the app keeps a copy to look at while the service
  cannot be reached, "Keep a copy" makes a station of your own, and Delete removes one online for every computer.
- A station that plays in order shows its tracks: what plays, played or was skipped, and a button to play from any of
  them. Its page also has Pause and Next while it is on.
- The service answers `GET /desktop/stations` and `DELETE /desktop/stations/ID` to a paired desktop, and tells it when
  its stations change. A chat still cannot play, change or delete anything.
- Hosted ambience authoring can plan focused trials for explicitly selected
  catalogue beds, with bounded long and short variant counts and durations.
- Stations that play in order. Library tracks, albums, playlists and YouTube videos play one after another as given;
  each is shown by its title and artist, and Next and "what's next" work.
- A track that cannot be played is skipped and named. After five in a row the station stops and says why.
- Add a link offers "Make a station" for a YouTube playlist: its videos, with their titles, in order.
- The MCP service saves a station of several tracks to play in order, takes an `artist` with a video, and answers
  `plays_in_order` and a `note` when some or all of a station plays only on the desktop.
- [Offline ambience intake](docs/runbooks/ambience-intake.md) registers downloaded
  web, DAW and MCP sound candidates with their original prompt, exact raw bytes
  and local comparison metrics for listening review.
- [Hosted ambience authoring](docs/runbooks/hosted-ambience.md) plans a capped,
  explicitly executed candidate batch for Stable Audio 3 and ElevenLabs SFX v3.
  Raw artifacts retain provider receipts and remain pending listening review.
  Local ambience comparison also reads MP3 files.
- [Local ambience comparison](docs/runbooks/audio-review.md) measures candidate
  audio against an authored bed, with duration, loudness, per-channel loop
  seams and a pending listening review.
- [Registered artwork](docs/runbooks/registered-artwork.md) for a cold hearth
  and shore ice, with pixel inspection and reversible pack selection.
- [Shared visual history](docs/runbooks/scene-room.md) with a local clock,
  branch corrections and offline checkpoints. Use `listening-pixel` for both
  workflows without changing the playing room.
- [Offline motion critic trial](experiments/lr_t08/README.md) with
  Pilvitelakka, Kuonapaja and Syvänne. Includes the fitted model, a
  method-blind viewer, local timing diagnostics and a replayable comparison.
- [Motion authoring](docs/runbooks/scene-authoring.md) in the scene editor
  and `listening-author`. Import an opaque painting, draw guides, fit a
  registered loop or review a model proposal. Compare and undo bounded
  repairs, archive a project and export a portable browser proof. Includes
  the Yösulku example and opt-in local vision adapter.
- [Nine studies](experiments/lr_t07/README.md), a reproducible offline
  comparison on Sadevuoro, Lasisyvyys and Varjokuu. Includes a bounded
  correction loop, a separate runway light experiment and a blind viewer.
- [History editing and local reviews](docs/runbooks/pixel-reviews.md).
  Follow a pixel back to its event, fork a branch, reshape a region and
  change the signal driving it. Replay a recorded review, restore any
  valid revision or export verified examples grouped by painting and decision.
- [World mode](docs/runbooks/pixel-scenes.md#compare-histories) in the scene
  editor. Compare two 16-minute histories in Talvisatama and Kipinäkoski.
  Scrub to a marker or adjust daylight, season and weather. Now plays the
  authored default. Inspect state and render individual instants or silent
  clips from the command line. The original loop remains available.
- [Scene editor…](docs/runbooks/pixel-scenes.md#edit-a-scene-in-listening-room)
  in the app menu. Edit Talvisatama or Kipinäkoski, open a scene folder or
  start from an indexed PNG. Preview changes as you draw, compare the same
  frame with the original and save a personal copy to *Mix → Scene* or
  export a portable folder. Playback continues throughout.
- Kipinäkoski, a summer waterfall and campfire under *Mix → Scene*.
  On wide windows the shade behind the controls recedes to the title
  when a pixel scene is idle and the text fits. The new offline
  [stroke tool](docs/runbooks/pixel-scenes.md#trace-a-waterfall-or-a-flame)
  converts traced ribbons into ordinary palette cycles.
- Talvisatama, an animated winter harbour under *Mix → Scene*, works with
  any source. The desktop draws snow, water and a shared beacon pulse from
  one indexed painting. Saved mixes retain the view and reduced motion
  shows the still. The [authoring tools](docs/runbooks/pixel-scenes.md)
  create and check scene packs, inspect masks and export silent proofs.
- Phone pairing in the app, and the phone opens a page (PH).
  - *Preferences > Phone and desktop > Play on your phone* pairs this desktop with the Listening Room service
    without a file written by hand: enter the service's address, press *Pair*, and a code is shown. Whoever runs
    the service approves it there with `listening-mcp pair approve CODE`; the desktop then keeps its token in a
    private file and says it is paired. *Unpair* revokes the token on the service and removes it here. *Cancel*
    (or closing Preferences) gives the code up on the service as well, and keeps nothing. A set-up written by hand
    is shown as such and keeps working; *Unpair* is offered only for a pairing made in the app, and removes only the
    files the app wrote.
  - On the service, `POST /desktop/pair` (no token; it grants nothing), `POST /desktop/pair/claim` (the token,
    once, after the approval), `POST /desktop/pair/cancel` (the code given up) and `DELETE /desktop/pair`, with the commands `pair list` and `pair approve`. No
    request over the network approves a pairing.
  - *Continue on phone* now opens a player page on the phone instead of a bare MP3 link: the room's name and
    still, the station, the track, how many listen, play and pause, and the choice between the presenter and
    music only. The page, its `state.json` and the still are served under the station's stream path to its
    listener token, which can read them and change nothing.
  - The link goes straight to a phone paired with KDE Connect when one is reachable (to the one you pick when
    several are); the QR code and the link stay as the fallback, and the dialog says which happened. Public
    radio's own address is shared the same way.
  - `listening-desktop-link`, started without `--service` and `--token-file`, now waits for a pairing and follows
    it when it changes, instead of exiting. A new pairing is used within a second or so, also while a refused
    token's retries are backing off.
- On 24 December, Jouluaatto's subtitle reads *Joulurauha at noon* until 12:00, and an open window changes it at
  noon without a restart.

### Changed
- A desktop that is not paired gets *Set up phone*, which opens Preferences where pairing is, in place of a
  sentence about options and files. A token the service no longer accepts leads to the same place.
- The KDE Connect room commands in Preferences sit under *Control rooms from your phone*, apart from pairing.

### Fixed
- Moving picture off and reduced motion still the weather on a slow renderer too. Where a frame took longer to
  paint than the frame interval, a moving scene kept the window from ever reading the session's answers, so the
  setting (and anything else the session said) did not arrive while the weather ran. Answers from the session and
  from workers now run before the window paints.
- A phone station no longer counts a track it could not fetch or decode as aired: the continuation starts from the
  last track that played, the no-repeat window still holds 40 aired tracks, and the failed track is left out of
  the similar music for the next 40 picks.
- The popped-out video window takes Ctrl+Shift+P from the one shortcut table instead of naming the key itself.
- The embedded-video suite waits for the window's player to announce itself before the session uses it; on a busy
  machine the start could take the standalone path and time out.

## [2.16.0] - 2026-12-15

### Added
- Phone continuation (PHC). A station handed to the phone keeps playing similar music instead of going silent when
  its listed tracks run out, and the desktop shows and controls the phone stream.
  - On the service, a station whose generation is *Keep adding similar tracks (AudioMuse)* (and library music
    handed over without a station) continues after its last listed track: AudioMuse-AI's similar tracks first
    (`AUDIOMUSE_URL`, with `AUDIOMUSE_TOKEN` sent as a bearer when set), each confirmed in the Jellyfin library as
    audio before it airs, then Jellyfin's Instant Mix when AudioMuse is not set, fails or finds nothing new. No
    track repeats within 40 aired tracks. When nothing new is found the station ends with a stated reason. A
    station that goes on here (from a song, an album or a playlist) is handed over as one that goes on there.
  - `GET /desktop/handoff` (the phone stream's state, with its listener count) and `POST /desktop/handoff/next`,
    for the desktop token's own handoff only.
  - On Now, *Continue on phone* is there whenever something plays. Library music started from Listen goes as a
    generated station of what plays (nothing is saved); public radio goes by its own public address (no service,
    no token); YouTube, Twitch and private streams say why they stay here.
  - A handoff is a move: the desktop's music pauses and the room stays; *Also keep playing here* keeps it playing.
    Now then says *Playing on phone* with the station, the track and how many listen, offers *Next* and *Stop*
    (for everyone listening) and *Bring back here*, and says in words when the stream ends or the service cannot
    be reached.
  - A station that played its last track on the desktop says it ended and why (no longer "Music couldn't start"),
    and *Continue on phone* resumes it there: one that goes on after its last track, a genre or artist station from
    its start.
- Seasonal rooms (XMAS). A room may now have a season: it is always known (saved rooms, scene import, lighting
  and its score work all year) but Rooms, Surprise me, the mini player and `listening-roomctl` offer it only on the
  local days of its window, and the open window notices midnight without a restart. Entering one out of season says
  when it returns; a room saved from it keeps playing all year. Phone commands never list seasonal rooms.
- **Advent window**, offered from the first Sunday of Advent to 6 January: a window seat by a stone stove on an
  Advent evening, December snow falling in the garden beyond the panes, the fire breathing and steam rising from a
  mug. The candles on the sill count the week: one in the first week of Advent, two in the second, three in the
  third and all four from the fourth Sunday to Epiphany. SomaFM Christmas Lounge plays (Jolly Ol' Soul is in Listen),
  over a low fireplace bed, with its own glass-lead score and arrival chime. Around the season's evenings,
  "Find me a room" proposes it.
- **Jouluaatto**, offered with Advent window and first on Rooms from 23 to 26 December: Christmas Eve from a
  Finnish farmhouse window, with a straw himmeli, a candle arch on the sill, the sauna lit by the frozen lake and
  its chimney smoking, candles on the far hillside and a sheaf of oats for the birds. Yle Klassinen plays until
  Christmas Eve and Yle Radio Suomi over the Christmas days (24-26 December), over a low fireplace bed, with a
  bell-and-choir score of its own. Yle Radio Suomi and Yle Vega are new in Listen.
- **Blue hour**, offered from 1 December to the end of February: a snowed-in village lane at kaamos blue hour,
  ice lanterns in the banks, chimney smoke rising straight up and the church lit beyond, with snow falling over
  the lane and the sky. 181.FM Christmas Soundtracks plays until Epiphany and Yle Klassinen after it, when it
  stays on as a winter room; a soft forest-wind bed and a sparse bell score of its own. 181.FM Christmas
  Soundtracks and Christmas Classics are new in Listen.
- New station opens on shelves to start from without typing (STS): what you have been playing (recent library
  plays, also those recorded by 2.14.0, and the artists you gave "More like this"), your own playlists, the mixes
  AudioMuse saved to Jellyfin (shown without `_automatic`/`_instant`, even when AudioMuse is not connected), a genre
  and an artist. Each shelf offers a few choices with artwork, says in words when it has nothing to offer, when
  Jellyfin is not connected or when it does not answer, and stops loading when the dialog closes. Search, a stream
  link and the built-in radio stay one press away.
- A Jellyfin genre or artist can be a station: it plays Jellyfin's Instant Mix of it.
- Listen > Library offers **Start a station** beside each item: it plays at once as an unsaved run; Save as station
  keeps it.
- Your stations shows Rename and Delete beside each station, and every station card has a menu with both. Delete
  asks first and offers Undo, which brings the station back in its place with what it learned.

### Changed
- Create station also starts the new station.
- No station ends after its own tracks: a station from a song, an album or a playlist goes on with related music,
  AudioMuse's similar tracks when AudioMuse answers, else Jellyfin's Instant Mix, asked for while the last known
  track plays (never before the first one) and again from the latest track whenever it runs out. The "Keep adding
  similar tracks" option is gone.
- "Save as station" is no longer offered for a station that is already saved.
- On the phone, a genre or artist station plays its Instant Mix, and an album or playlist station goes on with
  similar music as it does here.

### Fixed
- At 360 px Rooms no longer lays out wider than the window: "Find me a room" and "Surprise me" now flow after the
  mood chips, so every card is whole across again (O11S B3).

## [2.15.0] - 2026-12-11

### Added
- Jellyfin Quick Connect sign-in, for accounts that sign in through SSO and so have no Jellyfin password (JQC).
  Preferences > Connections > Jellyfin > **Get a code** shows a short code and where to enter it in Jellyfin
  (your profile > Quick Connect). The app waits for up to five minutes without blocking the window; Cancel, leaving
  the page or closing Preferences stops the wait. Once approved, the access token goes to the private token file
  (mode 0600, never `connections.json`), the account is saved and the library check runs.
- A server address may be typed as a bare host or `host:port`; it is saved as `https://`. HTTP is never guessed.
  When such an address cannot be reached, the error says HTTPS was assumed and to type `http://` if the server
  has none.

### Changed
- Connection pages are never silent. A failed Save, Test, Jellyfin sign-in, Twitch sign-in step, saved sign-in
  check or lighting link is said beside the button that was pressed and as a toast, not only in the Status row at
  the bottom. A password sign-in that Jellyfin answers with HTTP 500 (its answer for an unknown account) now says
  the account or password was not accepted and that SSO accounts should use Quick Connect.
- An invalid server address gets a message about what is wrong with it (wrong scheme, spaces, a user name or
  password, a query), shown under the address field.
- After a Jellyfin sign-in the library check runs by itself, so the connection reaches "Signed in · library ready".

### Fixed
- Launch links and Listen, from the exploratory test of 2026-12-10 (UXQ-L).
  - A **Play here** link (`listening-room://play?…`) no longer fails without a word: it asks "Play …?", or says why
    the link could not be opened.
  - A link given while a dialog is open (Preferences, Shortcuts, Add a link, Other players, About, the first-run
    doorway) is kept. A toast says it is waiting, and its sheet opens when the dialog closes.
  - `listening-room --mini <link>` shows the full window for the link's sheet instead of opening it on a hidden one.
  - A launch argument that is not a link the app opens (free text, an unknown `listening-room://` address, a
    `file:` or `ftp:` address, an empty `listening-room://open`) gets "That is not a link Listening Room can open."
    Only a link to a device on your own network gets the private-network message.
  - Saving a station never replaces another one. **Save as station** on a source that is already a station
    changes nothing and offers **Open**; its **Undo** removes only a station it has just created. **New station**
    under a name already taken says so before you create it and saves the new one beside it ("Evening 2").
  - **Play as ambience** and **Show as scene** with no room are refused with "Enter a room first…", from rows and
    from a link's sheet, instead of starting a layer nothing showed or stopped.
  - A stream link without a file extension: the sheet asks the link's server what it serves. When the answer is
    audio the sheet offers **Play** and **Play as ambience**; otherwise it says what the server answered, or that
    it could not be asked.
  - Library without Jellyfin says "Connect Jellyfin in Preferences › Connections › Jellyfin to see the library."
    with **Open Preferences**, for every kind and with a search typed.
  - **Back** after **Try again** on a failed Tune in returns to Listen, and the Mix button no longer reads
    "Connecting…" under the failed card.
  - A search you stopped says **Search stopped** with **Search again**, not "Nothing matched". A scope that cannot
    search (no yt-dlp, no Jellyfin) no longer adds "Nothing matched" under its own explanation.
  - The **History** chip lists what played, with **All history**, above your **Bookmarks**.
  - **New station › Search** says where to connect Jellyfin or Twitch when they are not connected, and lists the
    built-in radio stations that match when World radio cannot be reached.
  - A station run of a deleted station offers **Save as station** and says "station deleted", instead of a
    **Tune in** that could only fail.
- A room that is still connecting stays in reach after Esc or Back (UXQ-01). Rooms, Listen and the narrow layout
  show a bar, "Connecting to …", with **Open** (back to Now) and **Cancel**; when the start fails the bar says why,
  with **Try again** and **Dismiss**. Choosing the same room again, Ctrl+3 and the hero button go to the connecting
  room, and choosing another room offers **Cancel** in its message.
- Timers run side by side (UXQ-02, UXQ-05). **Wind down** and **Dim the scene** no longer replace each other in
  either order, and Pause, Play, **Break** and a layer's own Pause leave both running. A wind-down goes on through
  a pause: the music comes back at the level the wind-down has reached, and stops when it ends. Cancelling a
  wind-down cancels only that timer and restores the music level.
- A failed ambience choice is named on its Mix row ("Room score · … · couldn’t start", not "None · Stream"), and
  **Try again** retries that choice (UXQ-03).
- The Presenter's controls are off, and say they need a saved station, where there is none (UXQ-06).
- On Rooms the active room's card and the hero say **Playing**, **Paused**, **Couldn’t start** or **Not playing**
  (UXQ-09).
- With only the mini player open, an outage of the room service shows there (LC-3): its line says the service is
  not running, its controls are off and **Start again** starts it. Messages appear on the window in view: the mini
  player while the main window is hidden, or an open Preferences dialog.
- Preferences → Phone and desktop installs the phone commands into KDE Connect's own configuration directory
  (kdeconnectd creates it readable by others); only directories others can write to are refused.
- A dialog over Now keeps the mouse pointer: the idle fade waits while a dialog is open, and opening or closing one
  brings the pointer and controls back.
- The folded "Connecting to …" bar no longer keeps the window wider than 360 px.
- **Save as station** recognises a saved library station by its album, playlist or track, and changing a setting on
  a station that only played says that it saved it, with Undo.
- The window test suites no longer hang the package build in winter.

## [2.14.0] - 2026-12-10

### Added
- Play history with a mark for who picked each play (O19H,
  [the plan](docs/plans/listening-room-history.md)). **You chose** (`chosen`): you named the item, such as a library
  item, a stream, or a track queued with Play next. **Station** (`station`): a station or a room picked it in a run
  you started. **Someone else** (`someone_else`): it arrived over the desktop link from an MCP client, shown by its
  token's name, or follows such a play in the same run. Pausing, reconnecting and a start that failed add no play.
- **History** on Listen (the History link beside Recently played and From what I chose) lists every play, newest
  first, with its mark. Each row's menu corrects the mark ("I chose this", "A station played this", "Someone else
  chose this"), and a corrected row says so. **Inferred from what you chose** lists the artists of your chosen plays
  with **Not my taste**; a removed artist stays listed with **Restore**, and later plays never bring it back.
- **From what I chose** on Listen lists the items you chose yourself. Station picks, a room's own music and someone
  else's plays never enter it, and neither do a removed artist's items.
- MCP: `list_history` and `list_taste` (read grant) and `correct_history` and `correct_taste` (configure grant), each
  for a `desktop:` target the token names. A correction made by a client is recorded under its token's name and you
  can reverse it. Nothing is deleted and nothing is stored on the service. A play from a source that may not leave
  the machine (a stream, YouTube, Twitch) is listed without its name, artist or station.
  On the public route a resource with `read` offers the two read tools; the corrections need `configure`, which the
  public route never offers.
- A `play-history.json` that cannot be read is never overwritten: it is set aside as `play-history.json.bad-…`
  (and logged), and the history starts empty. Each save is flushed to disk before it replaces the file.
  `list_history` answers the newest 1000 plays at most, and a taste correction over the link reaches only artists
  the link may name. `list_history` and `list_taste` are also bounded in size (768 KiB as sent): an answer carries
  `truncated: true` when some rows did not fit. A stored play or removed artist with text longer than a recorded
  one could have, or text that cannot be encoded, is not loaded; a copy of the file as it was is kept beside it.
- The session answers `history.list`, `history.correct`, `taste.list` and `taste.correct`, and
  `listening-roomctl inspect` reports `history` (the number of plays and the newest chosen items).

### Changed
- The desktop link answers four more ops: `history`, `taste`, `history.correct` and `taste.correct`. Every other op
  is still refused. Whatever arrives over the link as `play` is recorded as someone else's, whatever the request says.
- A client token that already has `read` and a `desktop:` target can read that desktop's play history after this
  upgrade. Revoke or reissue a token that should not.
- Existing state is carried over once: every track of the station runs kept in `session.json` becomes a play marked
  as a station's and flagged as migrated, so none of it counts as your taste until you say so. `session.json` keeps
  its runs and station memory. Plays are kept in `play-history.json` beside it.

## [2.13.1] - 2026-12-09

### Fixed
- **Library access works with Jellyfin servers that no longer accept the legacy token header.** The MCP service's
  library search and station streams, and the desktop app's playback of library tracks, sent the key as
  `X-Emby-Token`, which current servers answer with 401. Every Jellyfin request now carries the key in the
  `Authorization: MediaBrowser ...` header, never in a URL; the service names itself `listening-mcp` there and the
  desktop app `Listening Room`.

## [2.13.0] - 2026-12-09

### Added
- **Station streams** (O18S). The MCP service can run a saved station headless and publish it as one programme in
  two live MP3 streams, `/stream/<station id>/full.mp3` (music and presenter) and `/stream/<station id>/music.mp3`
  (music only; the presenter's slots carry a quiet ambience bed, so both variants stay on one clock). `play` on a
  `station:<id>` target starts it, `transport` takes `next` and `stop`, and `session_status` reports the track and
  position its listeners hear, the listener count, the sources it skipped and the measured offset between the
  variants. A listener joins at the current position; pausing is the listening device's own business.
- **Listener tokens**, a third kind: `listening-mcp token add NAME --state DIR --listener [--station ID]...`. One
  plays station streams and nothing else, in the `Authorization` header or as `?token=` in the stream URL (for
  phone players, which cannot send a header). Revoking it ends its open streams within seconds.
- **Continue on phone** on Now, while a station plays: the app hands the station, the playing track and its
  position to the service (`POST /desktop/handoff`, with the desktop token) and shows the stream link as text and
  as a QR code, for Full or Music only. The phone hears the same programme from where the room was; the room keeps
  playing. One handoff per desktop session: a new one replaces the earlier link, and
  `DELETE /desktop/handoff` or `token revoke handoff-<session>` ends it.
- Only library sources reach a stream. YouTube, Twitch and radio sources are skipped and named with the reason in
  `play`, `session_status` and the handoff answer; a station with nothing that may leave does not start.
- `create_station` and `update_station` take an optional `presenter` and `end_policy`. On the service the
  presenter is set by `PRESENTER_LLM_URL` and `PRESENTER_VOICE_URL`; without them both variants carry music only.
- `listening-mcp serve` gains `--public-url BASE` (the base of handoff links) and `--idle-stop SECONDS` (a station
  with no listener stops; default 900). The service image now contains ffmpeg (headless). Without `--public-url` a handoff is
  answered only for a request that came over loopback to a loopback name; any other gets 503, so a link with its
  token is never built on a proxy's `Host`.
- A public route for the MCP service (O19O), for the hosted connectors of claude.ai and ChatGPT.
  `listening-mcp serve --public-listen HOST:PORT --public-config FILE` adds a second listener that serves only the
  configured resources and their OAuth protected-resource metadata. It accepts an OAuth access token that your
  authorization server (Authentik) confirms on every request, for that resource's issuer and audience, and only
  from an account enrolled with the new `listening-mcp identity add|revoke|list`. Each resource has a ceiling of
  grants: read by default, compose and perform by choice, configure never. LAN tokens are refused there and access
  tokens are refused on the LAN listener. Requests are rate-limited (`429` with `Retry-After`), and client secrets
  are read only from the environment. The listener is off unless you start it, and nothing publishes it for you.

### Changed
- Weather in situ: snow, leaves, petals and fireflies fall only where each painting shows open air,
  following its sky, windows and panes and stopping at frames, mullions, railings, branches, lamps and
  figures (per-room masks, derived from hand-shaped polygons and the painting itself, in `src/weather/`).
  They fall in four depth layers (far flakes small, slow, dim and soft; near flakes large, defocused and
  motion-blurred), hidden behind nearer painted surfaces, drift with one slowly gusting wind and sway at
  their own pace; leaves and petals tumble. Particles take the painting's local light and the hour's
  grade, enter past the top of their opening or fade in with a gust, and the fall thins and thickens
  slowly. WorldWindow scenes use their release's sky, envelope and depth maps; Long chant bundles its
  release's maps (`src/bundled_scenes/long-chant-ritual/{sky,envelope,depth}.png`), so its weather falls
  only in its open sky. A scene without a sky map uses its authored fallback or has no weather (never its
  whole envelope); release maps are worked at 1920 px wide however large they ship.
- Night drive gets weather in its open sky, hills and road (it is a roadside stop after rain, with no rain
  falling); Midnight library, whose window shows rain, and windowless Velvet circuit stay without.
- The weather's particle ceiling is set by a frame budget (4 ms of the window's thread per frame at
  3440×1440, 20 frames a second) instead of 60. The hour layer's status reports the particles simulated
  and drawn and where the maps came from. The frame clock starts as soon as the hour brings weather, not
  only when the view or the motion setting changes. A view's weather is built off the window's thread, so
  entering a room never stalls the window; it appears once it is ready.
- Watch plays the video in the main window: Now shows it above the room's title with Play/Pause, a seek
  bar, Volume, Stop and Pop out. Pop out (Ctrl+Shift+P) moves the same playback into its own window
  without restarting it or interrupting its sound; Bring back, the same key, or closing that window puts
  it back in the main window, still playing. The placement is remembered between videos and launches
  (Preferences > Scene and motion > Video placement). Nothing is drawn while the video is not on screen
  (another page, a hidden window); its sound plays on.
- A room's vista shows in the main window too, never in a separate "Vista" player window unless you pop
  it out. A local vista is Now's own scene (decoded once); a vista from a link plays in the window's own
  player above the room's title. Both have the same controls and Pop out / Bring back (Ctrl+Shift+P when
  no video plays). Watch and the vista share one placement, Preferences > Scene and motion > Video
  placement; while Watch runs only the video moves, and the vista takes the placement when Watch ends. The scene placement (Workspace 9, Here, On top, Small) now places the popped-out vista window.
- With no video playing, `listening-roomctl video pop-out` and `video bring-back` move the vista; the
  picture layer reports `view` (`window` or `popped`), `embedded` and `source` (`scene` or `player`).
- `listening-roomctl video pop-out` and `video bring-back` move the playing video; `inspect` reports its
  `placement` (`window` or `popped`), `position`, `rendering`, `frames` and the last move's cost.

## [2.12.0] - 2026-12-06

### Added
- Spatial soundscapes: the six sound beds and the room scores are stereo. A new **Headphones** switch
  (Preferences > Sound and output, off by default) selects the spatial presentation: events placed left and
  right with a level and an interaural time cue, a slow orbit of whole turns per loop, wider scores. Off keeps
  a conservative, near-mono image for speakers. Both are mono compatible: the fold-down loses no level or
  events and has no comb filter. The beds ship in both presentations; each room score is made and cached once
  per presentation. The speaker score is exactly the 2.9 score, so a score cached by 2.9 remains valid; the speaker
  bed is a new stereo file with small level differences, not 2.9's mono file. Turning the switch moves a running bed or
  score to the other presentation within seconds, without stopping it or changing anything else.

## [2.11.0] - 2026-12-06

### Added
- Arrival and ritual (O16R). The first launch shows a **doorway**: a room chosen for the hour and the season
  (the same moment gives the same room), with one button to enter it and one to skip. Nothing plays until you
  choose, and it is never shown again unless you ask: **Find me a room** in Rooms opens it at any time. A
  state that was already in use never sees it.
- An **arrival chime** rings softly when you enter a room, after the music crossover has finished, and a
  **closing bell** rings out and fades for a long time when the sleep timer ends. Both are synthesised on this
  computer in the room's key, never louder than the room volume allows, silent when the room volume is 0 or the
  music is muted, and not rung for the room already on Now, a preview, a cancelled timer or Stop. The
  **Arrival chimes** switch in Preferences > Scene and motion (on by default) turns both off.
  `listening-roomctl chime arrival|closing [--room ID] --out FILE.wav` writes the same sound to a file.
- The presenter's requests carry the part of the day and the season in words ("at night in winter"), taken from
  the clock and time zone; it still sends only captured metadata, with no place or coordinates.
- `listening-roomctl inspect` reports `arrival`: the doorway's state and proposal, and the chimes' switch and log.

### Fixed
- The desktop link works with the deployed (TLS) service: it no longer tries to duplicate a TLS socket, which made it
  exit at once. One loop now does every read and write on the link, and the link retries after any failure instead
  of exiting.

## [2.10.0] - 2026-12-06

### Added
- Accessibility: every built-in room has a written scene description, exposed on Now as the scene's accessible
  description for screen readers such as Orca. An imported WorldWindow scene uses the release's optional
  `description` (cleaned of control characters and cut at 600 characters after a whole word); without one, or with a
  blank or non-text one, a room gets short fallback text naming it. `listening-roomctl inspect` reports it all under
  `accessibility`.
- Captions: the presenter's words show on Now while it speaks, above the controls, on a dark backing that keeps
  4.5:1 contrast over every room. Preferences, Scene and motion, has a Captions switch: until you choose, captions
  follow the system's screen reader (read live); your own choice on or off wins and is kept (`captions` room setting).
- MCP service on your network (`listening-mcp`, O18M): Claude Code (over HTTP) and Claude Desktop (through
  `listening-mcp bridge`) can list and search the library, compose stations and rooms (with a Play here link that
  starts nothing), and play or pause on your desktop session. One token per client, kept only as a hash, with the
  read, compose, perform and configure grants checked on every request; LAN and VPN only, and requests through the
  public tunnel are refused. Packaged as `.#listening-mcp` and the OCI image `.#listening-mcp-image`.
- The desktop link (`listening-desktop-link`, with a user unit): an outbound connection from the desktop session to
  the service. Nothing new listens on the workstation, it answers only play, transport and status, and no YouTube or
  Twitch locator, setting or credential leaves the machine.
- Play here links (`listening-room://play?station=…`) open a confirmation in the window; nothing plays until you
  choose Play.
- Station sources declare whether they may leave the machine (`may_leave`: library yes, YouTube and Twitch no).

## [2.9.2] - 2026-12-05

### Fixed
- Rooms: the hour line ("Night in Helsinki · sunset 15:18 · winter") fits on one line in the hero, and on
  narrow windows it breaks only after a "·", never inside "sunset 15:18" or before a dot.

## [2.9.1] - 2026-12-05

### Fixed
- Living light no longer tries to follow music from Music Assistant, which it cannot hear: the lights stay
  still, and the window no longer retries every two seconds. When the app's own music player stops
  answering, the window looks again a few times, then waits for the next player.
- Seeking, or the next track loading, no longer turns Living light off for two seconds: the lights rest
  for that moment and follow the music again.
- After a room change Living light follows the new room's music player as soon as it plays.
- Living light starts no extra threads: its once-a-second report no longer starts a thread each time,
  and no worker thread stays behind after a room's light zones are prepared. Preparing them also takes
  less memory.
- Living light no longer starts reading the music during the room dissolve.
- If the next room's music fails to start during a crossover, the music that keeps playing returns to its
  full volume.
- `listening-roomctl inspect` reports Living light more accurately: a closed window says so, and a
  hidden window or another page keeps saying why the light is idle.
- On Rooms, only the hour line sits on the dark pill that keeps it readable over a bright sky; the
  "Just now" under the room's name is plain text again.

## [2.9.0] - 2026-12-05

### Added
- Rooms keep the hour and the season. On Now the scene is graded by the real light outside: deeper and
  cooler at night, a blue hour at dawn and dusk, warm low sun at golden hour, untouched by day. The sun's
  elevation, sunrise and sunset come from the clock and the coordinates the tz database gives your time
  zone (no network, no location request); without a usable time zone the clock decides. The season adds
  slow weather inside the painting's own windows and skies: snow, falling leaves, petals, or fireflies on
  summer nights (at most 60 particles, fireflies glow below 1 Hz); a window that already shows rain gets none. Reduced motion keeps the grade and
  stills the weather; the frame clock runs only while Now is on screen. Rooms names the hour ("Evening in
  Helsinki · sunset 15:19 · winter"). Preferences → Scene and motion → Follow the hour and season (on by
  default). `listening-roomctl inspect` reports `room_hours`.
- Every room has its own original score, generated from a seed per room (key, mode, tempo, chord
  progression and instruments; a seeded profile for any other room): a seamless stereo loop of 150 s at
  about −23 dBFS, made on this computer on first use in a separate process and cached under
  `$XDG_CACHE_HOME/listening-hub/scores/` (Ogg Vorbis, about 1.5–1.9 MB each); Back or Cancel stops a render
  at once. Imported and local rooms have scores too. The Mix offers **Room score**
  when no ambience plays, Listen lists the scores with the offline sounds, and a room whose music cannot
  start offers **Play the room's score**. `listening-roomctl inspect` reports `room_scores`.
- `docs/plans/listening-room-million.md`: what a studio with a large budget would build, ranked by wow per
  effort, and the software core of each idea.
- **Living light** on Now: a room's painted lamps, neon, candles and firelight
  brighten with the music's momentary loudness and lift briefly on onsets. The
  level is read at 20 Hz from the music player's existing mpv IPC socket through
  a labelled `asetnsamples`/`astats` audio filter (a per-frame RMS level), so
  there is no new socket, no second decoder, and ambience or the presenter never
  drive the lights. Light zones
  come from `src/scene_tuning`; a scene without tuning derives compact,
  feathered zones from its own still (at most about 15% of the frame). The gain
  is capped at 25%, rises are limited to three per second and every change is
  smoothed, including a synthetic worst case. Preferences > Scene and motion
  has a **Living light** switch (on by default); reduced motion, the room not
  being on Now, a hidden or minimised window, or no music stops sampling and
  restores the plain scene. `listening-roomctl inspect` reports `living_light`
  with its state, reason, achieved sample rate and the current room's zone count.
- Changing rooms on Now cross-dissolves the outgoing scene, its light and its
  title into the next (1 s), and the music crosses over in the same second: the old
  player fades out while the new one fades in, and is stopped only after its fade. A failed new source still
  leaves the previous player untouched. Reduced motion makes the scene change
  immediate.

### Fixed
- Scene-loop shedding no longer switches itself off when a hardware video decoder (NVDEC or VA-API) is in
  use. Such a decoder keeps GL frames that hold the old video output's GL context, so the reference count
  the workaround for GTK 4.24.0's leaked context expected was never there and `listening-roomctl inspect`
  reported `scene_loop_shedding` as `refused`. The window now proves the leak once on a fresh video sink,
  keeps each shed sink's context, and drops the leaked reference only once nothing else holds the context.

## [2.8.1] - 2026-12-04

### Fixed
- A room's scene loop could freeze on its last frame instead of starting over. The
  stream sometimes stops a millisecond short of its length (3999 ms of 4000), and the
  loop only restarted at exactly the length. It now restarts once the stream is within
  a quarter second of its end, after the remaining time has played. Short loops (1 s,
  4 s) froze every time; they now loop like the rest.

## [2.8.0] - 2026-12-04

### Added
- A ninth room, **Long chant**: a ritual circle of scholars under a stormy sky,
  with arcs of light between the towers and glowing sigils in the dark, while Radio
  Rivendell leans to its dramatic side. Its WorldWindow loop ships with the app, so it
  is there on first run; reduced motion shows its still.
- Import a promoted WorldWindow release as a room scene on your own machine:
  `listening-roomctl scene-import RELEASE --master MASTER` checks the release and review
  schemas, the promote decision, the matching scene and digest fields and the master's
  SHA-256 before writing anything. It then makes a playable loop, poster and reduced-motion
  still, and records the release fields, record decision, master and delivery digests, the
  transcode command and the ffmpeg version in `provenance.json`, under
  `$XDG_DATA_HOME/listening-hub/scenes/<scene>/`. The whole painting stays in frame; a
  different room aspect is filled with a blurred enlargement rather than black bars.
  Re-importing the same release does nothing; a newer release replaces it atomically.
- `--room ROOM_ID` uses an imported scene as a built-in room's view; `--new-room NAME`
  with an existing source adds a local room after the nine built-in rooms. Without either,
  the scene is offered in Views. `listening-roomctl scene-list` prints imported and bundled
  scenes with their provenance and verification state, and `scene-remove SCENE` removes an
  import and its local room; a bundled scene cannot be removed. Your own import of a scene
  with the same name wins over the bundled copy. A scene whose delivery no longer matches
  its SHA-256, or whose files are missing, is not offered, and `scene-list` and `inspect`
  say why. Import and playback use no network.
- `docs/runbooks/listening-room-scenes.md` describes the import steps in the listener's
  words.

## [2.7.1] - 2026-11-25

### Added
- `listening-roomctl inspect` reports `scene_loop_shedding`: whether the open window's off-screen
  room loops give back their video output, or why not (another GTK version, no GStreamer GL
  library, or switched off after a release found unexpected references, with the count it found),
  how many loops have shed and resumed, and a plain-language summary. `unreported` means no open
  window has reported. The window leaves a small status file in its runtime directory; no new
  socket or action, and shedding itself is unchanged.

### Fixed
- Stopping the window with Ctrl+C in the terminal that started it, while a room played on Now,
  could end in a crash (segfault) as the process exited: GTK's video sink kept handing over the
  loop's frames, and with the main loop gone a frame update ran on GStreamer's own thread, into
  Python while it was shutting down. On the way out the window now pauses its room loops and waits
  for them to come to rest (at most a second), and its thread keeps the main context to the end, so
  no frame reaches Python off that thread. The loops are only paused, as when they are off screen.
  Test harnesses that drive the window by hand, and exited with a segfault after their last check,
  are covered too.

## [2.7.0] - 2026-11-24

### Added
- An optional presenter for saved stations. Turn on Presenter in a station's detail and it
  speaks a short link at most once every few tracks, within a budget you can see and
  change. "Less talking" spaces it out and "Music only" turns it off, without changing
  the station. Speech has its own Mix row with a level and Mute; muting never moves the
  music on or holds it back.
- Presenter links use OpenAI-compatible writing and speech endpoints, set in
  Preferences > Connections as Presenter writing and Presenter voice. Facts come only from the track's
  captured metadata, a line is not repeated within the station's recent history, and
  podcasts, live channels and speech stations keep it quiet. A link that is not ready in
  time is left out and the music carries on; an unavailable endpoint means music only,
  with a quiet status.
- Stations can carry short prerecorded clips (`preferences.presenter_clips`) with a
  source, placement and expiry; they play in the same slots.
- `listening-roomctl inspect` reports the presenter: whether it is on, its budget,
  readiness, status, and recent outcomes with their sources.

### Changed
- A room loop that is off screen for a second gives back its streaming threads, its decoder and
  its video output (GL context and buffers): its pipeline is stopped and its video sink dropped,
  using GStreamer's own stop and player API, not a teardown, so the player and the loop stay and the
  2.3.2 crash guarantee holds. Freed memory goes back to the system. Shown again, the loop gets a
  new video sink and starts over while the picture keeps its last frame. With all 8 catalogue loops
  shown and left, the window holds 16 media threads instead of 80, and a loop off screen keeps
  about 9 MB instead of 42-49 (software GL).

## [2.6.0] - 2026-11-23

### Added
- A watched video is part of the room: the window's Pause, the popover, MPRIS, the media
  keys and `listening-roomctl toggle|pause|play` pause it with the other layers and play it
  again. While the room is paused for the video, Pause then Play brings back only the video,
  and Stop watching still offers Resume (Quiet while watching keeps the video's offer).
  Leave closes it. MPRIS names the video while it plays.
- `listening-roomctl video` shows the room's video, `video URL` watches a public YouTube
  video, `video stop` closes it.
- Partial pause is reported: `listening-roomctl status` (and `--follow`) reads
  "‹room› · Music paused · Rain on glass" with class `paused`, and the Mix summary says
  "Music paused" too. MPRIS stays Playing while anything is audible. A watched video reads
  "Watching ‹title›" or "Video paused". Other status lines are unchanged.
- The Waybar popover has a per-layer line under the room name ("Music ▮▮ · Ambience ▶",
  each tappable); the mini player keeps one room Pause/Play.
- In the Mix, M and A pause or play Music and Ambience, Shift+Up/Down change the focused
  row's level, and Next track is a button on the Music row when the source can skip.
- While a room connects, the Mix shows only progress and Cancel. Cancel is honest: the
  controller abandons the start (new `entry.cancel` action, `listening-roomctl cancel`),
  nothing it began plays afterwards, and the previous room (or idle) is restored.
- Keyboard shortcuts is now a native shortcuts dialog, grouped by page and built from one table
  in the window code, so a key added there shows up in the dialog.
- Mix › Scene › Change… shows a grid of scene pictures: the current scene is marked, a scene whose
  files are missing is shown as unavailable, and browsing the grid starts nothing.

### Changed
- Controller (additive): the `video` snapshot field may carry `transport_paused`, the
  resume offer may carry `reason: video` and `with_video` after Quiet while watching, and
  `entry.state` may be `cancelled`. 2.5.0 clients and stored state keep working.
- On a first launch the first Tab or arrow key lands on the first room card, not in the header.
- In a window 1280 px or wider Rooms shows three larger cards to a line, so the page fills the
  window instead of leaving half of it empty.
- Now with only a video playing (no room) no longer shows the last room's scene or colour.

### Fixed
- World radio search finds the right station even when the directory's first 50 results are
  noise: it reads a larger bounded page (and the exact tag for a one-word search), then ranks
  whole-word and tag matches first. A search makes at most two requests.
- A start interrupted just after its new player started (by Quiet, Stop, Cancel or another
  start) no longer leaves that player playing outside the room.

## [2.5.0] - 2026-11-22

### Added
- Choosing an ambience now has its own header: the Rooms | Listen switcher gives way to a
  back arrow ("Back to Mix") and "Choose ambience · room name" in the room's accent, until the
  mode ends (Back, any navigation away, or choosing a sound).
- Twitch Live channels can be filtered and paged. Chips for All, Music, ASMR, any category added
  with "＋ Category" (searched on Twitch, saved in the Twitch preferences) and Your channels;
  a sort menu (Most watched, Fewest watched, Your channels first); rows show the stream title,
  category, viewers, language and the stream preview; "Show more" reads the next Twitch page.
  The row menu adds "Add to your channels" and "Hide this channel". A signed-out status line says
  that your channels still play.
- Below 560 px the Rooms | Listen switcher is a bar at the bottom of the window.
- **Watch** a YouTube video with sound, from every YouTube result, shelf row and the
  YouTube link sheet. It opens in its own player window (not as audio plus picture),
  pauses the room's Music and Ambience the way Pause does, and Now shows
  "Watching · ‹title›" with Stop watching. When the video stops, a toast offers Resume;
  the room never resumes on its own. With no room, Watch just plays.
- **Show as scene** on YouTube rows: the video becomes the room's silent scene, only the
  picture changes, and the room is marked Changed with Save as my room.
- YouTube suggestions before you type, without an account: Your saved YouTube, "For
  ‹room›" and "Live now", cached on disk (shown at once, refreshed at most hourly, kept
  for a day) and fetched off the GTK thread. Browsing them starts nothing.
- The session controller has a `video` action (`start` with a public YouTube `url` and
  `name`, queued; `stop`, at once) and a `video` snapshot field (status, name, url,
  started_at, room_paused) while the Watch window is open.
- Each Mix row (Music, Ambience) has its own Pause/Play and Stop buttons; a row paused on
  its own says "paused" in the accent colour. `listening-roomctl music|ambience
  pause|play|toggle|stop|next` exposes the same layer actions.
- A `transport` controller action (`toggle`, `pause`, `play`) is the one room Play/Pause:
  MPRIS, the media keys and `listening-roomctl toggle|pause|play` use it.
- `inspect` reports the latest start as `entry` (id, name, state, error, the room kept).

### Changed
- The window opens faster: Rooms paints its cards at once and their posters arrive
  from a worker thread, so the GTK thread no longer decodes art at startup (about
  300 ms of it before, under 1 ms now). The package build writes every poster at card
  size (`NAME.card.jpg`, 640x360) and cards show that; a poster without one (your own
  rooms) is scaled on the worker the first time it is shown.
- Scene loops cost far less memory: GStreamer's libav video decoders run one thread
  instead of one per core, which roughly halves what the eight catalogue loops hold
  once each has been shown (about 930 MB to 420-490 MB in the software-rendered
  test harness). Loops still play only while on screen and are still never torn down.
- At most 12 loop files hold a pipeline for the life of the window (the catalogue's
  and a few of your own clips); a clip beyond that shows its still.
- GStreamer loads on a worker when the window opens, so the first room preview no
  longer freezes the window while GStreamer scans its plugins (1.6 s or more after a
  first start or an upgrade); a scene shown before that shows its still, then moves.
- A room preview shows its still at once and starts its loop after the double-click
  time, so a double-click that enters, or skimming across cards, never builds a scene
  pipeline for the preview it passes.
- The dev shell has the package's GStreamer plugins, so `scripts/listening-dev.sh test`
  and acceptance play scene loops like the installed window.
- Live channels no longer stop at 60 and no longer lose ASMR: each category keeps its own list
  and cursor instead of being merged and cut. The Listen shelf shows the categories taking turns.
- World radio search puts whole-word and tag matches ahead of matches inside longer words
  ("rain" no longer lists "Ukrainian" first), then orders by clicks and votes.
- Library rows say "Play" (on demand); "Tune in" stays for live radio and Twitch.
- The mini layout's expand button moved to the bottom row inside the main window, clear of the
  window controls. Now's toasts sit above the room name and now-playing line, and controls do
  not fade while a toast with an action is showing.
- Browse rooms and Listen fit a 360 px window: room cards go one per line, the station page is
  built stacked, station cards are wider, the Listen scope chips scroll sideways instead of
  ellipsizing, and Recently played lists each station once.
- YouTube rows say Play for videos and Tune in only for live streams. Their menu puts
  Show as scene first (it never interrupts sound), then Play as ambience, Save as station
  and Open elsewhere. The YouTube link sheet offers Play, Watch, Show as scene, Play as
  ambience and Open elsewhere, in the same order and words. While choosing an ambience,
  Play as music and Watch move into the row menu.
- MPRIS Play/Pause/PlayPause and the media keys pause and resume the whole room, as the
  window's Pause does, instead of the music layer alone; MPRIS Stop and the media Stop
  key leave the room. `PlaybackStatus` is the room's (Playing while any layer plays) and
  the metadata names the room and what plays (the ambience when only it plays).
- Room Play resumes exactly what room Pause paused; a layer paused, played or stopped on
  its own leaves the resume offer and stays as left. With no offer, Play resumes every
  paused layer instead of saying there is nothing to resume. A repeated Quiet adds to the
  offer instead of erasing it. While anything is audible the room shows Pause.
- No ⋯ menu holds a single item: Mix rows always offer Change… and Stop there (with Next
  track and Try again when they apply), and a Listen row with one extra action shows it
  as a button.
- Removed 17 scene tuning `color` keys the motion engine never reads (electrical effects
  in four rooms and the second water effect in after-hours). The rendered loops are
  byte-identical. Their colours are listed for a later scene review rather than honoured.
- In an acceptance expectation, `@@` matches only a measurement (digits, sign, decimal
  point, comma, brackets, spaces), and a line that combines `!` with `@@` is refused.
- `tests/netguard.py` also guards Python child processes that suites start (a
  `sitecustomize` on `PYTHONPATH`, kept in explicit `env=` too); `tests/test_listening_netguard.py`
  covers it. Non-Python children are not covered.
- `scripts/listening-dev.sh probe` and `acceptance` run their GUI children in a low-CPU-weight
  user scope at nice 10 (`LISTENING_DEV_PRIORITY=normal` turns it off).

### Fixed
- A station whose Familiarity was never set shows "A mix" (its neutral choice), not
  "Familiar", the first button.
- `tests/test_listening_station_eof.py` no longer fails now and then with
  ConnectionRefused: the decoder creates its control socket a moment before it listens,
  and the test now waits for the connection to be accepted, not for the file to exist.
- A refresh failure (backend down) and audio-policy changes are now pushed to
  subscribers; before, they only showed on the next unrelated change, and a window
  that stops polling while the stream is up never saw them.
- A transient snapshot failure no longer fails or silently closes a `subscribe`: it
  serves the latest good revision (a subscribe before any snapshot waits for the
  first; MPRIS ignores changes until then). Subscribers wait at most 10 s for the fresh snapshot instead of for as long
  as the controller lock is held.
- The client's protocol-version probe no longer times out after 1 s: `inspect` with
  `fields: []` returns just the version without a snapshot or the controller lock,
  so a loaded host or an oversize snapshot cannot make the controller look
  disconnected. Protocol-1 controllers are still detected and never sent `subscribe`.
- `status --follow` exits as soon as Waybar's pipe is closed, even when the status
  does not change, instead of holding a subscriber slot.
- Snapshot feed listeners run only on the feed thread, as documented, and may call
  `refresh()` without deadlocking.
- Scenes loop again: a scene stopped moving at the end of its clip (about 20 s after
  entering a room), because GTK's own looping stops at the end of the stream with
  this GTK and GStreamer. A playing loop now starts over itself, on the same pipeline.
- Entering a room from idle whose music fails but whose ambience or scene starts enters the
  room, with the failure and Try again on the Music layer.
- A start where nothing can start no longer returns silently to Rooms: Now keeps the card "Couldn’t
  start ‹room›" with Try again and Back, named after the room tried. A room that kept
  playing does not show that failure as its own music failing.
- Connecting no longer shows Next track or More/Less like this, a stale Mix summary, or
  room volume 0 while the stored volume is not 0.

## [2.4.0] - 2026-11-21

### Added
- The session controller pushes changes: a `subscribe` action streams one JSON line
  per snapshot change over the private socket (heartbeat every 15 s when idle), and
  `session_client.Subscription` / `subscribe()` give clients an iterator or callback
  that reconnects with backoff and never starts playback. `inspect` reports the
  protocol `version` (2). MPRIS updates from the same feed.
- `listening-roomctl status --follow` prints a Waybar line whenever the status
  changes, so the Waybar module runs one process with `exec` and no `interval`
  (the README snippet is updated; plain `status` still works for polling).

### Changed
- A new `subscribe` stream starts from the controller's current state, so its first
  snapshot includes every command acknowledged before it connected (under load it
  could start one revision behind).
- The controller's actions are declared once in a registry (handler, whether it runs
  at once or queues, argument types) that drives both dispatch and the socket
  service. Unknown actions and wrongly typed arguments now fail at once with a
  plain error instead of being queued.
- The window does work in proportion to what changed: each surface draws only when
  something it shows changed, Rooms no longer builds a key every poll, and Listen
  rebuilds only the shelf whose contents changed. A poll that changes nothing draws
  nothing (`tests/probes/wp2w-rebuild-probe.py` counts it). Renaming or saving a room
  that is not playing leaves Now alone, and redrawing Now (a volume change) creates
  no widgets: the Mix's Change… buttons are relabelled only when their words change.
- The window and the mini player take snapshots from the controller's stream when it
  has one; polling is the fallback (every 5 s while a stream that worked is down;
  a controller without a stream is polled as before). Polls have a worker of their own,
  so a slow command never delays them, and all thread handoffs go through one helper.
- One stylesheet helper instead of four copies; the art cache keeps at most 64 images.
- Now says a room's name once: a room named after its station shows the track
  under the name, not the station again, and the Mix button, the mini players and
  Listen's now-playing bar say "Music" or the track instead of repeating it. Now's
  cards never cover the room's name and chip: in a short window they step aside
  while the card shows, and a failed start puts the room that is still playing back
  at once, with no "Connecting" chip left under "Couldn't start…".
- Leaving Listen by any route (a tab, Back, Now, a shortcut or the mini layout) ends
  ambience choosing, so Music › Change… and the Listen tab offer music again instead
  of "Choose an ambience".
- Undo of a default placement change in Preferences no longer counts as choosing a
  placement.
- The Waybar popover stays open when it loses focus (with focus-follows-mouse it closed
  as soon as the pointer left it). Esc, its close control and Open the room window close
  it, and a second Waybar click closes it too.

### Internal
- One suite list: `tests/run_suites.py` runs every `tests/test_*.py` for both the package
  check and `scripts/listening-dev.sh test`; exceptions are named with reasons in
  `tests/suites-manual.txt`. The WP1 and WP3 oracle suites now run in the package check.
- `tests/netguard.py` blocks non-loopback network access in every suite `run_suites.py` starts;
  the session evidence probe now fakes the World radio search instead of querying the live directory.
- Acceptance probe expectations live in `tests/probes/expected/` and are judged by check
  name (`acceptance_verdict.py`) instead of pass counts in the dev script.
- `nix/package.nix` has one launcher helper; the dev shell reuses the package's Python.
- CONTRIBUTING covers the asset render cost and adding a test or probe; SECURITY lists
  what the app deliberately trusts. The classic-era `listening-hub-audio`/`-mix` probes
  are reviewed: `-audio` (live network streams) is archived under `tests/probes/archive-classic/`
  with its reasons; `-mix` stays as a manual real-systemd check. `listening-session-mpris.py`
  (real Gio MPRIS on an isolated bus; run with a built package path) is kept and its stale
  expectation fixed: MPRIS Volume is the room volume, default 1.0.

## [2.3.2] - 2026-11-21

### Fixed
- Opening a room preview, switching rooms quickly, entering or leaving a room, or
  closing the window could crash the window (a segfault on GStreamer's `GstPlay`
  thread). Clearing a scene loop while GStreamer was still busy with it let that
  thread free its own player and then keep using it. Each scene loop is now
  created once, shared by the preview and Now, and only ever played or paused,
  never torn down, and loops alive at exit are left alone.
- Every room preview with a moving scene used to stay in memory with its video
  pipeline (threads, open files, a GL context, about 120 MB on a 16-core machine), so the window grew
  heavier with each preview. Closed previews are now freed, and the scene video
  costs at most one pipeline per room loop (about 120 MB each on 16 cores, mostly
  decoder threads), however often rooms are previewed.
  `tests/probes/listening-scene-media-stress.py` repeats previews, entering,
  leaving and closing with real scene loops; with `--flat` it checks that
  threads, open files and memory stay flat once every loop has been shown.


### Added
- Objective checks for the sounds (spectrum, event structure, distinctness, loop
  seam, level, determinism): `tests/test_listening_atmosphere_character.py`.
- Ambience in the Mix: Change… on the Ambience row opens Listen in an ambience
  mode (offline sounds, radio, live channels, YouTube, library). Each result's
  action is Play as ambience; choosing one replaces the layer and returns to the Mix.
- New station from scratch: a name, a pasted stream link or any Listen search
  result (radio, library, live channel, YouTube) as the start, and the mood
  choices. Stations can be deleted from their page, after a confirmation.
- YouTube in Listen: search through yt-dlp (no account or API key), with
  Tune in, Play as ambience and Open elsewhere. A truthful line in Listen and
  Preferences when yt-dlp is missing.
- Twitch: a "Set up Twitch to see live channels" entry that opens Preferences,
  and live channels (music and ASMR) listed once signed in.
- Starting something (entering a room, Tune in, Play as ambience, the mini player)
  opens Now at once with "Connecting to X…" and a spinner, disables the pressed
  control, and on failure shows a plain-words card with Try again and Back; the
  previous state stays intact.
- Mix: with no ambience the row reads "No ambience" with a Choose ambience
  button, and the level slider and Mute stay hidden until a source exists.
  Play as ambience shows a toast with Undo.
- `tests/probes/listening-o6-timing.py` times selection and audits GTK-thread work.
- A window smoke test in the package checks: the real window on a private Xvfb with
  fixtures shows Rooms, a preview, Listen, Now with the Mix, and Preferences. Each
  surface draws on its own; one that fails says so inline and the rest keeps working.
- A persistent "The room service isn't running" banner with Start again (which
  starts the idle service, never playback); meanwhile Now does not look live.
- Errors are plain sentences; the raw cause is behind Details (banners) or a Details
  button (toasts). Refusals and failures show at once, not behind another toast.
- Tune in with no room shows a named room with the last scene (or a default) and
  Choose a scene. Tune in over a room marks it Changed, with Save as my room.
- Browse rooms in the idle mini player and the narrow layout.
- Library appears after connecting Jellyfin, and World radio favourites on the
  Radio shelf, without a restart (the snapshot carries `config_generation`).

### Changed
- Sounds: the rain under distant thunder is now clearly audible between the
  rolls, and the six offline sounds are matched on A-weighted (perceived)
  loudness instead of raw RMS, so thunder is no longer far quieter than rain.
- The six offline sounds now sound like their names. Each is synthesized from the
  events that define it instead of a filtered noise bed: dense droplets and
  runnels for rain, a warm roar with crackles, pops and hiss for the fireplace,
  long irregular rolls over light rain for thunder, gusts that drive leaf rustle
  for forest wind, a swaying rumble with paired rail-joint clacks for the train,
  and unintelligible formant-shaped babble with cup clinks for the café. Still
  original procedural synthesis, CC0, with the same names and file names; levels
  are matched across the six. Descriptions were tightened to match.
- Scene loops look like what they show. The Midnight Library fire is a living
  flame behind the grate, with flicker, a few sparks and firelight on the
  hearth, and the grate no longer bends. Chimney smoke rises instead of
  swaying, clouds drift as one layer, and the Velvet Circuit candle and the
  Wizarding Valley lantern flicker as light.
- Scene polish. The Midnight Library fire now fills the firebox (taller, wider
  tongues, more heat) instead of being smaller than the painted flame, and the
  wall where the painted flame was removed keeps the stone's grain instead of a
  smooth smudge. Clouds in After Hours, Atomic Lounge and Wizarding Valley no
  longer tick every 10 seconds: the drift is now resampled without the step
  that appeared each time a copy passed zero shift. The unused fire `lick` key
  is gone. Scene tuning files are validated at load: an unknown or
  out-of-range effect parameter fails the asset build with a message naming the
  file, effect and parameter (`tests/test_listening_scene_tuning.py`). The four
  room videos change; the rigid-structure checks are unchanged.
- Each room names the structure that must not move: grates, frames, posts,
  rocks, figures and horizons. No effect can move it, and the build checks it.
  The room videos change as a result.
- One click on a room card previews it immediately (the double-click wait is gone);
  a quick second click, double-click or Enter still enters.
- Try again appears in a Mix row's menu only when that layer failed.
- Favourites, the World radio cache and Twitch channels are read off the GTK thread.

## [2.3.1] - 2026-11-18

First public release. The application had been developed privately; this is
its first standalone repository.

### Added
- The Listening Room app: Rooms, Listen and Now in one libadwaita window, with
  a mini player, a Waybar popover, MPRIS, and `listening-roomctl`.
- Eight rooms with reviewed art and muted scene loops, rendered at build time.
- Internet radio, Radio Browser discovery, YouTube Music links, Twitch channel
  layers, and optional Jellyfin, Music Assistant and ListenBrainz connections.
- Optional voice/instrumental estimates (MTG models, CC BY-NC-SA 4.0).
- Nix flake: `packages.default`, `overlays.default`, a dev shell, and
  `scripts/listening-dev.sh` for tests and GUI probes.

### Changed
- Source license is GPL-3.0-or-later; room art and scene inputs are CC0-1.0
  (AI-generated).
- The Jellyfin address is package configuration (`jellyfinUrl`); none is built in.
- The Twitch follows import needs a name; there is no default profile.
