# PH: phone pairing in the app, and the phone opens a page

Status: acceptance written (branch `test/ph`), implementation pending. Wave 4a of the roadmap
(`docs/plans/listening-room-roadmap.md`): O-PH0 "Phone pairing in the app", PHC-2 "the phone opens a page, by KDE
Connect or QR", and what O-PC still lacks. Builds on PHC (`docs/plans/listening-room-phone-continuation.md`), STS
(`docs/plans/listening-room-station-starts.md`) and O18S (`docs/plans/listening-room-stations.md`); everything those
plans' criteria say stays true unless a criterion here says otherwise.

## Why

The UX review of 2026-12-11 (`ux-review-2026-12-11/review.md`, top-10 problem 1, findings FL-2, MD-1, MD-5, flow F4)
found that the ambiance cannot leave the desktop for anyone but the person who set the service up by hand:

1. "Continue on phone" needs a hand-written `desktop-link.json` and a token file. Without them the dialog shows a
   command line ("give --service and --token-file, or write them to …/desktop-link.json").
2. Preferences > Phone and desktop > KDE Connect looks like "set up my phone" and has nothing to do with playing on
   the phone: it installs remote-control commands for the desktop room.
3. The phone gets a bare MP3 address to type or scan: no picture, no name, no controls. The room does not arrive.

Operator direction (2026-12-11, restated 2026-12-15): on the phone, "Continue on phone" is always allowed or
intuitively explained; no command-line text is ever shown to the listener. A later outcome (RPH) carries the whole
room; PH carries its music, its name and its still.

Roadmap decisions that bind PH: **D1** public radio goes to the phone as its own public address; **D2** a handoff is a
move, with "Also keep playing here" and "Bring back here"; **D3** KDE Connect shares the link to the paired phone, the
QR code is the fallback, the link opens a web player page, and there is no native app.

## Facts verified on main (`74ac876`)

Pairing and tokens today:

- The desktop finds the service only through `$XDG_CONFIG_HOME/listening-room/desktop-link.json`
  (`src/desktop_link.py:66` `config_path`, `:70` `configured`), which names the service and a token file. When it is
  missing, `configured` raises "give --service and --token-file, or write them to <path>" (`:84`), and
  `desktop_link._base` (`:603`) puts that sentence into what the dialog shows (`:610`,
  `src/next_phone.py:101` `PhoneDialog.failed`). A refused token says "Issue a new desktop token and save it in the
  token file" (`src/desktop_link.py:681`).
- The token file must be a regular file of mode 0600 (`src/link_protocol.py:175` `read_token`); the service address
  must be https, or http on loopback (`:160` `service_url`).
- The service issues tokens only through its own command, on its state directory: `listening-mcp token add NAME
  --desktop SESSION | --listener [--station ID] | --grants …` (`src/mcp_service.py:1431-1443`,
  `src/mcp_store.py:111` `add_token`). Three kinds exist (`src/mcp_store.py:181`): `client` (MCP), `desktop` (its own
  session's link, Play here and handoff), `listener` (station streams and nothing else). The store keeps a SHA-256 of
  each token, never the token.
- No request over the network issues or approves a token. Nothing in `src/` pairs a desktop with the service.
- Every route passes the reach rules first (`src/mcp_service.py:748` `reachable`: allowed addresses, no public
  tunnel, allowed origins), then a token of one kind (`:764` `authenticated`). Only the stream routes read a token
  from the query string.

The handoff today (PHC, shipped in 2.16.0):

- `POST /desktop/handoff` (`src/mcp_service.py:958`) puts the station on air as `handoff-<session>`, issues a
  listener token for that station alone (`src/mcp_store.py:150` `handoff_token`) and answers `{station, name, links:
  {full, music}, starts, skipped, same_programme}` (`src/mcp_service.py:1020-1022`). The links are
  `/stream/<station>/(full|music).mp3?token=…` (`:89` `STREAM_PATH`, `:907` `stream`). `GET /desktop/handoff`,
  `POST /desktop/handoff/next` and `DELETE /desktop/handoff` act on the desktop's own handoff with its desktop token
  (`:797`, `:834`, `:877`, `:1024`, `:1277`).
- The handoff body is `{station, item, position}`; nothing about the room goes with it
  (`src/desktop_link.py:468` `handoff_body`). The service's package holds the Python sources and the catalogue, no
  scene art (`nix/mcp.nix:42`), so the service has no picture of any room.
- A path under `/stream/` that is not a stream answers 401 without a listener token and 404 with one
  (`src/mcp_service.py:907-921`). There is no page.
- The dialog shows the `full` link as text and as a QR code, with a Full / Music only choice and "Also keep playing
  here" (`src/next_phone.py:45-167`); Now shows "Playing on phone" with Next, Stop and "Bring back here"
  (`:181-368`). Public radio goes by its own address, with no service and no token; YouTube, Twitch and private
  streams are explained before anything is attempted (`src/desktop_link.py:561` `public_radio`, `:572`
  `phone_offer`). The phone button shows whenever something plays (`src/next_window.py:543`, `:910`).

KDE Connect today:

- Preferences > Phone and desktop has a group "KDE Connect" that finds paired phones and installs room commands
  (`src/next_prefs.py:1267-1280`, `:1293` `find_phones`, `:1305` `install_phone`). `online_services.paired_devices`
  (`src/online_services.py:1405`) asks `kdeconnect-cli --list-available --id-name-only` (found on `PATH`) and changes
  no pairing. Nothing shares a link to a phone.

## Review adoption: what O-PC already has

| Review item | State on main | Evidence |
|---|---|---|
| O-PC A1 library music and public radio can go; YouTube and Twitch explained first | met | PHC probe L1-L5, LA1-LA5, R1-R3, R2b, Y1, Y2 (`tests/probes/expected/phc.checks`); PHC criteria 14, 15 |
| O-PC A2 "Playing on phone" with Next and Stop; Stop ends the service stream | met | PHC probe G3-G9, G13-G15; PHC criterion 18 |
| O-PC A3 an ended station can still go | met | PHC probe E1-E4, X1-X4, EG1-EG4, GX1-GX4; PHC criterion 19 as revised for STS criterion 15 |
| O-PC A4 a handoff pauses the desktop's music; "Bring back here" resumes at the reported position | met | PHC probe G10, G20, G21; PHC criteria 20, 21 |
| O-PC A5 the phone opens a page with the room's still and name | **PH builds it** | criteria 7-12, 20, 21 below (PHC-2 P1, P2, P4) |
| D3 KDE Connect share, QR fallback | **PH builds it** | criterion 19 (PHC-2 P3) |
| O-PH0 A1 pairing in Preferences without editing files | **PH builds it** | criteria 1-6, 13, 14, 17 |
| O-PH0 A2 not paired: "Set up phone"; no command-line text | **PH builds it** | criteria 15, 16 |
| O-PH0 A3 KDE Connect commands under "Control rooms from your phone" | **PH builds it** | criterion 18 |

Not in PH: the whole room on the phone (RPH); one "Play on" picker (MD-3; AMB owns the vocabulary and the place of
the control, and PH's controls must not preclude it); an "Open on phone" link for YouTube and Twitch (allowed, not
required: PHC criterion 15's words stay, see OQ3); Next or Stop on the phone's page (OQ2).

## Decisions (acceptance author; each says what reopens it)

- **PD1. A pairing is approved by the service's own command.** The desktop asks for a pairing over the network and
  shows a code; whoever administers the service approves that code with `listening-mcp pair approve CODE` on the
  service's state directory. This is the authority that issues every token today (who can write the state
  directory), so pairing adds no new way to obtain a token: asking grants nothing, and no request over the network
  approves. The review's "a code is shown and approved on the service" (MD-1, the Jellyfin Quick Connect pattern) is
  met without a sign-in on the service, which the service does not have. The app never shows the command; README
  does. *Reopens:* a wish to approve from a browser or a phone needs someone signed in on the service, which is an
  authentication change: escalate (OQ1).
- **PD2. What a listener token may read.** The page shows the station, the track and the listener count, so the
  listener token of a station may read that state of that station (`state.json`, criterion 8), the page and the
  room's still. This is named here so that it is not silent: it is what the stream already lets a listener hear,
  plus a count. It may change nothing: no Next, no Stop, no write (PHC decision D4 and PHC's "Escalate when" stay).
- **PD3. The room goes with the handoff, from the desktop.** The service has no scene art, so the desktop sends the
  room's name and its still when it hands over. How (in the body, or as a second request) is the implementer's
  design. Bounds: only the handing-over session's desktop token may set them; they are served only under
  `/stream/handoff-<session>/` to that handoff's listener token; they are gone when the handoff ends; the still is
  a still picture, never the moving scene and never a file path. Art may be published (operator, O13W).
- **PD4. No new prefix.** Everything PH adds on the service is under `/desktop/` or `/stream/`, which the service
  serves today. Nothing is added to the public listener (`--public-listen`).
- **PD5. Public radio is unchanged.** It goes as its own public address (D1; PHC criterion 15, probe R3: the service
  is told nothing about the radio). It is shared to the paired phone the same way a page link is; it does not use the
  service's page.
- **PD6. An older service still works.** A service that answers a handoff without `page` gets today's behaviour: the
  bare MP3 link and its QR code. Hand-written `desktop-link.json` set-ups keep working.

## Acceptance criteria

Numbers in *italics* are bounds the author set; the probe's header lists them again.

### On the service: pairing

1. **Asking grants nothing.** `POST /desktop/pair` with `{"name": "<the desktop's name>"}` and no token, from an
   address that may use the service (the same reach rules as every route: another origin and the public tunnel get
   403), answers 200 `{"code", "pairing", "expires_in"}`: a code for a person to read (6 to 12 capital letters and
   digits, dashes allowed between groups), a pairing secret of at least 22 URL-safe characters that is not the code,
   and an expiry of at most *600 s*. No token exists until the code is approved.
2. **Approved by the service's own command.** `listening-mcp pair list --state DIR` shows each pending pairing with
   its code and its desktop's name, never its secret. `listening-mcp pair approve CODE --state DIR` approves one;
   a code nobody asked for, an expired one or one already approved exits non-zero in words and issues nothing. No
   request over the network approves a pairing, whatever token it carries.
3. **Claimed once.** `POST /desktop/pair/claim` with `{"pairing": "<secret>"}` answers 200 `{"state": "pending"}`
   until the code is approved, then once 200 `{"state": "approved", "token", "session"}`, and after that a 4xx with
   `{"error"}` in words. The code, or any other secret, claims nothing (4xx). The token is in that one answer and
   nowhere else: not in the approval's output, the state directory (a digest only, as today), or the log.
4. **A desktop token, and nothing more.** The token is of kind `desktop`: its own handoff routes answer, MCP and the
   streams refuse it (401), `token list` shows it, `token revoke` ends it as any token. Its session is its own: a
   second desktop of the same name gets another session, never a live one's. `pair approve CODE --session NAME`
   names the session (an existing set-up whose MCP clients target `desktop:<session>`).
5. **Unpair.** `DELETE /desktop/pair` with a desktop token revokes that token: it is refused (401) within *5 s*, and
   its handoff ends as `DELETE /desktop/handoff` ends it. No other token and no request without one revokes
   anything.
6. **Bounded and quiet.** At most *16* pairings are pending at once, however many are asked; the service keeps
   answering. A body that is not a pairing (not JSON, a name that is not a string or is over 64 characters, over
   64 KiB) is refused with a 4xx. A name cannot put control characters into `pair list`. The log carries no issued
   token and no pairing secret.

### On the service: the page

7. **The handoff answers with a page.** The answer of `POST /desktop/handoff` gains `page`: an address on the same
   base as `links`, under `/stream/handoff-<session>/`, carrying the same listener token. `links` and everything else
   stay as PHC and O18S have them; the bare MP3 links keep working for players.
8. **A player page, not a bare MP3.** `GET` of that address with the listener token answers an HTML page (UTF-8,
   with a phone viewport) that names the room, the station and the track now playing, plays the station in an
   `<audio>` element on the `full` or `music` stream with a control to start it, offers both streams in words
   ("Music only" and with the presenter), and says how many listen. The values are in the served HTML, so the page
   is right without scripts; `state.json` beside the page answers the listener token with `{station, room, title,
   artist, listeners, playing}` so the page can follow changes (within *10 s*, not exercised by the probe). It
   plays in the phone browsers of O18S criterion 19 without a plug-in.
9. **The room's still.** When the desktop handed the room over, the page shows its still: a picture served by the
   service under `/stream/handoff-<session>/` to the listener token, at least *480 px* wide and at most *1 MiB*.
   Another room gives another name and another picture. Without a room (an older desktop) the page still works
   and shows no broken picture.
10. **Nothing private, nothing from elsewhere.** The page, its state and its still carry no desktop or client token,
    no library address or credential, no local-only source and no file path. The listener token appears only where
    a request needs it, never in the visible text. Everything the page loads or links to is the service's own, under
    the station's stream path: no other origin, no other route. The page is served `Cache-Control: no-store`, `Referrer-Policy:
    no-referrer` (its address carries the token), `X-Content-Type-Options: nosniff`, and a Content-Security-Policy
    that keeps it to the service's own origin. A room, station or track name cannot become markup.
11. **The same token, the same reach.** The page, state and still are refused with 401 without a listener token (no
    token, an unknown one, a desktop token in the header or the address) and with 403 for a listener token of
    another station. They are refused (401) within *5 s* of the handoff ending, being replaced or its token being
    revoked, as the streams are. The listener token gains nothing: the desktop routes and MCP refuse it (401), and
    under the stream path it can write, skip or stop nothing.
12. **Shared.** Several phones may open the page at once. Each is counted when it plays: with two listening,
    `state.json` reads 2 within *3 s* and the page says 2.

### On the desktop: pairing

13. **Paired in Preferences, without files.** The phone page of Preferences has a field for the service's address
    and a Pair control. Pair asks the service once, with this desktop's name and no token, and shows the code within
    *5 s* with words that say to approve it on the service. While it waits it asks for the claim (the secret in the
    body, never in an address or on screen), at least every *5 s* and at most twice a second, and stops when it is
    paired, cancelled or expired. Within *8 s* of the approval Preferences says the desktop is paired. Afterwards
    `desktop_link.configured()` names that service and a token file that holds the issued token, so "Continue on
    phone", Play here and the desktop link all work with no file edited by hand. The token is only in files of mode
    0600, not in `desktop-link.json`, and is never shown.
14. **Refused before it is sent, failed in words.** An http address that is not this machine is refused in words
    (https is needed) and nothing is sent to it. An address that cannot be reached, a service too old to pair, and
    a pairing that expired or was not approved are each said in words beside the control, and Pair can be pressed
    again.
15. **Not paired: "Set up phone".** While library music plays on a desktop that is not paired, the phone action is
    still there. It says "Set up phone" (the action itself, or what pressing it shows), and "Set up phone" opens
    Preferences on the phone page, where pairing is. Public radio needs no service: it still goes by its own
    address. Nothing shown is command-line text: no option, file name, path or command.
16. **A token the service refuses leads back to set-up.** When the service refuses this desktop's token (revoked, or
    the service's state was reset), the window says so in words and offers to set the phone up again; it never asks
    for a token file. When the service cannot be reached it says so in words, as PHC criterion 18 has it.
17. **Unpair.** Preferences shows that the desktop is paired, and with which service, and offers Unpair. Unpair asks
    the service to revoke the token (`DELETE /desktop/pair`, once, the token in the header) and removes it from
    this machine, also when the service cannot be reached; afterwards Pair is offered again and the phone action
    says "Set up phone".
18. **Two things, two groups.** The KDE Connect room commands sit in a group titled "Control rooms from your phone".
    Pairing for playing on the phone is a group of its own with its own title, and nothing in it installs commands.

### On the desktop: the link reaches the phone

19. **KDE Connect first, QR as fallback.** With one paired phone available (as `online_services.paired_devices`
    lists them), "Continue on phone" shares the link to it (`kdeconnect-cli --share <link> --device <id>`, once) and
    says in words that it was sent, naming the phone. With none (or no KDE Connect), it shows the link and its QR
    code as today and says why. When the share fails, it shows the link and QR code instead and says the phone was
    not reached. With several phones available it sends only to the one the listener chose (in Preferences, or when
    asked), never to all. Public radio's own address is shared the same way, and the service is still told nothing
    about the radio. KDE Connect is only asked which phones are available and to share: nothing pairs, rings or
    changes a phone or its commands.
20. **The link is the page.** When the service answers with `page`, the link shown, shared and in the QR code is the
    page; the Full / Music only choice may move to the page. With an older service (no `page`) the MP3 link is
    shown as before (PD6).
21. **The room goes with it.** Handing over from a room, the page the phone opens names that room and shows its
    still (criterion 9), from the real window through the real service. Nothing else about the desktop goes: no
    path, no scene file name, no token.

### Everywhere

22. **Documented.** README says how to pair (Preferences, then `pair approve` on the service) and that the phone
    opens a page, by KDE Connect or QR. `CHANGELOG [Unreleased]` names pairing in the app, the player page and KDE
    Connect sharing. The MCP plan's token table and the stations plan's interface contract name `POST
    /desktop/pair`, `POST /desktop/pair/claim`, `DELETE /desktop/pair`, the `pair` commands, and the page and
    `state.json` under `/stream/`.
23. **What shipped stays.** The PHC, STS and O18S oracles and probes pass as they do on main (`expected/phc.checks`,
    `expected/sts.checks`, `expected/o18s.checks`, `test_listening_phc_oracles`, `test_listening_o18s_oracles`).
    STS criterion 15 (no station ends after its seed) and PHC as revised for it are untouched: PH changes how a
    desktop is paired and what the link opens, not what is handed over or how it continues.

## What the oracles bind

The implementer owns the design. The oracles need these fixed points and nothing else.

- **Service routes.** `POST /desktop/pair` (`{"name"}` → `{"code", "pairing", "expires_in"}`), `POST
  /desktop/pair/claim` (`{"pairing"}` → `{"state": "pending"}` or `{"state": "approved", "token", "session"}`),
  `DELETE /desktop/pair` (desktop token → 200); the handoff answer's `page`; `state.json` relative to the page with
  the keys of criterion 8; the still is whatever `<img>` the page names (the one whose `alt` names the room, else
  the first).
- **Service commands.** `listening-mcp pair list --state DIR` (one line per pending pairing, as `token list`
  prints one per token), `listening-mcp pair approve CODE --state DIR [--session NAME]`; exit 0 on success, non-zero
  (not argparse's 2) with words otherwise. The probe asks about ten pairings from loopback within a few seconds
  before its flood of 60; a rate limit must allow that.
- **Page, read by meaning.** The served HTML is read as a reader gets it: its text, and `alt`, `title` and
  `aria-label` values. The listener count is a number next to "listening", "listeners" or the like; the stream
  choice says "Music only" and "presenter"; the control to start is `<audio controls>` or a button that says play,
  listen or start.
- **Desktop functions.** `desktop_link.configured()` returns `(service, token file)` after pairing, as now.
  `online_services.paired_devices()` and `kdeconnect-cli` from `PATH` are how KDE Connect is asked; the share is
  `kdeconnect-cli` with `--share <link>` (or `--share=<link>`) and the device's id or name among its arguments.
  The window finds the phone page of Preferences through `NextWindow.open_preferences()`.
- **Window, read by meaning.** The phone action on Now is a mapped button whose label or tooltip is "Continue on
  phone" or "Set up phone". "Set up phone" is a mapped, sensitive button with exactly that label or tooltip. The
  phone page is the Preferences page whose title contains "phone" or "device". The address field is a mapped
  editable whose title, placeholder or row title contains "address". Pair is a mapped, sensitive button whose
  label, tooltip or row title contains the word "Pair" (and not "paired phone", "Unpair" or "KDE Connect");
  Unpair likewise contains "Unpair" (a confirmation may repeat it). "Says X in words" is a new mapped text of at
  least three words; the fallback's reason mentions a paired phone or KDE Connect, and a sent link names the phone.
  Command-line text is an option (`--word`), a `.json` name, "token file", a file path, a
  command's name (`listening-mcp`, `kubectl`, `chmod`), or the words "command line" or "terminal", in any mapped
  text or tooltip; a link is not.
- AMB (roadmap D4) may rename the action or move it into "Play on". Then the acceptance author updates these
  readings and the PHC probe's together; the implementer does not.

## Oracles

- `tests/probes/listening-ph-acceptance.py`, run by `scripts/listening-dev.sh acceptance OUTDIR ph`; the target is
  `tests/probes/expected/ph.checks` (every check passes on the finished outcome). One run, three parts:
  1. the real service (`src/mcp_service.py serve` and its `token` and `pair` commands) on loopback with the PHC
     oracles' fake Jellyfin (`tests/test_listening_phc_oracles.py` `Rig`): S1-S16 (criteria 1-6), W0-W18 (criteria
     7-12);
  2. the real window on a private Xvfb (`tests/probes/o6_env.py`) with a fake service that speaks the routes above
     and a recording fake `kdeconnect-cli` first on `PATH`: U0-U5 (15), K1-K2 (18), P0-P9 (13, 14), H1-H8 (19, 20),
     X1-X4 (17), T1-T3 (16; after Unpair, with a desktop link written by hand, which keeps working);
  3. the real window against the real service: E0-E6 (criteria 9, 21);
  and DOC1-DOC3 (22), N1 (nothing in the run tried to leave this machine: `tests/netguard.py` is installed in the
  probe and its children, and every attempt is counted).
- Criterion 23 is the existing oracles, unchanged.
- **On main `74ac876`: 10 of 79 checks pass, 69 fail.** Passing: the premises W0 (a real handoff plays), U0, U1 and
  E0 (the real window hands library music in a room to the real service), and the guards W13 (the page path is
  refused without a listener token), W15 (the listener token gains nothing), W17 (an earlier handoff's address is
  refused after the next), U5 (public radio goes while not paired), T3 (an unreachable service is said in words,
  with no command-line text) and N1. Failing, as expected: no `/desktop/pair` (404) and no `pair` command (S), no
  `page` in the handoff's answer (W, E), the command-line sentence and path in the dialog (U2-U4), one "KDE Connect"
  group (K), no pairing in Preferences (P), and everything that needs a pairing (H, T1-T2, X). Run outputs:
  `_artifacts/listening-room/ph-2026-12/` (`main-run3/`, the committed probe; `main-run1/` and `main-run2/` are its
  earlier states).
- The probe's paired paths (H, T, X) cannot run on main as written, because main cannot pair. The author ran them
  once with a hand-written desktop link in place of the pairing (not committed; `selftest-paired/` in the artifact
  set) to see the harness itself work; the revision below says what that showed. As with PHC, the first
  implementation run is the probe's first positive run; a check that cannot pass for a harness reason is reported
  to the acceptance author, never adjusted by the implementer.

Author-set limits: `SHOW_S` 5, `APPROVED_S` 8, `POLL_GAP_S` 5, `POLL_MAX_HZ` 2, `REVOKE_S` 5, `COUNT_S` 3,
`STILL_MIN_PX` 480, `STILL_MAX_BYTES` 1 MiB, `PAIR_EXPIRES_S` 600, `PENDING_MAX` 16.

Not exercised by the probe (the reviewer and the integration owner check these): a real phone browser (the page's
scripts following `state.json`, autoplay rules, the lock-screen controls); the QR code's content; a pairing that
expires by itself; several paired phones; that only the handing-over session's desktop token can set the room
(PD3); Unpair while the service is away; keyboard and screen-reader use of the new controls; a real KDE Connect.
The integration owner's live check after deploy: pair a desktop from Preferences, approve it on the service, hand
a room to a real phone by KDE Connect and by QR, see the page with the room's still and hear it, then Unpair.

## Ownership

- **Acceptance author** (this plan, the probe, `expected/ph.checks`, `acceptance.manifest`'s `ph` line): owns the
  criteria, the oracles and their readings; revises them only with a dated entry below that keeps the original
  failure and its source.
- **Implementer**: owns design, decomposition, implementation, its own tests, and the documents of criterion 22.
  May not edit the probe, its expected list or the bounds.
- **Integration owner** (the coordinator): the target branch, the release, the cluster deployment and the live
  check. PH needs a new image of the service deployed, and nothing else on the cluster.
- **Independent review** before merge, as the repository requires; the token and page criteria (3-6, 10, 11) are
  its first reading.

## Escalate when

- **Anything on the cluster other than a new image of the service is needed**: a change to its exposure, DNS,
  ingress or routes (for example a route that matches paths more narrowly than `/desktop/` and `/stream/`), to its
  authentication provider, or anything on the public listener. Out of scope: stop and report.
- Pairing or the page needs a token to reach further than this plan names (PD1, PD2): an approval over the
  network, a listener token that skips, stops or writes, a desktop token that reads another session.
- A criterion here conflicts with shipped acceptance: PHC, O18S, or STS criterion 15 (no station ends after its
  seed; it supersedes PHC-1(a)). None is known: say which check, with its output.
- A probe could reach a real KDE Connect, the live session, the live configuration or the network (N1 fails, or an
  older probe starts sharing): stop and report to the acceptance author.
- A bound cannot be met for a reason outside the implementation (say which, with measurements). Bounds are not
  relaxed by the implementer.
- An operator-only action is needed, other than deploying the image and approving a pairing on the service.

## Open questions (with the author's recommendation)

- **OQ1. Who approves a pairing, and where?** (a) The service's own command, as PD1 (recommended now: no new
  authority, works for the one household that runs the service). (b) A page on the service where a signed-in
  person approves from a phone or browser: friendlier, and what a shared room (SHR) will want, but the service has
  no sign-in today, so it is an authentication change on the cluster. Recommendation: (a) in PH; decide (b) with
  RPH or SHR, where guests and several devices need it anyway.
- **OQ2. Next and Stop on the phone's page.** The review's flow F4 draws them on the page. A listener token cannot
  skip or stop (PHC decision D4, PHC "Escalate when"), and PH does not widen it, so the page has play, pause, level
  and the stream choice only; Next and Stop stay on the desktop's Now. Recommendation: decide it as its own small
  revision after PH (a handoff's listener token may press Next on its own handoff; Stop stays the desktop's), since
  roadmap D6 already makes Next a default guest right in a shared room. Until the operator decides, the probe's
  W15 holds the line.
- **OQ3. "Open on phone" for YouTube and Twitch.** With KDE Connect sharing in place, sending the original address
  to the phone is cheap and follows "prefer allowing over explaining". It is allowed in PH and not required: PHC
  criterion 15 (the words, and nothing sent to the service) stays the acceptance. Recommendation: let the
  implementer add it if it falls out of criterion 19; otherwise leave it to RPH.

## Acceptance revisions

- 2026-12-15, first issue, before any implementation. Criteria 7-12, 19 and 20 sharpen PHC-2's P1-P4 as its plan
  asked ("its author writes an oracle when PHC-2 starts"); P1's "the room's picture and its name" became criteria 9
  and 21 with PD3 (the service has no scene art); P2's "a revoked token gets no page within 5 s" is criterion 11;
  P4 is criterion 12. O-PH0 A1-A3 became criteria 1-6 and 13-18 with PD1.
- 2026-12-15, the probe's first runs on main `74ac876`. Run 1 stopped at P7: `link_protocol.ConfigError` is a
  `SystemExit`, which the probe did not catch; the probe now catches it (a harness repair, no check changed).
  Run 2: 10 pass, 69 fail, as listed under Oracles. Before run 3 the author moved the refused-token scenario after
  Unpair (an implementation may drop a refused token, which would have left Unpair nothing to do) and read W16's
  name as the service returns it; run 3 on main: the same 10 pass and 69 fail.
- 2026-12-15, harness self-check (not committed; `selftest-paired/` in the artifact set). With a hand-written desktop
  link to the fake service in place of the pairing, main sent the handoff with the token in its header (H1 passed),
  showed the bare MP3 link where the fake answered a `page` (H2 failed for that reason), asked KDE Connect for
  nothing (H3-H8 failed), answered the fake's 401 with "Issue a new desktop token and save it in the token file"
  (T1 and T2 failed on that sentence), and X3 found the token file still present. The fake `kdeconnect-cli` was run
  by hand: it lists the fixture phone, records a share's arguments and fails a share when told to. So the paired
  scenarios reach the window, the fake service and the fake KDE Connect; their passing paths are still unrun.
- 2026-12-15, harness revision: no probe reaches KDE Connect (source: the PH implementer's escalation on `feat/ph`;
  coordinator decision, option 1). Original failure: with criterion 19 built, every handoff asks `kdeconnect-cli`
  from `PATH`, so the older phc, sts and o18s probes called the machine's real `kdeconnect-cli` (14 times in a run),
  and `org.kde.kdeconnect` is activatable on a probe's private bus: a real phone could have received a share. The
  first issue's "Escalate when" named this case and left the older probes unguarded. Now a refusing `kdeconnect-cli`
  (`tests/probes/kdeconnect-refuse/`: it records its arguments in `OUTDIR/kdeconnect-stub.log` and exits 1) is first
  on `PATH` for every probe: `tests/probes/o6_env.py` puts it there for any probe that uses it, however it is run,
  and `scripts/listening-dev.sh` for every `probe` and `acceptance` child. The PH probe's recording fake still goes
  before it. The phc, sts and o18s probes gained the guard check KDE1 (the stub was asked for no share), listed in
  their expected files. Nothing in `src/` changed and no check was weakened.
- 2026-12-15, harness repair in the PH probe (source: the author's run on `feat/ph` 7ac5d4c: 77 of 79 passed).
  Original failures: H3 ("says why") read `['Also keep playing here', 'Continue on phone', 'Copy link', 'Looking for
  your phone…']` and H6 read `'Sending the link to Probe Phone…'`: the probe looked for the sentence the moment the
  link was on screen, while the window was still asking KDE Connect. Both now wait for the sentence within `SHOW_S`
  (5 s), the bound every other shown result has; the sentences required are unchanged.
