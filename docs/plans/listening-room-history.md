# O19H: play history marks, and taste you can inspect and correct

Proposed 2026-12-06 (acceptance author). The last bullet of P4 in [the programme](listening-room-programme.md):
"History marks each play as chosen, played by a station, or chosen by someone else. Inferred preferences can be
inspected and corrected. 'From what I chose' uses chosen plays only." Its Decisions 1–5 are settled and are not
reopened here. O19H builds on O18M ([listening-room-mcp.md](listening-room-mcp.md)), which let other clients start
music on the desktop session. Since then the session cannot tell what the listener picked from what a station or an
agent put on.

## The outcome

- Every item that starts playing on the desktop session is recorded as a **play** with one **mark**: `chosen`,
  `station` or `someone_else`.
- The app derives **taste** from the chosen plays only: the artists the listener chose, and a "From what I chose"
  list.
- The listener can see all of it and correct it: change a play's mark, remove an inferred artist and restore it.
- The same reading and correcting works over MCP, with the `read` and `configure` grants, for a desktop the token
  names.
- History that a 2.11.0 state already holds is kept.

## Decisions: the ambiguities this plan settles

1. **A play is one item that started sounding as the session's music.** Pausing and resuming, a reconnect to the
   same item, and a start that failed are not plays. Atmosphere, the picture, chimes and presenter speech are not
   plays. Reason: taste is about music items, and a failed start says nothing about anyone's choice.
2. **A mark says who picked the item, not who pressed a button.**
   - `chosen`: the listener named the item or source in the request: a library item, a stream, a link opened as
     music, or an item queued with Play next into a running station.
   - `station`: the programme picked it in a run the listener started. That is every track of a station run,
     including the first one, the ones after a track ends, after Next and in a replay. A room's own music, which
     comes with entering the room, is also `station`.
   - Reason: the listener chose the station or the room, not the track. If those counted as chosen, "From what I
     chose" would mostly repeat what stations picked. When in doubt a play is never `chosen`: the listener can
     promote a play with one correction, while a wrong `chosen` quietly bends taste.
3. **`someone_else` is a play that arrives over the desktop link, and everything that follows it in the same run.**
   - Today the link is the only way another client or person reaches the session: the session socket accepts the
     listener's own user only, so the window, `listening-roomctl` and MPRIS are the listener.
   - The run stays someone else's through its station's later tracks and through Next, whoever presses it, because
     nobody at the desk named those items. It ends when the listener starts something.
   - Transport never changes whose run it is: a guest pressing Next in the listener's station gets a `station` play.
   - Whether the desk was idle makes no difference. Several listeners in one room wait for programme Decision 1.
4. **History lives on the desktop, and MCP reaches it through the link.** The service stores no history.
   - Reason: the history is the listener's, the desktop is where plays happen with or without the service, and
     programme Decision 5 keeps session state on the workstation.
   - Cost: O18M's closed link vocabulary grows from three ops to seven (see the contract). A compromised service
     could then read the history that may leave the machine and change marks and taste.
   - Limits that keep this acceptable: no op deletes anything; a correction made over the link is recorded with the
     client's name and the listener can reverse it; marks are one of three values; nothing local-only leaves
     (Decision 5 here). The settings, credentials, links and deletions that O18M kept out stay out.
5. **Programme Decision 4 applies to history.** A play of a source that may not leave the machine (a stream,
   YouTube, Twitch) crosses the link without its name, artist or station. It is still listed, with its id, time and
   mark, so the count is honest and the play can be corrected. "From what I chose" as sent over the link omits it.
6. **Old history becomes `station` plays, flagged `migrated`.** A 2.11.0 state holds station runs only, so `station`
   is what they were. Runs that an MCP client started in 2.10.0 or 2.11.0 cannot be told apart and are `station`
   too. None of it is taken for taste until the listener says so. `session.json` keeps its `station_history` and
   `station_memory`, so Recently played, Replay and station memory work as before and 2.11.0 can still read the
   state.
7. **Taste is small and exact.** It is the artists of chosen plays, counted by chosen plays, and the list of chosen
   items. Removing an artist is the listener's standing word: later chosen plays of that artist do not bring it
   back. Station selection does not change in O19H (Familiar still reads Jellyfin's favourites and play counts).
   Reason: an inferred preference the listener cannot fully see cannot be corrected, so nothing is inferred beyond
   what the interface shows.
8. **The interface says "taste", the window may say "preferences" in prose.** "Preferences" already names the
   settings dialog and a station's energy and familiarity settings.
9. **No new grant.** Programme Decision 5 fixes four grants. Reading history needs `read`, correcting needs
   `configure`, and both need a `desktop:` target the token names. Consequence: a token issued before O19H with
   `read` and a desktop target can read that desktop's history after the upgrade. The README must say so.
10. **The words in the window are fixed here**, because the probe and the listener both read them: "You chose",
    "Station", "Someone else", "I chose this", "A station played this", "Someone else chose this", "Not my taste",
    "Restore", "From what I chose", "Inferred from what you chose".

## The interface contract

Everything not stated here is the implementer's choice, including the file format and where the code lives.

### A play

`{id, time, mark, attributed, corrected, corrected_by, by, name, artist, station, may_leave, migrated}`

| Field | Meaning |
|---|---|
| `id` | opaque text, at most 100 characters, stable across restarts, not derived readably from the item |
| `time` | the session clock when the item started; a migrated play carries its run's time |
| `mark` | `chosen`, `station` or `someone_else`: what counts now |
| `attributed` | the mark the session gave it when it was recorded; never changes |
| `corrected` | true exactly when `mark` differs from `attributed` |
| `corrected_by` | null, or the name of the MCP client whose correction is in force; null also for the listener's own |
| `by` | for a play started over the link, the client's name, or null when the service named none; otherwise null |
| `name`, `artist` | the item's name and its library artist, or null |
| `station` | the name of the station whose run it belongs to, or null |
| `may_leave` | programme Decision 4 for the item's source (`station_engine.may_leave`) |
| `migrated` | true for a play made from pre-O19H history |

### Session actions

Over the session socket, as every other action:

- `history.list {limit?}` answers `{plays, total}`, newest first (plays recorded in the same instant keep their
  order). `limit` gives the newest; `total` counts all kept plays.
- `history.correct {id, mark}` answers `{play}`. An unknown id or a mark outside the three values is refused and
  changes nothing.
- `taste.list {}` answers `{artists, from_chosen, counts}`.
  - `artists`: `{id, name, plays, removed}` for every artist with at least one chosen play, and every removed
    artist. `plays` counts that artist's chosen plays. Artist names compare without regard to case.
  - `from_chosen`: one `{name, artist, play, may_leave}` per distinct chosen item, newest first, leaving out the
    items of removed artists. `play` is the id of its newest chosen play.
  - `counts`: the number of kept plays under each mark.
- `taste.correct {id, removed}` answers `{artist}`; `removed` is true or false. Anything else is refused.

### Storage

- In the session's state directory, beside `session.json`. The file is the implementer's.
- A correction is on disk when its action answers, not at shutdown.
- At least the newest 1000 plays are kept; removed artists are kept regardless.
- The first launch on a pre-O19H state migrates `station_history` once (Decision 6) and leaves `session.json`
  readable by 2.11.0.

### The link

Four ops join `play`, `transport` and `status`. Any other op is refused as before.

| Op | Args | Session action | Answer |
|---|---|---|---|
| `history` | `{limit?}` | `history.list` | `{plays, total}`, with Decision 5 applied |
| `taste` | `{}` | `taste.list` | `{artists, from_chosen, counts}`, with Decision 5 applied |
| `history.correct` | `{id, mark, client?}` | `history.correct` | `{play}`, with Decision 5 applied |
| `taste.correct` | `{id, removed, client?}` | `taste.correct` | `{artist}` |

- `play` gains an optional `client`. The link records it as the play's `by` when it is printable text of 1 to 64
  characters, and as null otherwise. Nothing in a `play` request can make the play anything but `someone_else`.
- `client` on a correction becomes `corrected_by`.
- The link checks argument types and values before it asks the session. A refused request gets `ok:false` and
  changes nothing.

### MCP tools

Each takes `target` (required) and declares its grant as O18M's tools do.

| Grant | Tool | Arguments | Answer |
|---|---|---|---|
| read | `list_history` | `limit?` (1 to 1000) | `{target, plays, total}` |
| read | `list_taste` | | `{target, artists, from_chosen, counts}` |
| configure | `correct_history` | `id`, `mark` | `{target, play}` |
| configure | `correct_taste` | `id`, `removed` | `{target, artist}` |

- The order of checks is O18M's: the grant, then the target, then the arguments, then the desktop.
- The service sends the link exactly the op's arguments, plus `client` set to the token's name on `play` and on both
  corrections. No tool argument can set `client`.
- A `station:` target, a desktop that is off, and a desktop that refuses the op (one from before O19H) give an error
  result. Nothing is kept on the service to apply later.

### In the window

- **History** (the page Listen opens from a History link, with "Back to Listen") lists the plays, newest at the top.
  A History link is on Listen whenever at least one play exists.
- Each row shows the play's name and one of "You chose", "Station" or "Someone else". A station row names its
  station, a someone-else row names its client when one is known, and a corrected row says "corrected".
- Each row offers the two other marks as "I chose this", "A station played this" or "Someone else chose this",
  as buttons or in the row's "More actions for …" menu. Using one sends `history.correct`.
- The page has a section "Inferred from what you chose": each artist with its count and a "Not my taste" button; a
  removed artist stays listed with "Restore".
- Listen shows a section "From what I chose" with the `from_chosen` items. With none, the section is empty or not
  shown.

## Acceptance

### A. Marks

1. **Every play is recorded, once.** Each started item becomes one play with the fields above. A failed start and a
   pause and resume add none. `history.list` is newest first with stable ids, honours `limit`, and keeps well over
   the old caps (60 plays in the check; the floor is 1000).
2. **Chosen and station.** A library item or a stream the listener picks is `chosen`. Every track of a station run
   the listener starts is `station`: the first, the next after a track ends, after Next, and in a replay. An item
   queued with Play next is `chosen` and the station's picks around it stay `station`. A room's own music is
   `station`.
3. **Someone else.** A `play` over MCP gives a `someone_else` play on the desktop, with `by` set to the client
   token's name, also when the desk was idle and nothing had ever played. The run's later tracks stay
   `someone_else`, through a track ending and through Next from either side. None of it enters taste.
4. **Not forgeable, not sticky.** No tool argument and no field of a link `play` request can make a play `chosen`
   or change `by`. A station or item the listener starts right after a guest's run is the listener's. A guest's
   transport in the listener's station leaves its plays `station`.

### B. Taste

5. **Chosen plays only.** `artists` holds exactly the artists of chosen plays with their chosen-play counts,
   however often a station played them. `from_chosen` holds exactly the chosen items, one entry each, newest first.
   `counts` matches the history.
6. **Correcting a mark.** `history.correct` changes `mark`, keeps `attributed`, sets `corrected`, and taste follows
   at once in both directions. Correcting back to the attributed mark clears `corrected`. No play is added or
   removed.
7. **Correcting taste.** `taste.correct` removes an artist: it leaves `from_chosen` and stays listed as removed.
   Later chosen plays of that artist, in any letter case, do not bring it back. Restoring counts every chosen play.
8. **Invalid corrections.** An unknown id, a mark outside the three values, a missing or mistyped field: refused,
   and the history and taste are byte for byte what they were.

### C. Storage

9. **Persistence.** Plays, marks, corrections and removals are the same after a restart and after a launch that
   follows a process that never closed. What the listener plays afterwards follows them: a removed artist stays
   removed and a corrected play still counts as corrected.
   - **9a. A damaged history is never destroyed** (revision 2026-12-09). When the history file exists at launch but
     cannot be read (cut short, not JSON) or is not a history (for example `{"plays": 5}`, or a list), the session
     starts and answers `history.list` and `taste.list`, and the file's bytes are still in the state directory:
     in the file itself or in a copy set aside. Later plays and launches do not destroy them either, and
     `session.json` keeps its old runs and station memory.
   - **9b. Text that cannot be written does not stop the history** (revision 2026-12-10). When a stored play holds
     text that is not valid Unicode (a lone surrogate such as `\ud800`), the session starts and answers
     `history.list`, `taste.list` and the snapshot; a later play and a later correction are on disk and there at
     the next launch; no answer carries text that cannot be encoded as UTF-8. The file's sound plays stay in the
     history, or the file's bytes stay in the state directory. Whether the session sets the file aside, drops the
     text or repairs it is the implementer's design.
10. **Migration without loss.** On a 2.11.0 state:
    - every track of every old run becomes one play, at its run's time, under its station, `station` and `migrated`;
    - no taste is inferred from them;
    - `station.recent`, Replay, station memory, settings and room volume are as they were;
    - a second launch migrates nothing again; corrections to old plays hold; new plays come first;
    - `session.json` still carries the old runs and station memory;
    - a state with no history, or with odd entries beside good ones, starts and loses no good track.

### D. MCP

11. **Tools and grants.** The four tools exist with the grants in the table, each requires `target`, and each read
    is one request to the granted desktop.
12. **Read cannot correct; configure can.** A token without `configure`, whatever else it holds, is refused both
    corrections with a refusal that names the grant, and nothing reaches the desktop. A `configure` token's
    correction reaches the desktop with the token's name as `client`, lands in the listener's history with that
    name as `corrected_by`, and the listener can reverse it. `configure` alone does not read.
13. **Targets, availability, arguments.**
    - A desktop the token does not name is refused and receives nothing. A `station:` target is unavailable.
    - An absent desktop is reported unavailable within 3 s, and a correction made meanwhile is not applied when it
      connects. A desktop that refuses the op gives an error result and the service carries on.
    - A malformed argument is refused on the service and nothing reaches the desktop.
14. **The link's vocabulary stays closed.** The four ops act as the table says. Ops that would delete, clear or
    reset, and corrections with wrong types or values, get `ok:false` and change nothing. Extra fields on a valid
    correction change only the mark. The link keeps running.
    - **14a. Every answer fits a frame** (revision 2026-12-10). `history` (without a limit and with any limit up
      to 1000) and `taste` succeed, and every frame the link sends is UTF-8 JSON of at most 1,048,576 bytes (O18M's
      frame limit, which does not grow for this), whatever the history holds: 1000 plays whose name, artist and
      station are as long as the session keeps them in CJK or emoji text, or a stored history whose names are
      5000 characters. `total` and `counts` stay true. An answer that cannot carry everything carries the newest:
      at least the newest 20 plays, chosen items and 20 artists, newest first. A text may arrive cut short, keeping
      at least its first 16 characters. How the answer is made to fit (a cap in bytes, fewer plays, shorter texts)
      is the implementer's design.
15. **Nothing local-only leaves.** No link frame, tool answer or log of the service or the link contains the name,
    id or address of a play whose source may not leave. Such a play is still listed, without its name, and can be
    corrected by id.
    - **Artists too** (revision 2026-12-09). An artist the listener's taste holds only through plays that may not
      leave does not exist for the link, listed or removed: the link's `taste` leaves it out, and `taste.correct`
      with its id answers exactly as it answers an unknown id and changes nothing. The answer to a
      `history.correct` on such a play carries no name, artist or station.

### E. In the window

16. **History shows and corrects marks.** As "In the window" says: reachable with only chosen plays, newest at the
    top, the mark in words, the station named, the two other marks offered, a correction sent and shown within 2 s,
    and "corrected" on a corrected row.
17. **Taste and "From what I chose".** The taste section lists the artists of chosen plays and no station artist.
    "Not my taste" and "Restore" send `taste.correct` and the row follows. "From what I chose" lists chosen items
    only, drops a removed artist's items, and is empty or absent when no chosen play is left.

### F. Documentation and the rest

18. **Documented.** The README explains the three marks, "From what I chose", the four tools by name, and that
    `configure` corrects while a `read` token with a desktop target reads that desktop's history.
    `CHANGELOG [Unreleased]` (or the first release after 2.11.0) describes the history marks and that they can be
    corrected. The programme's P4 notes that O19H shipped, with a link to this plan.
19. **Nothing else breaks.** The full suite and the acceptance probes show no new failures. In particular the O18M
    oracles pass unchanged: its hostile ops are still refused, and its link frames still carry no local-only
    locator.

## Where each criterion is checked

- `tests/test_listening_o19h_oracles.py` (runs in `scripts/listening-dev.sh test` and the package check; loopback
  only):

  | Class | Criteria | What is real |
  |---|---|---|
  | `Attribution` | 1, 2 | the controller over the session suite's fake player |
  | `SomeoneElse` | 3, 4 | `mcp_service.py serve`, `desktop_link.py`, the session socket server and the controller |
  | `LinkOnly` | 3, 4, 14, 15 | `desktop_link.py`, the session socket server and the controller; the service is O18M's fake |
  | `LocalOnlyOverTheLink` | 15 | as `LinkOnly`; the listener chose a local-only video that has an artist |
  | `Taste` | 5–8 | the controller |
  | `Persistence` | 9 | the controller, restarted and "crashed" on one state folder |
  | `DamagedHistory` | 9a | the controller, launched on a history file the test damaged |
  | `Migration` | 10 | the controller on a planted 2.11.0 `session.json` |
  | `McpTools` | 11–13 | `mcp_service.py serve`; the desktops are scripted fakes |
  | `McpEndToEnd` | 12, 13, 15 | everything, as `SomeoneElse` |
  | `Documentation` | 18 | the files |
  | `Oracle`, `OracleService` | – | self-tests: they pass before the feature exists |

- `tests/probes/listening-o19h-acceptance.py` (`scripts/listening-dev.sh acceptance OUT o19h`, judged against
  `tests/probes/expected/o19h.checks`): criteria 16 and 17 in the real window, and the room rule of criterion 2.
- Criterion 19 is the integration owner's full run.

The oracles reuse the fakes, the MCP client and the process runners of `tests/test_listening_o18m_oracles.py`. They
call these session actions to play: `online` (a library item), `music` (a stream), `station.save`, `station.start`,
`station.replay`, `station.play_next`, `layer` (Next), `transport` and `enter`.

## Ownership

- Acceptance author (independent): this plan, `tests/test_listening_o19h_oracles.py`,
  `tests/probes/listening-o19h-acceptance.py` and `tests/probes/expected/o19h.checks`. Owns the adversarial
  scenarios and records every criterion revision below. Never weakens a criterion to make it pass.
- Implementer (`feat/o19h`): everything under `src/`, README, CHANGELOG, the programme note and implementation
  tests. Owns the design inside the contract, the decomposition and repair.
- Integration owner (the coordinator): merges `test/o19h` together with the implementation (the suite fails on main
  until then), runs the full suite, the probes and the nix build, and releases.

## Escalate when

- A criterion conflicts with an existing guarantee: the session socket's peer check, O18M criteria 11 and 13, or
  programme Decision 4.
- The session cannot tell a link request from the listener's own without weakening the socket's peer check.
- Extending the link vocabulary (Decision 4 here) is not acceptable to the operator. The alternative keeps MCP
  corrections out of O19H and contradicts the outcome as briefed, so it is the operator's call.
- Decision 9's consequence is not acceptable: existing `read` tokens gain history reading. The alternative is a
  fifth grant, which reopens programme Decision 5.
- The probe reads the window differently from an implementation that meets criteria 16 and 17 as worded. The
  acceptance author revises the probe and records it; the implementer does not edit it.

## Known gaps

- **No deletion.** The listener cannot delete a play or clear the history yet, in the window or anywhere else.
  Removing the state file is the only way. This is a privacy gap worth its own small outcome.
- **Artists only.** Plays without a library artist (streams, videos) appear in "From what I chose" but give no
  artist preference, and no genre, mood or time-of-day preference is inferred.
- **Taste does not steer stations.** A station's Familiar and New settings still read Jellyfin's favourites and play
  counts, not this history.
- **Not checked by an oracle:** a link opened as music is `chosen` (it needs a resolver); Return and Resume make no
  new play; a reconnect makes no new play; the retention floor of 1000 (the check plays 60); the client's name on
  a someone-else row in the window (criterion 16 states it; the probe has no link); keyboard-only use of the
  correction controls.
- **Station streams** (O18S) have no history; a `station:` target reports unavailable.
- **Old MCP runs** from 2.10.0 and 2.11.0 migrate as `station` (Decision 6).
- **One listener.** "Another person" has no route but the link until rooms with several listeners exist.
- **The deployed service** is not probed for O19H. `tests/probes/listening-o18m-deployed.py` could gain the four
  tools once the service is redeployed.

## Results before implementation

- **On main (`6a920fa`).**
  - Unit oracles: 35 tests. The 4 self-tests pass and the 31 product checks fail, with no errors. Each failure names
    what is missing (the session action, the tool, or the document).
  - Probe: 6 pass (the premises P0–P2 and the three "ran without crashing" checks) and 20 fail.
- **Control.** A throwaway reference stub, not committed, passed all 28 non-documentation product checks and all 26
  probe checks. Then 25 deliberate violations were introduced into the stub one at a time, and each one failed at
  least one check. Among them: station plays counted as taste; an MCP play on an idle desk marked chosen; a guest
  run's later tracks marked station; a guest mark sticking to the listener's next station; a correction written
  only at shutdown; a removal not written; `read` allowed to correct; the target unchecked; the client named by a
  tool argument or a link field; an offline correction queued; migration keeping one track per run, marking old
  plays chosen, repeating on every launch, or emptying `session.json`; local-only names sent in history or in "From
  what I chose"; a later play restoring a removed artist; any mark accepted; a queued item marked station; a failed
  start recorded; a history capped at 40.
  - One of the 25 was missed on the first pass: the sticky guest mark. The check was strengthened before this plan
    was committed (the listener now starts a station straight after the guest's run). A correction written only at
    shutdown was caught by the end-to-end check alone, so `Persistence` now reopens the state right after the
    correction as well.
  - The probe was not run against deliberate violations.

## Acceptance revisions

### 2026-12-09, acceptance author: strengthening (source: independent review 2026-12-09)

The independent review of the implementation (`feat/o19h` at `2f40b02`) found two defects that the suite passed.
No criterion is weakened and no existing check is changed. Both sets of new checks are in
`tests/test_listening_o19h_oracles.py`, under "STRENGTHENING 2026-12-09".

1. **A damaged history file was overwritten (new criterion 9a).**
   - The gap: criterion 9 covered a restart and a launch after a process that never closed, and criterion 10 covered
     odd entries in a 2.11.0 `session.json`. No criterion said what happens when the history file itself is
     damaged, so nothing protected the listener's marks and corrections in that case.
   - The original failure on `2f40b02`: a history file cut short was replaced at launch by a new history (empty, or
     the 2.11.0 runs migrated again), and the old bytes were gone. `{"plays": 5}` stopped the session from starting.
   - The bar: criterion 9a. Whether the session sets the file aside or leaves it, and what the history holds
     afterwards, is the implementer's design.
   - The checks: `DamagedHistory`, four kinds of damage (cut short, not JSON, `plays` not a list, a list), and a
     migrated 2.11.0 state. The oracle finds the history file by a play's id and expects JSON; a history stored in
     another format needs the oracle revised.
2. **A local-only artist could be read and removed over the link (criterion 15, made explicit for artists).**
   - The gap: the checks for criterion 15 used a stream, which has no artist, so no local-only play ever reached
     the taste. Criterion 15 named plays, not the artists taken from them.
   - The original failure on `2f40b02`: with one chosen local-only play by an artist, the link's `taste.correct`
     with that artist's id (a hash of the name, so a client can test a guess) answered
     `{'name': <the artist>, 'plays': 1, 'removed': True}` and removed the artist.
   - The bar: the "Artists too" clause of criterion 15.
   - The checks: `LocalOnlyOverTheLink`. The listener chooses a local-only video that has an artist. `taste.correct`
     on it, both ways, listed and removed, must answer as an unknown id does and change nothing; `history.correct`
     on the play works and names nothing; no link frame or link log carries the artist or the item.
   - `LinkOnly`'s fixture moved unchanged to a base class, `LinkCase`, so both classes share it.

Results:

- **On `2f40b02`**: 39 tests, 6 failures, no errors. The 35 earlier tests pass. The failures are the four kinds of
  damage and the migrated state in `DamagedHistory` (four overwritten; `{"plays": 5}` ends the launch with
  `TypeError: 'int' object is not iterable`), and `test_taste_correct_cannot_reach_a_local_only_artist` (the link
  answered `ok: true` with the artist where an unknown id gets "That artist is not in your taste").
  `test_history_correct_on_a_local_only_play_names_nothing` passes there: that path was already right.
- **Control**: a throwaway repair on a scratch copy of `2f40b02`, not committed (the damaged file renamed aside at
  launch; `taste.correct` over the link limited to artists with a chosen play that may leave), passed all 39.

### 2026-12-10, acceptance author: strengthening (source: independent review 2026-12-10)

The independent review of the implementation (`feat/o19h` at `1be8781`) found that a full history can be too large
for the link to send, and that one unencodable character in the stored file stops the history. No criterion is
weakened and no existing check is changed. The new checks are in `tests/test_listening_o19h_oracles.py`, under
"STRENGTHENING 2026-12-10".

1. **A full history of long multibyte names does not fit a link frame (new criterion 14a).**
   - The gap: no check filled the history, and every fixture name was short ASCII. Names are capped in characters,
     so their size in bytes was never bounded.
   - The original failure on `1be8781`: after 1100 plays with CJK and emoji names (400 from a station with a long
     name, 700 chosen), `history {}`, `history {limit: 1000}` and `taste {}` over the link each answer
     `ok: false`, "Listening response is too large". A stored history of 1000 plays with 5000-character names
     loads as it is and fails the same three requests.
   - The checks: `HeavyNames.test_a_full_history_of_long_multibyte_names_fits_a_link_frame` (the normal record
     path; names of 200 and 5000 characters by turns) and
     `HeavyNames.test_a_stored_history_of_very_long_names_fits_a_link_frame`. Both measure every frame the real
     link sends to the O18M fake service. `HeavyNames.test_the_frame_limit_is_o18ms` is an oracle self-test: the
     limit measured against is `link_protocol.MAX_FRAME`, 1,048,576.
   - The stored-history checks find the history file and its record keys as `DamagedHistory` finds the file (by a
     play's id, name, artist and time in a JSON document); another format needs the oracle revised.
2. **A lone surrogate in a stored play stops the history (new criterion 9b).**
   - The gap: criterion 9a's kinds of damage were all files that cannot be read as a history. A file that reads
     well but holds text that cannot be written again was not covered.
   - The original failure on `1be8781`: with `\ud800` in a stored play's name the session starts, but the next
     play raises `UnicodeEncodeError` (the history cannot be saved); with it in a stored artist the launch itself
     raises `UnicodeEncodeError`.
   - The check: `LoneSurrogate.test_a_lone_surrogate_in_a_stored_play_does_not_stop_history`, for a name and for
     an artist.

Results (the oracle file run with `scripts/listening-dev.sh test test_listening_o19h_oracles` on scratch copies):

- **On `1be8781`**: 43 tests, 8 failures, no errors. The 39 earlier tests and the self-test pass. The failures are
  the three requests in each of the two `HeavyNames` checks and both fields of `LoneSurrogate`. A small request
  after the refused ones is answered: the link keeps running.
- **On `main` (`00d09e4`, before O19H)**: 43 tests; the five oracle self-tests pass, every product check fails as
  not implemented (the session has no `history.list`), no errors.
- **Control**: on `1be8781` the same link checks pass on histories that fit (63 recorded plays with 150-character
  multibyte names and a local-only stream; a stored history of 302 plays with 100-character names). No repaired
  implementation was built for this revision.
