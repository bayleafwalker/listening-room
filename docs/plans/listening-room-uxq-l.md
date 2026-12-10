# UXQ-L: launch links and the Listen page tell the listener what happened

Status: acceptance written (2026-12-10), implementation not started.
Owner of this document and of its oracles: the independent acceptance author. Implementers own the design of the
fixes; they do not edit the criteria, the oracle suite, the probe or its expected list.

## Source

The exploratory test of 2026-12-10 against main `f57355c` (release 2.14.0):
`/projects/dev/_artifacts/listening-room/exploratory-2026-12-10/findings.md` (LC-1, LC-2, LC-4, LC-5) and
`findings-listen.md` (L1 to L9), with logs in `logs/` and screenshots in `shots/` of that artifact set. The
reproduction probes are on branch `explore/uxq` (`tests/probes/uxq/`). Each finding reproduced twice there, and
again in this outcome's probe on `f57355c`.

The setup everywhere: empty configuration (no Jellyfin, Music Assistant, Home Assistant, Twitch, ListenBrainz), a
throwaway HOME, the real window on Xvfb, the real session controller, fake players.

The room-state findings of the same test (UXQ-01 to UXQ-09, LC-3) belong to outcome UXQ-S.

## Words

- **Told / says**: text the listener can see in a window that is on screen, where they are looking: a toast, a
  banner, a dialog, a note on the page. A message on a hidden window, or only on stderr, tells nobody.
- **Launch**: `listening-room ARGUMENTS`, whether the app was running or not.
- **The link's sheet**: the "Add a link" sheet that names a link and offers what can be done with it.

## Criteria

Each criterion states what the listener must see. Where a finding offered alternatives, the first one stated is the
one that keeps the listener best informed; the others named are accepted too. Nothing else is.

### Launch links

1. **A Play here link works (LC-1).** `listening-room 'listening-room://play?station=ID'` or `?room=ID`, with the
   app running or not, never ends in silence.
   a. When the Listening Room service resolves the link, the window asks "Play NAME?", naming what the link stands
      for; nothing plays before the listener answers; choosing Play enters it.
   b. When it cannot be resolved (no service configured, the service refuses, the link names nothing), the window
      says the link could not be opened.
2. **A launch link is never dropped silently (LC-2).**
   a. A link launched while a dialog is open (Preferences, Keyboard shortcuts, Add a link, Other players, About)
      is shown at once or as soon as that dialog closes. Accepted instead: the listener is told at once that a link
      arrived and how to open it.
   b. When the very first launch of the app carries a link, the link is shown at once or after the doorway is
      skipped or finished. Accepted instead: the listener is told, as in (a).
3. **`--mini LINK` is answered where the listener is (LC-4).** With only the mini player on screen, the link's
   sheet appears in a window that is on screen (the main window is shown for it, or the mini player handles it).
   Accepted instead: a message in the mini player that a link arrived. A sheet on the hidden main window fails.
   The same holds for an argument that is not a link: the message appears in a window that is on screen.
4. **Arguments that are not links are answered as such (LC-5).**
   a. An argument that is not a link the app can open (`'not a link at all'`, `listening-room://bogus`, a `file:`
      URL, an undecodable `url=`) gets a message saying so. It does not get the message about a device on the
      listener's own network; that message stays for links that really point there (guard G-LC5).
   b. `listening-room://open` with no link in it (`listening-room://open`, `listening-room://open?url=`) says that
      it carried no link.

### Listen

5. **A station is never replaced or deleted behind the listener's back (L1).**
   a. Creating a station under a name that an existing station has leaves the existing station as it was (its
      source, its mood). The listener ends with both stations. Accepted instead: the app asks first (replace, or
      choose another name) or refuses and says the name is taken; until the listener answers, nothing changed.
   b. "Save as station" on a row that is already a station does not reset that station's mood. Accepted instead:
      it asks first.
   c. Undo after a save never deletes a station that existed before the save: Undo puts back exactly what was
      there (the same station, the same mood). A station that the save created is the only thing Undo may remove.
6. **Nothing plays that the window cannot show and stop (L2).** With no room entered, "Play as ambience" and "Show
   as scene" (from a row's menu, and from the link's sheet for a stream, YouTube or Twitch link) are refused with a
   message that tells the listener to enter a room first. Accepted instead: the layer starts and the window keeps
   showing it after any toast is gone, with a control that stops it. Either way the listener is told something when
   they choose it (the link's sheet says nothing at all on 2.14.0), and afterwards nothing is playing that the
   window cannot stop.
7. **A stream link without a file extension plays when its server says it is audio (L3).** For a link such as
   `https://ice1.somafm.com/groovesalad-128-mp3`:
   a. when the server answers with an audio content type (`audio/*`, `application/ogg`), the link's sheet offers
      Play and Play as ambience, and Play plays it; the session's `link` command plays it likewise;
   b. when the server answers something else, or does not answer, the sheet does not offer Play and says why the
      link cannot be played here. "This link opens in its original service." alone is not that sentence.
   A link is asked about only after the listener pasted or opened it; nothing is fetched for a link the app refuses
   anyway (credentials, non-HTTP schemes, a launch link to the own network).
8. **The Library scope without Jellyfin says what to do (L4).** Listen > Library with no Jellyfin connected says
   "Connect Jellyfin in Preferences to see the library." in every view (Albums included), with or without a search
   typed. It says neither "The library is not available yet." nor "Nothing matched".
9. **Back after a failed Tune in returns to where it was pressed (L5).**
   a. Listen > Tune in fails; Try again fails too; Back returns to Listen, as it does without the retry.
   b. While the card says the start failed, nothing in the window still reads "Connecting…".
10. **A search that was stopped or could not run is not "Nothing matched" (L6).** After Stop on a YouTube search the
    page says the search was stopped, or shows what was there before. Without yt-dlp the page says to install it
    and does not add "Nothing matched".
11. **Everything called History shows what played (L7).** After something played, every control named "History"
    on Listen leads to the plays (2.14.0's play history). Accepted: the bookmarks and ListenBrainz view keeps
    existing under another name.
12. **New station > Search explains what is missing and keeps what it has (L8).**
    a. Searching Library with no Jellyfin says to connect Jellyfin; searching Live channels with no Twitch says to
       connect Twitch. Neither says "Nothing found."
    b. With the radio directory unreachable, the Radio search still lists the built-in stations that match.
13. **A history run of a deleted station offers only what can work (L9).** The run offers no Tune in. Accepted
    instead: Tune in is offered and its failure says the station was deleted.

## Acceptance

- Window probe: `tests/probes/listening-uxq-l-acceptance.py`, manifest name `uxq-l`, target list
  `tests/probes/expected/uxq-l.checks`. Run: `scripts/listening-dev.sh acceptance OUT uxq-l`.
- Session oracles: `tests/test_listening_uxq_l_oracles.py` (criterion 7 at the `link` command). Run:
  `scripts/listening-dev.sh test test_listening_uxq_l_oracles`.

| Criterion | Finding | Probe checks | Session oracles |
|---|---|---|---|
| 1 | LC-1 | LC-1a, LC-1b, LC-1c, LC-1d (three links) | |
| 2 | LC-2 | LC-2a (four dialogs), LC-2b | |
| 3 | LC-4 | LC-4a, LC-4b | |
| 4 | LC-5 | LC-5a (five arguments), LC-5b (two), G-LC5 | |
| 5 | L1 | L1a, L1b, L1c, L1d | |
| 6 | L2 | L2-row-a/b/c, L2-sheet-a/b/c, L2-scene-a/b/c | |
| 7 | L3 | L3a, L3b, L3c, L3d | ExtensionlessStream |
| 8 | L4 | L4a, L4b | |
| 9 | L5 | L5a, L5b | |
| 10 | L6 | L6a, L6b | |
| 11 | L7 | L7 | |
| 12 | L8 | L8a, L8b, L8c | |
| 13 | L9 | L9 | |

The probe reads the window by meaning (visible label texts, buttons by label or tooltip, the session's commands);
its docstring states how. It does not name a page, a widget or a function of the app, so a fix is free to move or
reword things, within the words each check lists.

### Author-set limits

- 3 s for the app to say something after a step; 5 s after a Play here launch.
- 6 s for a link's sheet to show what it offers (it may ask the server what the link is).
- 6 s for a start; 6.5 s for a toast to be gone; 10 s for the session's `link` command in the oracle suite.

### Author-chosen seams

- Criterion 7 is judged with a server on 127.0.0.1 (the suites may reach this machine only). A pasted link to
  this machine is accepted by Add a link on 2.14.0 (premise P-L3), so the fix must ask such a host as it asks any
  other pasted link's host. A fix that refused to ask loopback hosts would fail L3a without being wrong about
  public hosts; if that is wanted, raise it with the acceptance author instead of working around the probe.
- Criterion 7's session oracle uses the plain `link` command (`url`, `destination`), the command the window sends
  today. A fix that leaves the session refusing the link and plays it some other way would fail it.
- Criterion 1a is judged against a fixture service on 127.0.0.1 that answers `GET /desktop/play` as the real one
  does, configured through `desktop-link.json` in the throwaway config folder.

## Not encoded

- **Criterion 5, the "asks first" branch.** When a fix chooses to ask (replace, or another name), the probe sees
  that nothing changed while the question is open and that the listener was asked; it does not answer the question,
  so "Replace, then Undo puts the old station back" is not exercised. A reviewer checks that path by hand if the
  fix has it.
- **Criterion 2a, About.** The probe opens Preferences, Keyboard shortcuts, Add a link and Other players; About
  has no key and its menu item was not driven.
- **Criterion 6 by ear.** As in the finding, the layer is observed at the session and the fake players; real audio
  is not run.
- **Criterion 6 from a YouTube or Twitch row's menu.** The radio row's menu and the link's sheet (stream and
  YouTube links) are driven; the other rows send the same commands.
- **Criterion 7b for a public page.** The probe's non-audio and unanswered links are on 127.0.0.1; no public host
  is contacted.
- **Drag and drop and real key events** (as in the exploratory test): links are entered through Add a link, and
  shortcuts through their window actions.

### Not encoded at the session

The oracle suite holds only criterion 7. The other criteria are about what the window shows (a message, a sheet,
a page, a label) or about launch arguments, which only the window process receives. Two were considered and left
to the probe on purpose:

- L1: a session rule such as "station.save never replaces" would forbid the accepted design in which the window
  asks and then replaces.
- L2: the session cannot tell whether the window shows and stops a layer; refusing is one of two accepted results.

## Acceptance revisions

None yet. Revisions are recorded here with their date, source and the original failure; criteria are strengthened,
never weakened.
