# O18S: station streams

Proposed 2026-12-06 (acceptance author). This is P2 of [the programme](listening-room-programme.md), roadmap row
O18S. The programme's Decisions 1–5 are settled and are not reopened here. O18M's service
([listening-room-mcp.md](listening-room-mcp.md)) already runs on appservice with a reach check, a token store and a
`station:` target that it reports as unavailable. O18S fills that target.

**The outcome.** An explicit action starts a saved station headless on appservice. The service mixes it and publishes
one programme as two audio streams, *full* (music and presenter) and *music only*. The owner's phones and other
devices play either stream in an ordinary player app over the LAN or WireGuard, after presenting a listener token.
On the desktop, "Continue on phone" hands the station that is playing to the service and shows a link and a QR code.
The phone that opens the link hears the same track at the place the desktop had reached. Playing the stream in the
car and on other phones (Android Auto, Jolla, offline programmes) is O19C. O18S must leave O19C nothing to change in
the stream.

## Decisions the programme left open

Each decision gives its reason. A runtime finding can reopen one through "Escalate when".

1. **The streams come from the O18M service, on the same name and port.** `listening-mcp serve` gains the stream
   routes. Reason: the reach check, the token store, the route and the network policy already exist and are
   tested there. A second listener would need a second copy of each. The mixing may run in child processes.
2. **The format is MP3 over plain progressive HTTP.** MPEG-1 Layer III, 44.1 or 48 kHz, two channels, a constant
   bit rate from 128 to 320 kbit/s, `Content-Type: audio/mpeg`, with no length and no end. Reason: it is the one
   format that every player in P2 and P3 accepts from a URL: VLC, the Android players that Android Auto can drive,
   Sailfish's stock player, and a phone browser that opens the link from a QR code. Ogg/Opus does not play on iOS or
   in several car players. HLS adds segment latency and a playlist to keep alive, for no gain on a LAN. A constant
   bit rate keeps a player's buffer estimate honest. A second format later is an addition, not a change.
3. **A listener presents a listener token, in the `Authorization` header or in the URL.** A listener token is a
   third kind of token beside O18M's client and desktop tokens. It can play streams and do nothing else. The service
   accepts it as `Authorization: Bearer TOKEN` or as the query `?token=TOKEN`. Reason: phone and car players take a
   URL and cannot set a header, so the URL has to carry the credential. O18M's rule "never in a URL" stays for client
   and desktop tokens: the query is read on stream routes only, and only a listener token is accepted there. What
   limits the risk of a token in a URL: it grants listening only, it can be scoped to one station, it is revocable by
   name, the service never logs a query string, and the route exists only on the LAN and WireGuard.
4. **Variant names are `full` and `music`.** The UI calls them "Full" and "Music only".
5. **`play` on `station:<id>` starts the saved station `<id>`.** This is the explicit action from an MCP client.
   The client needs the perform grant and the target, as O18M already checks. The answer gives stream paths without
   a token: starting a station and listening to it are separate rights.
6. **"Continue on phone" is a request from the desktop app to the service, with the desktop token.** The app posts
   the playing station, the playing item and its position to `POST /desktop/handoff`, as it already fetches Play here
   definitions from `GET /desktop/play`. The service starts the station there and answers with two links that carry
   a fresh listener token scoped to that station. Reason: the desktop token already names the session and already
   reaches the service from the app, and the link has to work on a phone that holds no token yet.
7. **The handoff does not touch the desktop's playback.** The programme says not to assume that a device can be
   started remotely, so the phone starts when the listener opens the link. If the handoff stopped the desktop
   first, the room would be silent until then. The listener stops the desktop when the phone plays.
   *Superseded 2026-12-11 by PHC decision D6 (`listening-room-phone-continuation.md`): a handoff is a move. The
   desktop's music pauses (the room, its scene and its ambience stay); "Also keep playing here" keeps it playing,
   and "Bring back here" on Now ends the phone stream and plays its track here at the phone's position.*
8. **One handoff per desktop session.** A new handoff from the same session replaces the earlier station and its
   link. Reason: one listener on several devices comes first (Decision 1 of the programme), and a link that was
   shown on a screen should not live longer than its use.
9. **A station with no listener stops by itself.** After `--idle-stop SECONDS` (default 900) with no listener, the
   station stops and a handoff link dies with it. Reason: an encoder that runs for nobody costs the cluster CPU
   for ever, and a forgotten handoff link should expire.
10. **On a station, pause belongs to the listener.** `transport` accepts `next` and `stop` on a station target.
    `pause` and `resume` are refused with words that say to pause on the listening device, because the programme
    says pausing stops only that listener's output.
11. **The presenter on the service is configured by environment**, as Jellyfin is: `PRESENTER_LLM_URL` and
    `PRESENTER_VOICE_URL` (and the existing `PRESENTER_LLM_TOKEN`, `PRESENTER_VOICE_TOKEN`). They speak the same two
    requests as the desktop presenter. On a station, a library item's own tags from Jellyfin (title, artist, album)
    count as captured metadata.

## Interface contract

The oracles call only what this section names. Everything else is the implementer's choice.

- **Service command.** `mcp_service.py serve` as in O18M, plus:
  - `--public-url BASE`: the base of the links that a handoff returns (in the cluster, the `https://` LAN name).
    Without it the links use the request's `Host` and `http://`.
  - `--idle-stop SECONDS` (default 900).
  - The environment may name `PRESENTER_LLM_URL` and `PRESENTER_VOICE_URL`. Library audio comes from
    `JELLYFIN_URL` under `/Audio/<item id>/…`, and the tracks of an album or playlist from Jellyfin's `Items`
    queries, with the token in a header. `ffmpeg` may be expected on `PATH`.
- **Listener tokens.** `mcp_service.py token add NAME --state DIR --listener [--station ID]...` prints
  `{"token": "…", "kind": "listener", …}` as its last line. With no `--station` the token may play every station.
  `revoke` and `list` work as for the other kinds.
- **Streams.** `GET /stream/<station id>/full.mp3` and `GET /stream/<station id>/music.mp3`.
  - The checks run in O18M's order: reach (403), then the listener token (401), then the station.
  - A valid token for a station that is not running, or a variant that does not exist, gets 404.
  - A running station answers 200 with `Content-Type: audio/mpeg`, `Cache-Control: no-store` and no
    `Content-Length`, and then MP3 frames from the current position until the station stops or the token is revoked.
  - The body begins at an MP3 frame (an ID3v2 tag may come first) and is nothing but whole frames after that. No
    metadata is interleaved unless the client asked for it with `Icy-MetaData: 1`.
- **Starting and stopping from MCP.**
  - `play {target: "station:<id>", station_id: "<id>"}` starts the station, or leaves it running if it already
    runs. It answers `{target, done: "play", status, streams: {full: PATH, music: PATH}, skipped: [...]}`. A
    `room_id`, or a `station_id` that differs from the target, is an error result.
  - `transport {target, action: "next"|"stop"}`. `stop` ends the station and every listener's stream.
  - `session_status {target: "station:<id>"}` answers `{target, available, status, streams, skipped}` while the
    station runs. `status` has `playing`, `station` (its name), `title`, `item` (the Jellyfin id of the track now
    playing), `position` (seconds into it) and `listeners` (a count). When the station is not running it answers
    `{target, available: false, reason}`.
  - A station that cannot start (no source may leave, the library cannot be reached, no playable track) is an
    error result that says `unavailable` and why.
  - `create_station` and `update_station` accept an optional `presenter` (`{enabled, budget: {every_tracks,
    max_seconds}}`, the app's own shape) and `end_policy` (`stop` or `repeat`).
  - `skipped` lists every source that may not leave, as `{source_id, name, reason}`, with a reason in plain words.
- **Handoff.** `POST /desktop/handoff` with a desktop token and a JSON body of at most 64 KiB:
  `{"station": {name, sources, presenter?, end_policy?, generation?}, "item": {"provider": "jellyfin", "id": "…"},
  "position": SECONDS}`. `item` and `position` are optional. `generation` is `{"kind": "collection"|"audiomuse"}`
  (absent means collection; PHC). An `audiomuse` station continues after its listed tracks with similar music
  (AudioMuse-AI, then Jellyfin's Instant Mix) and ends with a reason in words only when nothing new is found.
  - The app sends only sources that may leave (library references). It names no local-only source in the request.
  - The answer is 200 with `{"station": ID, "name", "links": {"full": URL, "music": URL}, "starts": {"item",
    "position"}, "skipped": [...]}`. Each link is `BASE/stream/ID/VARIANT.mp3?token=…`.
  - The token in the links is a listener token for that station only. `token list` shows it under the name
    `handoff-<session>`, and it can be revoked by that name.
  - The station starts at `item`, `position` seconds in, and its clock runs from the request. If `item` is not in
    the station or `position` is past its end, the station starts at its next track and `starts` says where.
  - If nothing in the definition may leave, the answer is 409 with `{"error", "skipped"}` and nothing starts.
  - `DELETE /desktop/handoff` stops this session's handoff station and its link.
  - `GET /desktop/handoff` (PHC D4) answers `{"station": "handoff-<session>", "available": true, "status": {...}}`
    with the station status keys while it is on air (`listeners` counts every open stream of both variants), and
    `{"station", "available": false, "reason"}` with the reason in words after it ended or before any handoff.
  - `POST /desktop/handoff/next` (PHC D4, body `{}` or none) moves this session's handoff to its next track for
    everyone listening and answers its status.
  - All four routes act on `handoff-<session>` of the desktop token's own session only, with the token in the
    `Authorization` header; listener, client and query-string tokens are refused.
  - Since PH (`listening-room-ph.md`) the body may carry `"room": {"name"}` (at most 100 characters), and the
    answer gains `"page"`: `BASE/stream/ID/?token=…`, a player page for a phone, with the same listener token.
    `GET` of the page, of `state.json` beside it (`{"station", "room", "title", "artist", "listeners",
    "playing"}`) and of the room's still (the page's `<img>`) pass the stream routes' checks: reach, then a
    listener token (401), then its station (403), then 404 when the station is not on air. The token reads them
    and changes nothing. `PUT /desktop/handoff/still` (a JPEG or PNG of at most 1 MiB, the session's own desktop
    token) sets the still of that session's handoff; the room and the still are gone when the handoff ends.
  - The desktop token itself comes from pairing: `POST /desktop/pair`, `POST /desktop/pair/claim`,
    `DELETE /desktop/pair` and the commands `pair list` and `pair approve CODE` (the MCP plan's token rules).
- **On the desktop.** While a station plays, the Now page has a button whose label or tooltip is "Continue on phone".
  - Pressing it sends the handoff and shows the link as text and a QR code of the same link, dark on a light
    ground so that phone cameras read it.
  - It offers both variants as "Full" and "Music only", and says the phone hears the "same programme".
  - If the service is not configured or cannot be reached, or nothing playing may leave this machine, it says so in
    words and shows no link.
  - The app uses the service and token file of `desktop-link.json`, as Play here does.

## Acceptance

Numbers in *italics* are bounds the acceptance author set. They are listed again in the oracle file's header.

### A. Reach and authentication

1. **No new route.** The streams are served by the O18M service on its LAN name. Nothing in O18S adds a public
   route, a listener on another port or an allowlist entry. The public exposure guard still passes.
2. **Outside the allow-list, refused.** A stream request or a handoff with a Cloudflare header, from a client
   outside `--allow`, or (behind a trusted proxy) with a forwarded address outside it gets 403 whatever its token.
   The answer carries no audio.
3. **No listener without a listener token.** A stream request is refused with 401 (or 403 for a token scoped to
   another station), and carries no audio, in each of these cases:
   - no credential, a scheme other than Bearer, or an unknown token;
   - a client token, even one with every grant and this station as its target;
   - a desktop token;
   - a revoked listener token.

   The refusal is the same for a station that runs and one that does not. A listener token is refused on `/mcp`,
   on the desktop link and on the handoff. `?token=` is read on stream routes only: a client token in a query on
   `/mcp` is refused.
4. **Revocation stops the stream.** After `token revoke NAME`, every open stream of that token ends within *5 s*, and
   its next request gets 401. Other listeners of the same station keep playing. Adding the name again issues a new
   token, and the old one stays dead.
5. **Tokens stay secret, and one socket listens.** No file in the state directory and no log line contains a
   listener token, including one that arrived in a URL. While a station runs, the service and its children own no
   listening socket except the service's own port, or one bound to loopback.

### B. The stream

6. **A format phone players accept.** As Decision 2 and the contract say. Every frame in a capture has the same
   version, layer, sample rate and channel mode, and a bit rate of 128 to 320 kbit/s. The first frame starts within
   the first *4 KiB*, and the capture decodes without an error.
7. **Started explicitly, headless.** Nothing streams until `play` or a handoff. `play` with the perform grant and the
   target starts it. `session_status` then reports `available` with the track and position that a listener
   actually hears (the position within *3 s*). A second `play` does not restart it. `stop` ends the listeners'
   streams within *5 s*, and `pause` is refused with no effect. No desktop link receives a request.
8. **Join live, in real time.** A listener's audio starts within *5 s* of the request, at the station's current
   position (within *3 s*), never at the start of the track. Audio arrives at the speed it plays: over *20 s* a
   listener receives between 16 and 26 s of audio. A listener that stops reading does not slow another listener
   down, and when it reconnects it hears the station's current position.
9. **A track change does not break the stream.** Across at least two track changes, the connection stays open and
   the frames stay contiguous in one format. Silence (below −50 dBFS) never lasts longer than *1.0 s*, and bytes
   never stop arriving for longer than *3 s*.
10. **Two variants, one programme.** With a presenter enabled:
    - the full variant carries the presenter's speech between tracks;
    - the music-only variant carries none of it, at any moment;
    - during the presenter's slot the music-only variant is not silent (criterion 9's bound holds on both);
    - both variants play the same tracks in the same order, and each track starts within *2 s* of the same moment in
      both. The measured offset is reported by the oracle and by the deployed probe.
11. **The presenter never delays the music.** With the language or voice service missing, slow or answering
    nonsense, both variants keep to criterion 9 and the music-only variant still carries no speech.
12. **Sources that may not leave are skipped, visibly.** A station with library and local-only sources streams
    the library ones. `play`, `session_status` and the handoff answer list each skipped source with a reason.
    The service never requests a local-only source's URL. A station with nothing that may leave does not start:
    it answers `unavailable` with the reason, and its stream answers 404.
13. **Idle stations stop.** With no listener for `--idle-stop` seconds a station stops. A listener that is connected
    keeps it running. A station with `end_policy: stop` ends after its last track, and its listeners' streams end.

### C. Continue on phone

14. **The handoff starts the station and returns working links.** With a desktop token, `POST /desktop/handoff`
    answers as the contract says. Both links play with no other credential, on the base that `--public-url` names.
    The token in them plays that station only and appears in `token list` as `handoff-<session>`. A client token
    or a listener token on the handoff is refused with 401.
15. **It resumes at the right place.** A listener that opens the link *T* seconds after the handoff hears the handed
    item at `position + T`, within *3 s*. An item that is not in the station, or a position past its end, starts
    the next track instead, and `starts` says so.
16. **A newer handoff replaces the older.** After a second handoff from the same session, the first link's streams
    end within *5 s* and its token is refused. `DELETE /desktop/handoff` does the same, and so does the idle stop.
17. **A handoff cannot make the service fetch anything else.** Whatever the definition contains (a library source
    with a `url`, a link source, a `resolver`, an item id with a path in it, fallbacks), the service requests
    nothing except Jellyfin's own API for well-formed item ids. It answers 400 or 409, or skips the source.
18. **On the desktop.** In the real window, with a library station playing:
    - Now shows "Continue on phone", and pressing it shows a link and a QR code within *5 s*;
    - the link shown is one the service returned, and "Music only" is offered beside "Full";
    - the words say "same programme" and never "in sync";
    - the request carried the playing item and its position (within *3 s*), and no local-only source or setting;
    - the desktop's music keeps playing, and no session action stops, pauses or changes it (*superseded 2026-12-11
      by PHC criteria 20 and 21: the handoff pauses the desktop's music; probe check H8 is a recorded known
      failure*);
    - with no service configured, with the service down, or with a station that may not leave, the window says why
      and shows no link.

### D. On appservice, and nothing else breaks

19. **Deployed.** From a LAN host and from a WireGuard peer, the deployed probe passes: the refusals of criteria 2
    and 3, the format of criterion 6, the pace of criterion 8 and the contiguous frames of criterion 9 hold against
    the real name, the Gateway carries a stream for *30 minutes* without a break, `stop` ends it, and the name does
    not resolve in public DNS. By hand:
    - the QR code is scanned with a phone, and the stream plays in a player app and in the browser, in both
      variants, at the place the desktop had reached;
    - revoking the phone's token ends its stream within *5 s*.
20. **Existing guarantees hold.** The O18M oracles pass unchanged. Browsing, composing and the handoff never start
    sound on the desktop. The full suite and the acceptance probes show no new failures.
21. **Documented.** The README covers station streams, the listener token, both variant URLs and "Continue on
    phone". `CHANGELOG [Unreleased]` names them. The programme's P2 notes what O18S shipped, and its P4 note no
    longer says a `station:` target is unavailable.

## In this repository, and on appservice

- **Oracles** (`tests/test_listening_o18s_oracles.py`, netguard: loopback only) cover criteria 2–17 and 21.
  - They run the real `src/mcp_service.py serve` on 127.0.0.1 with real `token` commands, and listen as a phone
    would.
  - The library is a fake Jellyfin that serves synthetic tracks. Each track has its own steady tone, plus a tone
    that rises with the position in the track, so a capture says which track is playing and where.
  - The presenter is a fake language service and a fake voice service. The voice answers with a tone that occurs
    nowhere in the tracks, so its presence is speech.
  - Captures are decoded with `ffmpeg` and measured with numpy.
  - On main the self-tests pass, and every product check fails with a message that names what is missing.
  - Before handing over, the author ran the suite against a throwaway reference stub, which is not committed.
    The stub passed every product check. Then ten deliberate violations were introduced one at a time, and each
    one failed its check: speech leaking into music only at −20 dB, 1.5 s of silence between tracks, a burst of
    old audio on joining, revocation not applied to open streams, a planted clip broadcast, a handoff source's URL
    fetched, the music-only variant 3 s late, the token logged with the URL, the station scope ignored, and a
    station that waits in silence for the presenter.
- **GUI probe** (`tests/probes/listening-o18s-acceptance.py`, in `acceptance.manifest` as `o18s`, judged against
  `expected/o18s.checks`) covers criterion 18 in the real window, against a fake service on loopback.
  Against a throwaway window hack (not committed) all 23 checks passed, and five violations each failed their
  check: a local-only source sent, a position 30 s off, the desktop paused, no QR code, and the words "in sync".
- **Deployed probe** (`tests/probes/listening-o18s-deployed.py`) covers criterion 19. The integration owner runs it
  from a LAN host and from a WireGuard peer after the appservice change. It is not part of the suite or the
  manifest.
- Criterion 1 is the appservice repository's exposure guard. Criterion 20 is the integration owner's full run.

## Ownership

- **Acceptance author (independent):** this plan's criteria, the three files above and `expected/o18s.checks`. Owns
  the adversarial scenarios and records every criterion revision below. Never weakens a criterion to make it pass.
- **Implementer (`feat/o18s`):** everything under `src/`, `nix/`, `flake.nix`, README, CHANGELOG, the programme and
  roadmap notes, and implementation tests. Owns the design inside the contract, the decomposition and the repair.
  The image may gain `ffmpeg`. It still has no GTK and no models.
- **Integration owner (the coordinator):** merges `test/o18s` with the implementation, runs the full suite, the
  acceptance probes and `nix build .#listening-hub .#listening-mcp-image`, and releases. Also owns the appservice
  change (the image, the presenter environment, `--public-url`, CPU and memory for the encoder, the route's stream
  timeout) and the deployed probe run.

## Escalate when

- The Gateway cuts a long response, or buffers it, and route timeouts cannot fix that.
- A target player cannot play an MP3 stream from a URL that carries the token in its query. The fallbacks (HTTP
  Basic credentials, a playlist file, another format) are changes of contract.
- The service cannot mix and encode two variants in real time within the pod's limits.
- The presenter's services cannot be reached from the cluster. The full variant then equals music only, and that
  must be said in the release, not hidden.
- A criterion conflicts with an existing guarantee: O18M's token rules, Decision 4, or preview silence.

## Operator inputs

- For the deployed probe: a listener token, a second listener token revoked before the run, a client token with
  perform and the target of a saved library station, and a phone on the LAN or WireGuard. Revoke them after the run.
- Whether the presenter's language and voice services are reachable from the cluster, and their addresses.

## Known gaps

- **Pause on the phone is the player's own.** After a pause most players reconnect and rejoin live, but some play
  from their buffer first. The oracles check the service's side: a reconnect is live.
- **A stalled connection is not measured.** A listener that stops reading without closing is covered only by
  "another listener is not slowed". How much the service buffers for it is not bounded by a check.
- **The QR code is not decoded by the probe.** The probe checks that a QR picture and the link text are shown. The
  scan itself is the manual step in criterion 19.
- **The offset a person hears between two devices** includes each player's buffer, often several seconds. The
  2 s bound is at the service's edge, which is why the UI may say "same programme" and not "in sync".
- **No Android Auto, Jolla, screen-lock, network-change or offline checks.** Those are O19C.
- **A token in a URL can end up in a player's history** on the phone. Scoped handoff tokens and revocation limit
  that. They do not remove it.
- **Atmosphere and room sound are not part of a station stream.** The stream is the station's music and its
  presenter.

## Revisions

### 2026-12-06, acceptance author: first issue

- Criteria 1–21 as above, written before any implementation existed. Oracle results on main are in the oracle
  file's header and in `expected/o18s.checks`.
- O18M's criterion 9 ends with "a `station:` target reports unavailable until O18S". O18S supersedes that line.
  Its oracle (`test_station_target_unavailable_until_o18s_and_grant_first`) is unchanged and must still pass: its
  fixture library has no playable track, so the station cannot start, and the contract above requires that answer
  to say `unavailable`. The grant is still checked first.

### 2026-12-08, acceptance author: two harness repairs (source: the implementer's report on `feat/o18s`)

No criterion and no bound changes. Neither item is a product defect. Details, the original failures and the
measurements are in the header of `tests/test_listening_o18s_oracles.py` and in the note on `free_port` in
`tests/test_listening_o18m_oracles.py`.

- **Criterion 10, "tracks start together".** The oracle named a track from a single quarter second whose largest
  peak held 8% of the power, with no correction for noise. A broadband presenter bed (brown noise up to 500 Hz)
  read as a track in 4.7% of its quarter seconds, and one such reading just before a true start moved that start
  up to 2.5 s earlier in one variant, so about 2 of 8 concurrent runs broke the 2 s bound. Now the tone must stand
  above the noise beside it for three quarter seconds in a row. The 2 s bound and the timing precision are
  unchanged. `BedOracle` proves it on brown and pink beds up to 1 kHz, with negative controls for starts that
  really differ by more than 2 s. The implementation does not need a bed under 200 Hz to pass.
- **Port allocation in the shared helper.** `free_port` gave a port back to the kernel before the service bound
  it, so rigs that started together could share one ("Address already in use", `initialize ... HTTP 401`). It now
  reserves each port for the life of the process, across threads and across oracle processes. O19O's suite uses
  the same helper and gets the repair with it.

### 2026-12-09, acceptance author: Jellyfin authentication, JF1 (source: deployed 2.13.0)

No criterion and no bound is weakened. A product defect that the oracle's fake could not see.

- **Original failure.** On deployed 2.13.0 no station could start: the service asked Jellyfin for the tracks with
  the legacy `X-Emby-Token` header (`src/station_stream.py` `Library._request`), and the live Jellyfin, which has
  legacy authorization disabled, answered 401 (also to `?api_key=`). It answers 200 to `Authorization: MediaBrowser
  Client="...", Device="...", DeviceId="...", Version="...", Token="<key>"`.
- **Gap.** `FakeLibrary` answered any request without looking at the credential.
- **Original binding.** Criterion 7 ("`play` with the perform grant and the target starts it") and the contract:
  "Library audio comes from `JELLYFIN_URL` under `/Audio/<item id>/…`, and the tracks of an album or playlist from
  Jellyfin's `Items` queries, with the token in a header." The header is now named: `Authorization: MediaBrowser
  ..., Token="<key>"`, and the key is in no URL.
- **Changed and new checks** in `tests/test_listening_o18s_oracles.py`: `FakeLibrary` answers 401 unless the request
  carries that header with the service's key (the helpers are O18M's; see the 2026-12-09 revision in
  `listening-room-mcp.md`). `test_library_refuses_what_jellyfin_refuses` holds the controls.
  `test_c07_the_library_is_asked_as_jellyfin_requires` (scenario `library auth`) checks the track list and the audio
  fetch separately, and that a listener hears the library. Every other product scenario plays a library station, so
  on main c506f3c (2.13.0) all of them fail until the service authenticates.

### 2026-12-11, PHC implementation: phone continuation (`docs/plans/listening-room-phone-continuation.md`)

- Decision 7 and criterion 18's "the desktop's music keeps playing" are superseded by PHC D6 (a handoff is a move;
  criteria 20 and 21). Public radio goes to the phone by its own public address (PHC D3, criterion 15), which
  supersedes criterion 18's L1 answer for radio. The probe checks H8 and L1b are recorded as known failures (L1a stays a pass, see below) in
  `tests/probes/expected/o18s.checks` by the PHC acceptance author.
- The interface contract names the handoff's `generation`, `GET /desktop/handoff` and `POST /desktop/handoff/next`
  (PHC D4). No token gains reach beyond its own session's handoff.
### 2026-12-11, PHC acceptance author: how criterion 18 reads beside PHC (source: the PHC implementer's escalation)

- Probe check H9 ("the window asked the service for nothing else") covers the interval from pressing "Continue on
  phone" until its dialog is dismissed: while the dialog shows the link, the handoff is the window's only request.
  The PHC outcome (`listening-room-phone-continuation.md`, criterion 18) adds Now's reading of `GET /desktop/handoff`
  after the dialog closes; that is not a request "while handing off". The check is unchanged.
- PHC supersedes H8 (its decision D2: a handoff is a move, so the desktop's music pauses) and L1b (its decision D1:
  public radio shows its own public address and QR code). L1a stays: the radio dialog still says in words why the
  radio is not streamed by the service. Decision 7 above and criterion 18's "the desktop's music keeps playing" are
  superseded by PHC's D2; the implementation's documentation updates them (PHC criterion 16).

