# O16S: Spatial soundscapes

Proposed 2026-12-06 (coordinator), idea 3 of `docs/plans/listening-room-million.md`. The six procedural sound
beds (`src/render_atmospheres.py`, rendered once into the assets as mono 24 kHz WAV files) and the room scores
(`src/room_score.py`, stereo 32 kHz, rendered on first use into `$XDG_CACHE_HOME/listening-hub/scores/`) sit in the
middle of the head. This outcome places the beds' events (and, where it helps, the scores' voices) in stereo space
with level and interaural time cues and a slow orbit, so that on headphones a room has width and depth. A
"Headphones" switch in Preferences selects the presentation: spatial for headphones, conservative for speakers,
and the mono fold-down of either never comb-filters or loses an event.

## Acceptance

Two profiles are measured throughout: **headphones** (the switch on) and **speakers** (the switch off, and what an
unknown output gets). Where a number is given, how it is read is under "How the open measurements are read".

### A. The sound

1. **Stereo beds.** In both profiles every sound bed is a stereo 16-bit file of the same duration (40 s) and rate
   as today; the asset build without a profile keeps working. Rendering is deterministic: the same profile gives the
   same samples, and the two profiles are different sounds.
2. **Headphones have width.** Per bed, over its loud 50 ms frames: the interchannel level difference (150 Hz to
   6 kHz) spreads at least 4 dB from its 5th to its 95th percentile and never sits beyond 15 dB at the 99th (placed,
   not hard-panned); the median interaural cross-correlation over 1 s windows (maximum within +-1 ms) lies between
   0.25 and 0.85 and is at least 0.05 below the same bed's speaker median.
3. **Speakers are conservative.** The speaker presentation keeps the level difference within +-3 dB (5th to 95th
   percentile, 4.5 dB at the 99th) and the median interaural correlation at 0.92 or more (5th percentile 0.80 or
   more); no placed event carries more than 0.35 ms of interchannel delay.
4. **Time cues are interaural, not echoes.** On headphones, placed (coherent) sources carry an interchannel delay of
   at most 1.0 ms in 95 % of cases and at least 15 % of them carry 0.15 to 1.0 ms (time cues are used, not only
   level); a bed with fewer than 5 placed frames has no placed events.
5. **Mono fold-down.** The (L+R)/sqrt2 fold-down of every bed, in both profiles: loses no more than 1 dB (headphones;
   0.5 dB speakers) of A-weighted level against the channels' own mean level; no 1/3-octave band between 100 Hz and
   8 kHz loses more than 3 dB (1 dB speakers); no 1/12-octave dip deeper than 6 dB (3 dB speakers), i.e. no comb
   filter; every event of the louder channel is in the fold-down within 6 dB, and the fold-down keeps at least 90 %
   of the events.
6. **Slow orbit.** On the beds that are a continuous wash with events (rain, forest wind, train, cafe), the
   loud-frame level difference per 2 s window on headphones has a dominant period of 40/k s with k = 1..5 (8 s to the
   whole loop, a whole number of orbits per loop), amplitude at least 1 dB, carries at least 40 % of the slow
   modulation, and never moves faster than 6 dB/s. On speakers it moves less than 1.5 dB.
7. **Seams.** Where the loop wraps, in both profiles: no click (O7's click score under 1.2 on the left, right,
   fold-down and side signals), no level step and no image jump (level over 1 dB or interchannel level difference
   over 1.5 dB beyond the largest such change elsewhere). No clipping, peaks under 0.70, no DC.
8. **Loudness.** Each spatial bed is within +-1 dB of the 2.9.2 bed in A-weighted level (mean over the channels), and
   the two profiles are within 1 dB of each other.
9. **Scores keep every guarantee.** For the room scores, in both profiles: same length and rate; A-weighted level
   within +-1 dB of the 2.9.2 score; peak under the ceiling; the loop-seam predictor under 2.5; the fold-down bounds
   of 5 (broadband, 1/3-octave, 1/12-octave); deterministic; the profiles differ. Width on scores is not required,
   but the speaker score is no wider than the 2.9.2 score (median interaural correlation not lower by more than
   0.02) and the headphone score is no narrower than the speaker score.

### B. Choosing and caching

10. **Preferences.** Preferences has a "Headphones" switch, off when the output is not known to be headphones
    (the probe host has none), persisted across a restart of the window, and read the next time a bed or score
    starts. Turning it changes only the presentation, no other preference.
11. **Cache follows the toggle.** Each profile has its own cached score file and the file handed to the player
    always passes the measures of the profile asked for: headphones never get the speaker file or the other way
    round; toggling back and forth reuses both files (nothing rebuilt, nothing removed, a cached score returned at
    once); a damaged file is replaced. **Existing 2.9 caches** (`<room>-v2.<ext>`): they are never served as the
    headphone score; they may serve the speaker score only if they pass its measures (no wider than 2.9), otherwise
    they are rebuilt, and either way the player never plays a wrong sound. The sound beds' profile follows the same
    rule wherever they are cached or built.
12. **Toggling while playing.** Turning the switch while a bed or score plays moves the running sound to the other
    profile within 10 s, the player never stops for longer than 1.5 s, the sound is the matching profile's, and
    nothing else about the session changes. A toggle while a score is rendering cancels that render within 1 s,
    leaves no file or temporary file behind, and the other profile is made normally; the cancelled one can be made
    afterwards.

### C. Nothing else breaks

13. **Existing guarantees hold.** Ambience and score start, volume and mute, window (open/closed) filtering of the
    bed, preview silence, the timer, the Mix and the existing acceptance probes behave as before; the full suite
    gives no new failures attributable to this outcome.
14. **Documented.** README (the tour and the preferences), CHANGELOG `[Unreleased]` (or the release that ships it)
    name Headphones, the spatial presentation and mono compatibility.

## How the open measurements are read

Author-set, so the implementer sees the bar before the first run; every measure is defined in
`tests/test_listening_o16s_oracles.py`, which also checks (on main, with no implementation) that the measure sees a
mono copy, a hard pan, an anti-phase pair, a 0.7, 1 and 2 ms delayed copy, a step at the seam and a 3 dB change.

- **Level (LU).** A-weighted power per channel (IEC 61672 curve, the one the beds are normalised with), averaged over
  the channels, in dB. A mono bed on both channels reads what it read on 2.9.2. Baselines are written into the test
  from a render of `af185b9` and checked against it when git has the commit.
- **Placed frames, ILD, IACC.** Band 150 Hz to 6 kHz; 50 ms frames for ILD and for coherence (a frame is "one placed
  source" at a cross-correlation peak of 0.6 or more within +-3 ms, among frames within 20 dB of the loudest); 1 s
  windows hop 0.5 s for IACC.
- **Fold-down.** (L+R)/sqrt2 against the channels' mean power: 0 dB for uncorrelated channels, +3 dB for identical
  ones, so a negative number is a loss. Dips are read in 1/12-octave bins of an 8192-point Welch spectrum.
- **Events.** Peaks of the louder channel's 20 ms envelope that stand 9 dB over their 1 s median and are the largest
  within 250 ms.
- **Orbit.** Loud-frame (top 30 %) ILD in 20 windows of 2 s, circular; dominant bin of its Fourier series.
- **Existing 2.9 cache** is decided as written in 11; the test plants a real 2.9.2 score file for it.

## Interface seam for the oracles

The oracles need an entry point per profile and bind these (the profile is the string `'speakers'` or `'headphones'`):
`render_atmospheres.write_assets(directory, spatial=PROFILE)` (the asset build; `spatial` omitted works as before),
`room_score.render(room_id, spatial=PROFILE)` (float samples, shape (n, 2)), `room_score.path_for(room_id,
spatial=PROFILE)` and `room_score.ensure(room_id, cancel_event=None, spatial=PROFILE)`. The GUI probe reads what mpv
plays. If a different seam is the better design, ask the acceptance author to rebind: it is an adapter in the test
file, logged under Acceptance revisions, never a criterion change.

## Ownership

- Acceptance author (independent): `tests/test_listening_o16s_oracles.py`,
  `tests/probes/listening-o16s-acceptance.py` and its expected checks (`tests/probes/expected/o16s.checks`, the
  manifest line). Owns adversarial scenarios (mono fold-down, loop seams, toggling mid-play, 2.9 caches) and records
  any criterion revision below; never weakens a criterion to pass.
- Implementer: everything under `src/`, `nix/`, README, CHANGELOG and implementation tests. Owns the design (the
  placement, the profile plumbing, where beds are built or cached), decomposition and repair.
- Integration owner: the coordinator. Merges to main, runs the full suite (the o16s oracle suite renders the six beds
  twice and four scores twice, about a minute), the acceptance probes and the nix build, and releases.

## Escalate when

- The shipped beds cannot carry two profiles (asset size, build time) without a design choice that changes how they
  are packaged or rendered on first use.
- A criterion conflicts with an existing guarantee (the window filter on beds, loudness normalisation, loop seams).
- The Headphones switch cannot be given a safe default (detection of the output is wanted and unreliable): ask rather
  than guess.
- The interface seam above is not where the implementation wants to expose profiles.
- A measured bound cannot be met without making the beds sound worse in a way a listener would reject: report the
  numbers; the acceptance author revises with the history kept, the outcome is not weakened to pass.

## Acceptance revisions

### 2026-12-06, acceptance author: probe T2 measured the probe's own dialog pump (superseded, same name)

- Original check: `T2 the toggle never silences the bed for more than 1.5 s`; `longest` was the largest interval between
  polls at which a player was playing, with the clock (`last_up`) started before `set_switch`.
- Original failure (feat/o16s 59be5bb, reported by the implementer): 2.72 s.
- Cause (verified by reading the probe): `set_switch` blocks the main thread about 2.4 s pumping the Preferences dialog open and
  closed, so the first poll after it always read at least that long since `last_up`, whatever the product did. The check measured the
  probe, not a silence.
- Fix: a sampler thread polls the players every 0.25 s from before the toggle through its end, independent of the pump; the gap is the
  longest run of samples with no player playing. Limit (1.5 s) and name unchanged; T1 now also reads the first sample that differs.

### 2026-12-06, acceptance author: O7 oracles rebound to the stereo beds (source binding: criterion 1)

- Original check: `tests/test_listening_o7_oracles.py::beds()` asserted mono 16-bit WAVs from `write_assets(dir)` and every measure ran
  on that mono signal; criterion 1 (stereo beds) makes the assertion false by design.
- What it protected: that the shipped beds are the 2.9 beds (content, level, spectrum, events, seams, determinism, manifest).
- New binding: the beds come from `write_assets(dir, spatial='speakers')` (stereo asserted), the mono signal every O7 measure runs on is
  the speakers presentation's fold-down (L+R)/2, and a new test, `test_the_speakers_presentation_is_still_the_2_9_bed`, requires that
  fold-down to correlate at 0.97 or more with the unchanged mono `render_atmospheres.render()` and sit within 1 dB of its A-weighted level.
  No O7 threshold changed. Determinism and manifest tests are unchanged (the manifest hashes the stereo files it describes).

### 2026-12-06, acceptance author: implementer edits to older suites reviewed

- `test_listening_atmospheres.py`: `(1, 2, 8000, 16000)` to `(2, 2, 8000, 16000)`: only the channel count follows criterion 1; the
  rate, width and length that test protects are unchanged. Accepted.
- `test_listening_million.py`: `assert_called_once_with('night-drive', None)` to a check of the name and `spatial='speakers'`. Intent
  kept (the catalogue asks `ensure` for the room's score), but the second positional (the cancel event, `None`) is no longer asserted.
  Accepted with that gap noted; the implementer may restore it as `args[1:] in ((), (None,))`.

### 2026-12-06, acceptance author: the O7 character checks also judge the headphones presentation (source: coordinator, after the implementer's numbers)

- Gap: the O7 rebind (above) bound only the speakers presentation. The implementer measured the headphones fireplace's 20 to 250 Hz power
  fraction at 0.070 (2.9 bed 0.105, O7 floor 0.1) and nothing judged it; listeners on headphones are owed the same bed character.
- Strengthening (no criterion weakened, nothing removed): `tests/test_listening_o7_oracles.py` now runs every O7 class a second time as
  `Headphones<Class>`, on the headphones presentation's fold-down, with the same thresholds. Not repeated: the cross-process determinism
  and manifest/provenance tests and `test_the_speakers_presentation_is_still_the_2_9_bed`, which are about the shipped files or the
  speakers rebind.
- One stated headphones-specific step, not a threshold: decorrelated channels fold (L+R)/2 about 3 dB under their own level by
  construction, which would fail the level-sensitive O7 measures for a reason that is not character. The headphones fold-down is given
  one gain so its power equals the channels' mean power (shape untouched). The fold-down loss itself stays judged by criterion 5.
