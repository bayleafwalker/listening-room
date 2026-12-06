# O16A: Accessibility as a feature

Proposed 2026-12-06 (coordinator; idea #6 of the million plan). A room is a picture and a voice. A listener who
cannot see the picture hears nothing of it, and one who cannot hear the presenter reads nothing of it. This outcome
gives every scene a written description that screen readers (Orca, through AT-SPI) read, shows the presenter's
spoken words as captions on Now while it speaks, and keeps all text over scenes readable. Imported WorldWindow
scenes and local rooms get the same path, with fallback text when nobody wrote a description.

## Decisions (the acceptance author's, so the criteria below are measurable)

- **Captions rule.** Preferences, Scene and motion, has a switch "Captions". Until the listener flips it, it
  follows the system: on while GSettings `org.gnome.desktop.a11y.applications screen-reader-enabled` is true, off
  otherwise, re-read live (no restart). There is no desktop-wide captions key, so the app's own switch is the captions
  preference. A listener's own choice, on or off, wins over the system from then on and persists with the other room
  settings; the room setting is `captions` (true, false, or null for "follow the system").
- **Reading the outcome without a window.** `listening-roomctl inspect` (the session's `inspect` document) reports
  `accessibility`:
  - `scene`: the scene on Now, `{room_id, name, description, source}`, or `null` when no room is active;
  - `scenes`: one such entry for every room offered (built-in, local, and built-in rooms whose view is an imported
    scene), `source` being `authored`, `release` or `fallback`;
  - `captions`: `{enabled, default, choice, text, room_id}`: whether captions show, what the system rule alone gives,
    the listener's choice (`default`, `on` or `off`), the words shown now (`null` when none) and the room they
    belong to.
  The key names are the contract the oracles read; an implementer who needs another shape records an acceptance
  revision first.
- **Imported descriptions.** A WorldWindow release may carry an optional text `description` (one line of what the
  scene shows). It is read, kept with the scene and used as the room's scene description. A release without it, with
  a blank one or a non-text one imports as before and gets fallback text. The description never decides whether an
  import is accepted.

## Acceptance

### A. Scene descriptions

1. **Every built-in room is described.** Each of the nine built-in rooms has an authored scene description in
   `accessibility.scenes` (`source` `authored`): 80 to 500 characters, plain text (no markup, no line breaks), unique
   among the rooms, and neither the room's name nor its card text (the card sells the room; the description says
   what is on screen).
2. **Exposed to a screen reader.** On Now, the scene's accessible label or description is the room's description
   (the same text inspect reports as `accessibility.scene`), on a widget whose accessible role is not presentation.
   Entering another room replaces it at once and the previous room's text is nowhere on Now. With no room on Now no
   scene description is exposed and `accessibility.scene` is `null`.
3. **Imported and local rooms.** A built-in room whose view is an imported scene, and a local room made by an
   import, report the release's description (`release`) when it has one. It describes the scene actually shown,
   so the built-in room's authored text is never reported for an imported view. Without one they report fallback
   text (`fallback`): 20 to 200 characters, containing the room's name, so a screen reader at least says which scene
   it is. Imports made before this outcome (no description recorded) get the fallback, and so does any other room the
   app has no description for (a recipe without authored text): the entry exists, never an error or a missing key.
4. **Hostile descriptions.** A very long description (5000 characters), one with line breaks, tabs, control
   characters and markup, a blank one and a non-text one (a list) never fail an import and never break inspect or
   the window. A long one is exposed as at most 600 characters, starting with the description's own words, with
   control characters and line breaks turned into single spaces, ending with an ellipsis after a whole word. A blank
   or non-text one gives the fallback.

### B. Captions

5. **Default follows the system, the listener decides.** `accessibility.captions.default` is true exactly while the
   system's screen reader is enabled, and `enabled` follows it while `choice` is `default`, including when the screen
   reader starts or stops while the application runs (within 2 s of the next inspect). Setting `captions` true or
   false overrides the system in both directions and reports `choice` `on` or `off`; null returns to the system's
   answer; any other value is refused and changes nothing. In the window, Preferences shows a switch named
   "Captions" on the Scene and motion page, reflecting `enabled`; flipping it is the listener's choice.
6. **Spoken text appears while it speaks.** While a presenter segment is audible (and while room Pause holds it
   unfinished), `captions.text` is exactly the segment's spoken text and `captions.room_id` is the room it was
   prepared for, and on Now the text is on screen. When the segment ends (or is stopped or discarded) the caption is
   gone within 1 s. A very long segment's text (1600 characters) is carried whole in `captions.text`.
7. **Off is off.** With captions off, `captions.text` is `null` and Now shows no caption while the presenter speaks
   and the speech is unchanged (the presenter still plays). Flipping the switch while a segment speaks takes effect
   at once, in both directions (turning it on shows the words still being spoken).
8. **Room changes.** A caption belongs to the room it was spoken in. Entering another room removes the old room's
   caption by the time the entry returns. Presenter text that finishes preparing, or starts, after the room changed
   (a late arrival from the previous room) is never shown, at any time. A segment spoken in the new room shows its own
   text with the new room's id.
9. **Independent of motion and chrome.** Reduced motion does not hide captions. On Now the caption stays on screen
   for the whole segment while the controls and header fade out when idle (they fade after 4 s).
10. **Fits.** On Now at 1200x800 and at 800x600 a typical caption (300 characters) is fully visible: inside the window,
    not truncated by an ellipsis, not covering the transport controls or the room volume control. A 1600-character
    caption stays inside the window and off the controls, and its full text stays available to a screen reader.

### C. Contrast

11. **Text over scenes meets contrast.** With a caption showing, in each of the nine built-in rooms, the caption text
    measures 4.5:1 or more against the scene behind it (the o5 S7 measurement: glyphs hidden, the backdrop's 90th
    percentile luminance), at 1200x800, and also with reduced motion on (still picture). Any other text this outcome
    puts over a scene meets the same bar.

### D. Nothing else breaks

12. **Existing guarantees hold.** Preview silence and inertness, scene loop shedding, Living light, the timer, the
    Mix, Ctrl+C on Now and the presenter's own behaviour (budget, drops, repeats, primary speech) are unchanged; the full
    suite and the existing acceptance probes give no new failures attributable to this outcome.
13. **Documented.** README (the tour, the Captions switch with its rule, how a screen reader reads a scene, the optional
    release `description`), and CHANGELOG (`[Unreleased]`, or the release that ships it) describe scene descriptions,
    captions and the fallback.

## Ownership

- Acceptance author (independent): tests/test_listening_o16a_oracles.py,
  tests/probes/listening-o16a-acceptance.py and its expected checks (tests/probes/expected/o16a.checks, the manifest
  line). Owns adversarial scenarios (missing, hostile and very long descriptions, presenter text arriving during a room
  change, captions off, screen reader switching on mid-run, contrast in every room) and records any criterion revision
  below; never weakens a criterion to pass.
- Implementer: everything under src/, nix/, README, CHANGELOG and implementation tests. Owns the design,
  decomposition and repair, including the authored descriptions' wording.
- Integration owner: the coordinator. Merges to main, runs the full suite, the acceptance probes and the nix build,
  and releases.

## Escalate when

- A WorldWindow release schema or its owner objects to an optional `description` key.
- The system's screen reader state cannot be read from GSettings in the packaged app (sandbox, missing schema) and the
  rule needs another source.
- A criterion conflicts with an existing guarantee (preview inertness, shedding, the presenter's budget and drops).
- Captions cannot meet 4.5:1 over some room's scene without changing the painting (a backing is a design choice the
  implementer may make; changing a room's art is not).
- GTK offers no way to expose the scene description to AT-SPI on the installed GTK version.

## Acceptance revisions

