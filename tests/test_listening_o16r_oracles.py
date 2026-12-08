"""Independent acceptance oracles for O16R (arrival and ritual: the doorway, the chimes, hour-aware presenter scripts).

Owned by the O16R acceptance author, written from docs/plans/listening-room-arrival.md (criteria 1-17) alone,
without the implementation. As in O14L, two kinds of test live here:

* The ORACLES: pure functions that judge measurements (the chime's loudness, edges and fade; the order of music,
  chime and bell in time; what a chime may do when muted). The GUI probe tests/probes/listening-o16r-acceptance.py
  feeds them real readings. Each has NEGATIVE CONTROLS below, a synthetic violation it must reject next to a compliant
  input it must accept. These pass before the feature exists: they test the oracles, not the product.
* PRODUCT checks reachable without a window. They FAIL until the feature exists:
    - criterion 2 and 15: `listening-roomctl inspect` (roomctl's own code, a session test double, a child process with
      pinned hours) reports `arrival.doorway.proposal` for 96 hours x seasons, the southern hemisphere, and no usable
      time zone;
    - criteria 9 and 10: `roomctl.py chime arrival|closing [--room ID] --out FILE.wav` and the audio it writes;
    - criteria 13 and 14: `presenter.Presenter.prepare` against a fake loopback endpoint, reading the request it got;
    - criterion 17: documentation.
  Criteria 1, 3-8, 11, 12 (the window, the players, Preferences, the timer) are the probe's; 16 is the integration
  owner's full run.

Author-set numbers (the plan says "about" or leaves a measurement open; each is named where it is used):
  PEAK_MAX_DB -6, MOMENTARY_MAX_DB -20 (3 dB over a room score's -23 dBFS average, so never louder than its music),
  MOMENTARY_MIN_DB -40 (audible), MOMENTARY window 400 ms, DC_MAX 0.005
  ARRIVAL_S (0.8, 6), CLOSING_S (8, 40), TAIL_S 4 / TAIL_END_DB -60 (the bell's fade), EDGE: first 1 ms (at most a quarter of the peak) and last 20 ms
  AFTER_CROSSOVER_S 4, NO_MUSIC_S 1 (arrival timing), BELL_BEFORE_S 2 / BELL_AFTER_S 3 (bell against music silence)
  AUDIBLE 0.05 (a music player counts as audible above 5 % of full)
"""
import contextlib
import io
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(os.environ.get('LISTENING_HUB_SOURCE', ROOT / 'src/listening_hub.py')).parent
PLAN = ROOT / 'docs/plans/listening-room-arrival.md'

BUILTIN_ROOMS = ['midnight-library', 'night-drive', 'northern-quiet', 'velvet-circuit', 'after-hours',
                 'atomic-lounge', 'finnish-discoveries', 'wizard-valley', 'long-chant']     # written out, not read
PHASES = ('night', 'dawn', 'golden-morning', 'day', 'golden-evening', 'dusk')
SEASONS = ('winter', 'spring', 'summer', 'autumn')
DOORWAY_STATES = ('pending', 'shown', 'entered', 'dismissed')

PEAK_MAX_DB, MOMENTARY_MAX_DB, MOMENTARY_MIN_DB = -6., -20., -40.
MOMENTARY_S, DC_MAX = .4, .005
ARRIVAL_S, CLOSING_S = (.8, 6.), (8., 40.)
TAIL_S, TAIL_END_DB = 4., -60.
AFTER_CROSSOVER_S, NO_MUSIC_S = 4., 1.
BELL_BEFORE_S, BELL_AFTER_S = 2., 3.
AUDIBLE = .05

# What a prompt may say for a phase. A request must hold one of these for the moment's phase.
PHASE_WORDS = {
    'night': ('night', 'midnight', 'late'),
    'dawn': ('dawn', 'sunrise', 'daybreak', 'early morning', 'first light'),
    'golden-morning': ('morning', 'golden', 'sunrise'),
    'day': ('day', 'afternoon', 'midday', 'noon', 'daylight'),
    'golden-evening': ('evening', 'golden', 'sunset'),
    'dusk': ('dusk', 'twilight', 'evening', 'sunset'),
}
# Words that must NOT appear for a clearly different part of the day (night against day).
NIGHT_ONLY, DAY_ONLY = ('night', 'midnight'), ('afternoon', 'midday', 'noon')


# ------------------------------------------------------------------------------------------ chime audio (9, 10)

def load_wav(path):
    """(samples float64 shape (n, channels) in -1..1, rate) from an integer PCM WAV."""
    with wave.open(str(path), 'rb') as source:
        channels, width, rate, frames = source.getnchannels(), source.getsampwidth(), source.getframerate(), source.getnframes()
        raw = source.readframes(frames)
    if width == 2:
        data = np.frombuffer(raw, '<i2').astype(float) / 32768.
    elif width == 4:
        data = np.frombuffer(raw, '<i4').astype(float) / 2147483648.
    elif width == 3:
        triples = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
        value = triples[:, 0] | (triples[:, 1] << 8) | (triples[:, 2] << 16)
        value = np.where(value >= 1 << 23, value - (1 << 24), value)
        data = value.astype(float) / (1 << 23)
    else:
        raise ValueError('integer PCM of 16, 24 or 32 bits expected, got %d bytes per sample' % width)
    return data.reshape(-1, channels), rate


def db(value):
    return 20 * math.log10(max(float(value), 1e-12))


def momentary_db(samples, rate, window=MOMENTARY_S, hop=.1):
    """RMS in dBFS of every `window` seconds (hop `hop`) over the channels' mean power. Shorter than a window: one."""
    power = np.mean(np.asarray(samples, float) ** 2, axis=1)
    size, step = max(1, int(window * rate)), max(1, int(hop * rate))
    if len(power) <= size:
        return [10 * math.log10(max(float(power.mean()) if len(power) else 0., 1e-24))]
    cumulative = np.concatenate([[0.], np.cumsum(power)])
    return [10 * math.log10(max((cumulative[i + size] - cumulative[i]) / size, 1e-24))
            for i in range(0, len(power) - size + 1, step)]


def second_db(samples, rate, start, end):
    part = np.asarray(samples, float)[int(start * rate):int(end * rate)]
    return 10 * math.log10(max(float(np.mean(part ** 2)) if part.size else 0., 1e-24))


def judge_chime(kind, samples, rate):
    """Problems (a list of plain sentences) with a chime or bell render; empty when it meets criteria 7-9."""
    samples = np.asarray(samples, float)
    problems = []
    if samples.ndim != 2 or samples.shape[0] < 2 or rate < 8000:
        return ['not audio: shape %r at %r Hz' % (samples.shape, rate)]
    seconds = samples.shape[0] / rate
    low, high = ARRIVAL_S if kind == 'arrival' else CLOSING_S
    if not low <= seconds <= high:
        problems.append('%s lasts %.2f s, outside %.1f-%.1f s' % (kind, seconds, low, high))
    peak = db(np.max(np.abs(samples)))
    if peak > PEAK_MAX_DB:
        problems.append('peak %.1f dBFS is above %.0f dBFS' % (peak, PEAK_MAX_DB))
    loud = max(momentary_db(samples, rate))
    if loud > MOMENTARY_MAX_DB:
        problems.append('loudest 400 ms RMS %.1f dBFS is above %.0f dBFS (a room score averages -23)' % (loud, MOMENTARY_MAX_DB))
    if loud < MOMENTARY_MIN_DB:
        problems.append('loudest 400 ms RMS %.1f dBFS is below %.0f dBFS: inaudible' % (loud, MOMENTARY_MIN_DB))
    for channel in range(samples.shape[1]):
        if abs(float(samples[:, channel].mean())) > DC_MAX:
            problems.append('channel %d has DC offset %.4f' % (channel, samples[:, channel].mean()))
    top = max(float(np.max(np.abs(samples))), 1e-9)
    if np.max(np.abs(samples[:max(1, int(.001 * rate))])) > .25 * top:
        problems.append('the first millisecond is already at over a quarter of the peak: the start clicks')
    if np.max(np.abs(samples[-max(1, int(.02 * rate)):])) > 2e-3:
        problems.append('the last 20 ms are above 0.002: the end is cut off')
    if kind == 'closing' and seconds >= TAIL_S + 1:
        tail = [second_db(samples, rate, seconds - TAIL_S + i, seconds - TAIL_S + i + 1) for i in range(int(TAIL_S))]
        if any(later > earlier + .5 for earlier, later in zip(tail, tail[1:])):
            problems.append('the last %.0f s are not a steady fade: %s dB per second' % (TAIL_S, [round(x) for x in tail]))
        if tail[-1] > TAIL_END_DB:
            problems.append('the last second is %.1f dBFS, above %.0f dBFS: the bell has not faded out' % (tail[-1], TAIL_END_DB))
        levels = momentary_db(samples, rate)
        loudest = int(np.argmax(levels))
        quiet = next((i for i, v in enumerate(levels[loudest:], loudest) if v < levels[loudest] - 30), None)
        if quiet is None or (quiet - loudest) * .1 < TAIL_S:
            problems.append('the fade from the loudest point to 30 dB below takes %s s, under %.0f s'
                            % ('never' if quiet is None else round((quiet - loudest) * .1, 1), TAIL_S))
    return problems


def synth_bell(seconds, level_db=-30., decay=.7, fade_to=None, rate=24000, dc=0., attack=.01):
    """A compliant-by-construction bell for the controls: three partials, exponential decay, a smooth attack."""
    t = np.arange(int(seconds * rate)) / rate
    wave_ = sum(a * np.sin(2 * np.pi * f * t) for f, a in ((440., 1.), (1180., .5), (2010., .25)))
    envelope = np.minimum(1., t / attack) * np.exp(-decay * t)
    if fade_to:
        envelope *= np.clip((seconds - t) / fade_to, 0., 1.)
    out = wave_ * envelope
    out *= 10 ** (level_db / 20) / 10 ** (max(momentary_db(out[:, None], rate)) / 20)     # loudest 400 ms at level_db
    out = out + dc
    return np.stack([out, out], axis=1), rate


# --------------------------------------------------------------------------- the world in time (7, 8, 11, 12)

def audible_times(series, threshold=AUDIBLE):
    """[(t, level)] -> the times at which the level is above `threshold`."""
    return [t for t, level in series if level is not None and level > threshold]


def level_at(series, t):
    before = [level for u, level in series if u <= t]
    return before[-1] if before else None


def audible_count(players, t):
    return sum(1 for series in players.values() if (level_at(series, t) or 0) > AUDIBLE)


def crossover_window(players):
    """(start, end) of the room-change crossover, or None. `players` maps a unit to [(t, level 0..1)]. The crossover
    is the span during which two or more players are audible at once; none when they never overlap."""
    times = sorted({t for series in players.values() for t, _ in series})
    overlap = [audible_count(players, t) >= 2 for t in times]
    if not any(overlap):
        return None
    first = overlap.index(True)
    last = len(overlap) - 1 - overlap[::-1].index(True)
    # a reading holds until the next one: the crossover ends when the count next drops below two
    return times[first], (times[last + 1] if last + 1 < len(times) else times[last])


def music_silent_at(players, after=None):
    """The first time from `after` at which no player is audible, or None."""
    for t in sorted({t for series in players.values() for t, _ in series if after is None or t >= after}):
        if audible_count(players, t) == 0:
            return t
    return None


def judge_arrival(entered_at, chime, players, music_was_playing):
    """Problems with when an arrival chime rang, criteria 7 and 12. `chime` is {'started', 'duration'} or None;
    `players` the music players' levels from before the room change to well after it."""
    if chime is None:
        return ['no arrival chime rang']
    window = crossover_window(players)
    start = chime['started']
    problems = []
    if window is not None:
        if start < window[1] - 1e-6:
            problems.append('the chime started at %.2f, before the crossover ended at %.2f (two players audible from %.2f)'
                            % (start, window[1], window[0]))
        elif start - window[1] > AFTER_CROSSOVER_S:
            problems.append('the chime started %.1f s after the crossover, over %.0f s' % (start - window[1], AFTER_CROSSOVER_S))
    elif not music_was_playing:
        if not 0 <= start - entered_at <= NO_MUSIC_S:
            problems.append('with no music playing the chime started %.2f s after entering, outside 0-%.0f s' % (start - entered_at, NO_MUSIC_S))
    elif start < entered_at:
        problems.append('the chime rang before the room was entered')
    return problems


def judge_bell(timer_end, bells, players, crossover=None, arrivals=()):
    """Problems with the closing bell, criteria 8 and 12. `timer_end` is when the music reached silence by the
    timer (None: the timer was cancelled or replaced, so no bell may ring); `bells` the bell entries that played."""
    problems = []
    if timer_end is None:
        return ['a bell rang though the timer did not run to its end'] if bells else []
    if len(bells) != 1:
        return ['%d bells rang for one timer' % len(bells)]
    start, length = bells[0]['started'], bells[0]['duration']
    if not -BELL_BEFORE_S <= start - timer_end <= BELL_AFTER_S:
        problems.append('the bell started %.2f s from the music reaching silence, outside -%.0f..+%.0f s'
                        % (start - timer_end, BELL_BEFORE_S, BELL_AFTER_S))
    if crossover is not None and start < crossover[1] - 1e-6:
        problems.append('the bell started at %.2f, inside the room change crossover (until %.2f)' % (start, crossover[1]))
    for arrival in arrivals:
        a0, a1 = arrival['started'], arrival['started'] + arrival['duration']
        if a0 < start + length and start < a1:
            problems.append('an arrival chime (%.2f-%.2f) overlaps the bell (%.2f-%.2f)' % (a0, a1, start, start + length))
    return problems


def judge_silence(room_volume, muted, entry, unmuted_at=None, entries_after_unmute=()):
    """Problems with a chime log entry made while the room volume was `room_volume` (0..100) and the music
    layer's mute was `muted`, criterion 11. A played chime needs sound available and is never above the volume."""
    problems = []
    if entry['outcome'] == 'played':
        if muted or room_volume <= 0:
            problems.append('a chime played with the %s' % ('music muted' if muted else 'room volume at 0'))
        elif entry['level'] > room_volume / 100. + 1e-6:
            problems.append('chime level %.2f is above the room volume %.2f' % (entry['level'], room_volume / 100.))
        elif entry['level'] <= 0:
            problems.append('a played chime has level 0')
    elif entry['outcome'] != 'skipped':
        problems.append('outcome %r is neither played nor skipped' % (entry['outcome'],))
    if unmuted_at is not None and any(e['outcome'] == 'played' and e['started'] >= unmuted_at for e in entries_after_unmute):
        problems.append('a chime asked for while silent rang after unmuting')
    return problems


class AudioOracles(unittest.TestCase):
    """Negative controls for judge_chime: each violation is rejected, a compliant bell is accepted."""

    def test_compliant_chimes_pass(self):
        for kind, seconds, fade in (('arrival', 3., None), ('closing', 20., 14.)):
            samples, rate = synth_bell(seconds, level_db=-27., decay=.45 if kind == 'closing' else 1.5, fade_to=fade or 1.)
            self.assertEqual(judge_chime(kind, samples, rate), [], kind)

    def test_loud_inaudible_clipped_and_cut_are_rejected(self):
        good, rate = synth_bell(3., level_db=-27., decay=1.5, fade_to=1.)
        loud, _ = synth_bell(3., level_db=-12., decay=1.5, fade_to=1.)
        self.assertTrue(any('above' in p for p in judge_chime('arrival', loud, rate)))
        quiet, _ = synth_bell(3., level_db=-52., decay=1.5, fade_to=1.)
        self.assertTrue(any('inaudible' in p for p in judge_chime('arrival', quiet, rate)))
        peak = good.copy()
        peak[5000, :] = .95                                         # one loud transient over an otherwise fine chime
        self.assertTrue(any('peak' in p for p in judge_chime('arrival', peak, rate)))
        step = good.copy()
        step[:2000] = np.sign(step[2000]) * .1                       # starts at a step, not from silence
        self.assertTrue(any('start clicks' in p for p in judge_chime('arrival', step, rate)))
        cut, _ = synth_bell(3., level_db=-27., decay=.05, attack=.005)   # still ringing at the end
        self.assertTrue(any('cut off' in p for p in judge_chime('arrival', cut, rate)))
        offset, _ = synth_bell(3., level_db=-27., decay=1.5, fade_to=1., dc=.02)
        self.assertTrue(any('DC' in p for p in judge_chime('arrival', offset, rate)))

    def test_duration_bounds(self):
        short, rate = synth_bell(.3, level_db=-27., decay=3., fade_to=.2)
        self.assertTrue(any('lasts' in p for p in judge_chime('arrival', short, rate)))
        long_, _ = synth_bell(9., level_db=-27., decay=.8, fade_to=2.)
        self.assertTrue(any('lasts' in p for p in judge_chime('arrival', long_, rate)))
        arrival_as_bell, _ = synth_bell(3., level_db=-27., decay=1.5, fade_to=1.)
        self.assertTrue(any('lasts' in p for p in judge_chime('closing', arrival_as_bell, rate)))

    def test_closing_bell_needs_a_long_fade(self):
        quick, rate = synth_bell(12., level_db=-27., decay=3., fade_to=1.)       # dies in about 2 s, then silence
        self.assertTrue(any('fade' in p for p in judge_chime('closing', quick, rate)), 'a bell that is gone in 2 s')
        swell, _ = synth_bell(12., level_db=-27., decay=0., fade_to=1.)           # steady until a 1 s fade-out
        problems = judge_chime('closing', swell, rate)
        self.assertTrue(any('fade' in p for p in problems), problems)
        self.assertEqual(judge_chime('closing', synth_bell(20., -27., .5, 14.)[0], rate), [])

    def test_decoder_reads_16_bit(self):
        samples, rate = synth_bell(1., -27., 2., 1.)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'a.wav'
            with wave.open(str(path), 'wb') as out:
                out.setparams((2, 2, rate, 0, 'NONE', ''))
                out.writeframes((samples * 32767).astype('<i2').tobytes())
            back, back_rate = load_wav(path)
        self.assertEqual(back_rate, rate)
        self.assertLess(float(np.max(np.abs(back - samples))), 1e-3)


class TimelineOracles(unittest.TestCase):
    """Negative controls for the order of music, chime and bell in time."""

    OLD = [(0., 1.), (9., 1.), (9.5, .6), (10., .2), (10.5, 0.), (12., 0.)]
    NEW = [(0., 0.), (9., 0.), (9.4, .2), (9.8, .6), (10.4, 1.), (12., 1.)]
    PLAYERS = {'old': OLD, 'new': NEW}

    def test_crossover_window(self):
        window = crossover_window(self.PLAYERS)
        self.assertIsNotNone(window)
        self.assertAlmostEqual(window[0], 9.4)
        self.assertAlmostEqual(window[1], 10.5)
        cut = {'old': [(0., 1.), (9., 0.)], 'new': [(0., 0.), (9., 1.)]}
        self.assertIsNone(crossover_window(cut), 'a cut has no overlap')

    def test_arrival_after_the_crossover_passes(self):
        self.assertEqual(judge_arrival(9., {'started': 11., 'duration': 3.}, self.PLAYERS, True), [])

    def test_arrival_inside_the_crossover_fails(self):
        problems = judge_arrival(9., {'started': 9.6, 'duration': 3.}, self.PLAYERS, True)
        self.assertTrue(any('before the crossover ended' in p for p in problems), problems)

    def test_arrival_much_later_or_missing_fails(self):
        self.assertTrue(judge_arrival(9., {'started': 20., 'duration': 3.}, self.PLAYERS, True))
        self.assertTrue(judge_arrival(9., None, self.PLAYERS, True))

    def test_arrival_without_music(self):
        self.assertEqual(judge_arrival(5., {'started': 5.4, 'duration': 3.}, {}, False), [])
        self.assertTrue(judge_arrival(5., {'started': 9., 'duration': 3.}, {}, False))

    def test_bell_after_silence_passes_and_stray_bells_fail(self):
        music = {'m': [(0., 1.), (10., .5), (12., 0.), (20., 0.)]}
        silent = music_silent_at(music)
        self.assertEqual(silent, 12.)
        self.assertEqual(judge_bell(silent, [{'started': 12.5, 'duration': 15.}], music), [])
        self.assertTrue(judge_bell(silent, [], music), 'no bell')
        self.assertTrue(judge_bell(silent, [{'started': 12.5, 'duration': 15.}] * 2, music), 'two bells')
        self.assertTrue(judge_bell(silent, [{'started': 30., 'duration': 15.}], music), 'a bell 18 s late')
        self.assertTrue(judge_bell(silent, [{'started': 3., 'duration': 15.}], music), 'a bell 9 s early')
        self.assertTrue(judge_bell(None, [{'started': 12., 'duration': 15.}], music), 'a bell for a cancelled timer')
        self.assertEqual(judge_bell(None, [], music), [])

    def test_bell_during_a_room_change(self):
        music = self.PLAYERS
        window = crossover_window(music)
        self.assertTrue(judge_bell(10.6, [{'started': 9.8, 'duration': 15.}], music, crossover=window),
                        'the bell starts inside the crossover')
        self.assertEqual(judge_bell(10.6, [{'started': 10.7, 'duration': 15.}], music, crossover=window), [])

    def test_bell_and_arrival_overlap_fails(self):
        problems = judge_bell(12., [{'started': 12., 'duration': 15.}], {}, arrivals=[{'started': 14., 'duration': 3.}])
        self.assertTrue(any('overlaps' in p for p in problems), problems)

    def test_silence_rules(self):
        played = lambda level, **k: dict({'outcome': 'played', 'level': level, 'started': 5.}, **k)
        self.assertEqual(judge_silence(60, False, played(.5)), [])
        self.assertTrue(judge_silence(0, False, played(.1)), 'played at room volume 0')
        self.assertTrue(judge_silence(60, True, played(.3)), 'played with the music muted')
        self.assertTrue(judge_silence(30, False, played(.8)), 'louder than the room volume')
        self.assertEqual(judge_silence(0, False, {'outcome': 'skipped', 'level': 0., 'started': 5.}), [])
        self.assertTrue(judge_silence(0, False, {'outcome': 'skipped', 'level': 0., 'started': 5.}, unmuted_at=8.,
                                      entries_after_unmute=[played(.4, started=9.)]), 'a delayed ring after unmuting')


# ============================================================================================ product checks

def sandbox_env(home, **extra):
    runtime = Path(home) / 'run'
    runtime.mkdir(mode=0o700, exist_ok=True)
    env = dict(os.environ, HOME=home, XDG_RUNTIME_DIR=str(runtime), XDG_STATE_HOME=home + '/state',
               XDG_CONFIG_HOME=home + '/config', XDG_CACHE_HOME=home + '/cache', XDG_DATA_HOME=home + '/data',
               LISTENING_HUB_CATALOG=str(SOURCE / 'catalogue.json'),
               PYTHONPATH=os.pathsep.join(filter(None, [str(SOURCE), os.environ.get('PYTHONPATH', '')])))
    env.pop('LISTENING_HOURS_AT', None)
    env.pop('TZ', None)
    env.update(extra)
    return env


# --- criteria 2 and 15: the doorway's proposal through inspect, for many moments, one child process

PINS = []
for _season, _date, _offset in (('winter', '2026-01-15', '+02:00'), ('spring', '2026-04-15', '+03:00'),
                                ('summer', '2026-07-15', '+03:00'), ('autumn', '2026-10-15', '+03:00')):
    for _hour in range(24):
        PINS.append(('hel-%s-%02d' % (_season, _hour), '%sT%02d:30:00%s Europe/Helsinki' % (_date, _hour, _offset)))
PINS += [('sydney-july-noon', '2026-07-15T13:00:00+10:00 Australia/Sydney'),
         ('sydney-january-noon', '2026-01-15T13:00:00+11:00 Australia/Sydney'),
         ('nozone-night', '2026-07-15T23:30:00+00:00 Not/AZone'), ('nozone-noon', '2026-07-15T12:00:00+00:00 Not/AZone'),
         ('nozone-winter-3am', '2026-01-15T03:00:00+00:00 Not/AZone')]

INSPECT_PINS_CHILD = r'''
import contextlib, io, json, os, sys, tempfile
from pathlib import Path
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2])
from test_listening_session import FakeBackend
import room_session, session_service, session_client
controller = room_session.Controller(FakeBackend(), Path(tempfile.mkdtemp()) / 'controller')
service = session_service.Service(controller)
session_client.request = lambda action, arguments=None, *a, **k: service.execute(action, arguments or {})
import roomctl
pins = json.loads(sys.argv[3])
out = {}
for label, pin in pins:
    os.environ['LISTENING_HOURS_AT'] = pin
    sys.argv = ['listening-roomctl', 'inspect']
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = roomctl.main()
    lines = buffer.getvalue().strip().splitlines()
    try:
        report = json.loads(lines[-1])
    except Exception:
        report = {}
    out[label] = {'code': code, 'arrival': report.get('arrival'), 'room_hours': report.get('room_hours')}
controller.close()
print('JSON ' + json.dumps(out))
'''


def inspect_pins(pins=PINS):
    with tempfile.TemporaryDirectory(prefix='o16r-inspect-') as home:
        result = subprocess.run([sys.executable, '-c', INSPECT_PINS_CHILD, str(SOURCE), str(ROOT / 'tests'), json.dumps(pins)],
                                env=sandbox_env(home), capture_output=True, text=True, timeout=300)
    line = next((l[5:] for l in result.stdout.splitlines() if l.startswith('JSON ')), '')
    if not line:
        raise AssertionError('roomctl inspect child printed nothing: %s %s' % (result.stdout[-400:], result.stderr[-800:]))
    return json.loads(line)


def arrival_problems(report):
    """Problems with an `arrival` object as criterion 15 describes it; the proposal's fields are returned too."""
    if not isinstance(report, dict):
        return ['inspect has no `arrival` object (got %r)' % (type(report).__name__,)], None
    problems = []
    doorway, chimes = report.get('doorway'), report.get('chimes')
    proposal = None
    if not isinstance(doorway, dict):
        problems.append('arrival.doorway is missing')
    else:
        if doorway.get('state') not in DOORWAY_STATES:
            problems.append('arrival.doorway.state %r is not one of %s' % (doorway.get('state'), DOORWAY_STATES))
        proposal = doorway.get('proposal')
        if not isinstance(proposal, dict):
            problems.append('arrival.doorway.proposal is missing')
            proposal = None
        else:
            for key in ('room', 'phase', 'season', 'reason'):
                if not isinstance(proposal.get(key), str) or not proposal[key]:
                    problems.append('proposal.%s is missing or not text: %r' % (key, proposal.get(key)))
    if not isinstance(chimes, dict):
        problems.append('arrival.chimes is missing')
    else:
        if not isinstance(chimes.get('enabled'), bool):
            problems.append('arrival.chimes.enabled is not a bool: %r' % (chimes.get('enabled'),))
        if not isinstance(chimes.get('log'), list):
            problems.append('arrival.chimes.log is not a list')
    return problems, proposal


class DoorwayProposal(unittest.TestCase):
    """Criteria 2 and 15 without a window. Pins the hour with LISTENING_HOURS_AT (the product's own knob for
    screenshots and probes), so nothing depends on the wall clock."""

    @classmethod
    def setUpClass(cls):
        cls.reports = inspect_pins()

    def proposal(self, label):
        problems, proposal = arrival_problems(self.reports[label]['arrival'])
        self.assertEqual(problems, [], '%s: %s' % (label, problems))
        return proposal

    def test_inspect_reports_arrival_with_a_valid_shape(self):
        for label in ('hel-summer-13', 'hel-winter-23', 'nozone-night'):
            self.proposal(label)
        state = self.reports['hel-summer-13']['arrival']['doorway']['state']
        self.assertEqual(state, 'pending', 'nothing launched yet in a fresh state, yet the doorway is %r' % state)
        self.assertEqual(self.reports['hel-summer-13']['arrival']['chimes']['enabled'], True, 'chimes default on')
        self.assertEqual(self.reports['hel-summer-13']['arrival']['chimes']['log'], [], 'nothing has rung')

    def test_the_proposal_is_a_room_and_agrees_with_room_hours(self):
        for label, pin in PINS:
            proposal = self.proposal(label)
            self.assertIn(proposal['room'], BUILTIN_ROOMS, label)
            hours = self.reports[label]['room_hours']
            self.assertEqual((proposal['phase'], proposal['season']), (hours['phase'], hours['season']),
                             '%s: the proposal names the hour room_hours reports' % label)
            self.assertIn(proposal['phase'], PHASES)
            self.assertIn(proposal['season'], SEASONS)

    def test_the_reason_is_in_plain_words_and_names_the_hour_or_season(self):
        for label in ('hel-summer-13', 'hel-winter-23', 'hel-autumn-06', 'sydney-july-noon', 'nozone-night'):
            proposal = self.proposal(label)
            reason = proposal['reason'].lower()
            self.assertGreaterEqual(len(reason.split()), 3, '%s: a sentence, not a code: %r' % (label, proposal['reason']))
            words = set(PHASE_WORDS[proposal['phase']]) | {proposal['season'], 'night', 'evening', 'morning', 'afternoon', 'dawn', 'dusk', 'day'}
            self.assertTrue(any(w in reason for w in words), '%s: the reason names neither the hour nor the season: %r' % (label, proposal['reason']))

    def test_southern_hemisphere_swaps_the_seasons(self):
        self.assertEqual(self.proposal('sydney-july-noon')['season'], 'winter')
        self.assertEqual(self.proposal('sydney-january-noon')['season'], 'summer')

    def test_it_follows_the_hour_and_the_season(self):
        by_hour = {self.proposal('hel-summer-%02d' % h)['room'] for h in range(24)}
        self.assertGreaterEqual(len(by_hour), 3, 'over 24 hours of one day the rooms are %s' % sorted(by_hour))
        grid = {self.proposal(label)['room'] for label, _ in PINS if label.startswith('hel-')}
        self.assertGreaterEqual(len(grid), 4, 'over hours and seasons the rooms are %s' % sorted(grid))
        for season in SEASONS:
            rooms = {self.proposal('hel-%s-%02d' % (season, h))['room'] for h in range(24)}
            self.assertGreaterEqual(len(rooms), 2, '%s: one room all day: %s' % (season, sorted(rooms)))

    def test_same_moment_same_room(self):
        pins = [PINS[3], PINS[40], PINS[77], PINS[-1]]
        again = inspect_pins(pins)
        for label, _ in pins:
            self.assertEqual(self.proposal(label), arrival_problems(again[label]['arrival'])[1], label)

    def test_no_usable_time_zone_the_clock_decides(self):
        for label, phase in (('nozone-night', 'night'), ('nozone-noon', 'day'), ('nozone-winter-3am', 'night')):
            proposal = self.proposal(label)
            self.assertEqual(proposal['phase'], phase, '%s: without a zone night is 22-06, day otherwise' % label)
            self.assertIn(proposal['room'], BUILTIN_ROOMS)
        self.assertEqual(self.proposal('nozone-winter-3am')['season'], 'winter')


class ChimeRender(unittest.TestCase):
    """Criteria 9 and 10: `roomctl.py chime KIND [--room ID] --out FILE` and the audio it writes."""

    def render(self, home, kind, name, room=None):
        out = Path(home) / name
        command = [sys.executable, str(SOURCE / 'roomctl.py'), 'chime', kind] + (['--room', room] if room else []) + ['--out', str(out)]
        started = time.monotonic()
        result = subprocess.run(command, env=sandbox_env(home), capture_output=True, text=True, timeout=60)
        took = time.monotonic() - started
        self.assertEqual(result.returncode, 0, 'roomctl chime %s failed (%d): %s' % (kind, result.returncode, result.stderr[-600:] or result.stdout[-300:]))
        self.assertTrue(out.is_file(), 'chime %s wrote no file' % kind)
        return out, took

    def test_arrival_chimes_meet_the_audio_bounds_for_every_room(self):
        with tempfile.TemporaryDirectory(prefix='o16r-chime-') as home:
            for room in [None] + BUILTIN_ROOMS:
                path, took = self.render(home, 'arrival', 'arrival-%s.wav' % (room or 'default'), room)
                samples, rate = load_wav(path)
                self.assertEqual(judge_chime('arrival', samples, rate), [], 'arrival chime for %s' % room)
                self.assertLess(took, 5., 'rendering took %.1f s for %s' % (took, room))

    def test_the_closing_bell_meets_the_audio_bounds_and_fades_long(self):
        with tempfile.TemporaryDirectory(prefix='o16r-bell-') as home:
            for room in (None, 'midnight-library', 'long-chant'):
                path, took = self.render(home, 'closing', 'closing-%s.wav' % (room or 'default'), room)
                samples, rate = load_wav(path)
                self.assertEqual(judge_chime('closing', samples, rate), [], 'closing bell for %s' % room)
                self.assertLess(took, 5., 'rendering took %.1f s' % took)

    def test_same_request_same_samples(self):
        with tempfile.TemporaryDirectory(prefix='o16r-same-') as home:
            for kind in ('arrival', 'closing'):
                first, _ = self.render(home, kind, kind + '-1.wav', 'night-drive')
                second, _ = self.render(home, kind, kind + '-2.wav', 'night-drive')
                self.assertTrue(np.array_equal(load_wav(first)[0], load_wav(second)[0]), '%s is not deterministic' % kind)

    def test_an_unknown_kind_or_unwritable_output_fails_cleanly(self):
        with tempfile.TemporaryDirectory(prefix='o16r-bad-') as home:
            for command in (['chime', 'dinner', '--out', home + '/x.wav'], ['chime', 'arrival', '--out', home + '/no/such/dir/x.wav']):
                result = subprocess.run([sys.executable, str(SOURCE / 'roomctl.py')] + command, env=sandbox_env(home),
                                        capture_output=True, text=True, timeout=60)
                self.assertNotEqual(result.returncode, 0, command)
                self.assertNotIn('Traceback', result.stderr, 'a plain message, not a traceback: %s' % result.stderr[-300:])


# --- criteria 13 and 14: the presenter's request against a fake endpoint

def wav_bytes(seconds=.2, rate=8000):
    out = io.BytesIO()
    with wave.open(out, 'wb') as value:
        value.setparams((1, 2, rate, int(rate * seconds), 'NONE', ''))
        value.writeframes(b'\0\0' * int(rate * seconds))
    return out.getvalue()


class FakeEndpoint:
    """A loopback server that answers the presenter's chat and speech requests and keeps what it was sent."""

    def __init__(self, text='A short link.'):
        self.requests, self.text, outer = [], text, self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                try:
                    payload = json.loads(body)
                except ValueError:
                    payload = None
                outer.requests.append((self.path, payload))
                if self.path.endswith('/chat/completions'):
                    data = json.dumps({'choices': [{'message': {'content': outer.text}}]}).encode()
                    kind = 'application/json'
                else:
                    data, kind = wav_bytes(), 'audio/wav'
                self.send_response(200)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = 'http://127.0.0.1:%d' % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def chats(self):
        return [p for path, p in self.requests if path.endswith('/chat/completions')]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def closed_port_url():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return 'http://127.0.0.1:%d' % probe.getsockname()[1]


class PresenterHour(unittest.TestCase):
    """Criteria 13 and 14. The request body the language endpoint received is read as lower-case text."""
    STATION = {'id': 'night-radio', 'presenter': {'enabled': True, 'budget': {'every_tracks': 4, 'max_seconds': 18}}}
    TRACK = {'name': 'Slow Water', 'artist': 'Example Quartet', 'album': 'Glass'}
    RECORD = {'origin': 'library', 'item_id': 'track-1', 'identities': [
        {'provider': 'jellyfin', 'name': 'title', 'value': 'Slow Water'},
        {'provider': 'jellyfin', 'name': 'artist', 'value': 'Example Quartet'}]}

    def setUp(self):
        sys.path.insert(0, str(SOURCE))
        self.home = tempfile.TemporaryDirectory(prefix='o16r-presenter-')
        self.env = mock.patch.dict(os.environ, sandbox_env(self.home.name), clear=False)
        self.env.start()
        for key in ('LISTENING_HOURS_AT', 'TZ'):
            os.environ.pop(key, None)
        import online_services, presenter, room_hours
        self.online_services, self.presenter, self.room_hours = online_services, presenter, room_hours

    def tearDown(self):
        self.env.stop()
        self.home.cleanup()

    def connect(self, llm, voice=None):
        folder = Path(os.environ['XDG_CONFIG_HOME']) / 'listening-hub'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'connections.json').write_text(json.dumps({'presenter_llm': {'endpoint': llm},
                                                              'presenter_voice': {'endpoint': voice or llm}}))

    def segment(self, pin, endpoint, record=None, track=None, timeout=3):
        os.environ['LISTENING_HOURS_AT'] = pin
        self.connect(endpoint.url if hasattr(endpoint, 'url') else endpoint)
        value = self.presenter.Presenter()
        result = value.prepare(self.STATION, self.TRACK if track is None else track,
                               self.RECORD if record is None else record, timeout=timeout)
        return value, result

    def prompt(self, server):
        chats = server.chats()
        self.assertEqual(len(chats), 1, 'one chat request expected, got %d' % len(chats))
        return json.dumps(chats[0], ensure_ascii=False).lower(), chats[0]

    def request_for(self, pin):
        server = FakeEndpoint()
        try:
            self.segment(pin, server)
            return self.prompt(server)[0]
        finally:
            server.close()

    def test_the_request_carries_the_phase_and_the_season(self):
        cases = [('2026-01-15T23:30:00+02:00 Europe/Helsinki', 'winter'), ('2026-07-15T13:00:00+03:00 Europe/Helsinki', 'summer'),
                 ('2026-10-15T19:00:00+03:00 Europe/Helsinki', 'autumn'), ('2026-04-15T08:00:00+03:00 Europe/Helsinki', 'spring')]
        for pin, season in cases:
            text = self.request_for(pin)
            state = self.room_hours.state(*self.room_hours.pinned())
            self.assertEqual(state['season'], season)
            self.assertTrue(any(w in text for w in PHASE_WORDS[state['phase']]),
                            '%s (phase %s): no word of %s in the request: %s' % (pin, state['phase'], PHASE_WORDS[state['phase']], text[:300]))
            self.assertIn(season, text, '%s: the season is not in the request' % pin)
            for other in set(SEASONS) - {season}:
                self.assertNotIn(other, text, '%s: names %s as well as %s' % (pin, other, season))

    def test_the_request_changes_with_the_hour(self):
        night = self.request_for('2026-01-15T23:30:00+02:00 Europe/Helsinki')
        day = self.request_for('2026-07-15T13:00:00+03:00 Europe/Helsinki')
        self.assertNotEqual(night, day)
        for word in DAY_ONLY:
            self.assertNotIn(word, night, 'a night request that says %r' % word)
        for word in NIGHT_ONLY:
            self.assertNotIn(word, day, 'a day request that says %r' % word)

    def test_the_southern_hemisphere_swaps_the_season(self):
        text = self.request_for('2026-07-15T13:00:00+10:00 Australia/Sydney')
        self.assertIn('winter', text)
        self.assertNotIn('summer', text)

    def test_no_usable_time_zone_carries_the_clock_phase(self):
        text = self.request_for('2026-07-15T23:30:00+00:00 Not/AZone')
        self.assertTrue(any(w in text for w in PHASE_WORDS['night']), text[:300])
        text = self.request_for('2026-07-15T12:00:00+00:00 Not/AZone')
        self.assertTrue(any(w in text for w in PHASE_WORDS['day']), text[:300])
        self.assertNotIn('night', text)

    def test_unreadable_zone_data_never_fails_a_segment(self):
        os.environ['TZ'] = 'Nowhere/Never'
        os.environ.pop('LISTENING_HOURS_AT', None)
        server = FakeEndpoint()
        try:
            self.connect(server.url)
            with mock.patch.object(self.room_hours, 'state', side_effect=OSError('no zone data')), \
                    mock.patch.object(self.room_hours, 'zone_coordinates', side_effect=OSError('no zone data')):
                value = self.presenter.Presenter()
                result = value.prepare(self.STATION, self.TRACK, self.RECORD, timeout=3)
            self.assertIsNotNone(result, 'hour context that cannot be worked out must not drop the segment: %s' % value.snapshot())
            self.assertEqual(len(server.chats()), 1)
        finally:
            server.close()

    def test_no_coordinates_and_the_captured_metadata_stays(self):
        server = FakeEndpoint()
        try:
            self.segment('2026-07-15T13:00:00+03:00 Europe/Helsinki', server)
            text, payload = self.prompt(server)
        finally:
            server.close()
        self.assertIn('slow water', text)
        self.assertIn('example quartet', text)
        self.assertIn('library:track-1', text, 'the metadata receipts still travel with the request')
        self.assertNotRegex(text, r'lat(itude)?|lon(gitude)?', 'the request must not carry coordinates')

    def test_the_hour_alone_never_starts_a_request(self):
        server = FakeEndpoint()
        try:
            value, result = self.segment('2026-01-15T23:30:00+02:00 Europe/Helsinki', server, record={'origin': 'x'}, track={})
            self.assertIsNone(result)
            self.assertEqual(server.requests, [], 'no captured metadata, so no request even though the hour is known')
            self.assertEqual(value.snapshot()['segments'][-1]['reason'], 'no captured metadata')
        finally:
            server.close()

    def test_an_endpoint_that_is_down_is_a_quiet_drop_in_time(self):
        started = time.monotonic()
        value, result = self.segment('2026-01-15T23:30:00+02:00 Europe/Helsinki', closed_port_url(), timeout=2)
        took = time.monotonic() - started
        self.assertIsNone(result)
        self.assertLess(took, 2 + 1, 'the drop took %.1f s' % took)
        snapshot = value.snapshot()
        self.assertEqual(snapshot['segments'][-1]['reason'], 'language unavailable')
        self.assertTrue(snapshot['status'], 'a plain message says why')

    def test_an_endpoint_that_refuses_is_a_quiet_drop(self):
        class Refuse(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get('Content-Length') or 0))
                self.send_response(503)
                self.end_headers()

        server = ThreadingHTTPServer(('127.0.0.1', 0), Refuse)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            value, result = self.segment('2026-01-15T23:30:00+02:00 Europe/Helsinki', 'http://127.0.0.1:%d' % server.server_address[1])
        finally:
            server.shutdown()
            server.server_close()
        self.assertIsNone(result)
        self.assertEqual(value.snapshot()['segments'][-1]['reason'], 'language unavailable')

    def test_a_working_endpoint_still_gives_a_segment_whose_script_is_what_the_model_wrote(self):
        server = FakeEndpoint(text='Quiet hours now.')
        try:
            value, result = self.segment('2026-01-15T23:30:00+02:00 Europe/Helsinki', server)
            self.assertIsNotNone(result, value.snapshot())
            self.assertEqual(result['text'], 'Quiet hours now.')
            speech = [p for path, p in server.requests if path.endswith('/audio/speech')]
            self.assertEqual([p['input'] for p in speech], ['Quiet hours now.'])
        finally:
            server.close()


class Documentation(unittest.TestCase):
    """Criterion 17. README (the tour and the preferences), CHANGELOG, the programme plan's P1."""

    def test_readme(self):
        text = (ROOT / 'README.md').read_text()
        self.assertRegex(text, r'(?i)doorway', 'README describes the doorway')
        self.assertGreaterEqual(len(re.findall(r'(?i)arrival chime', text)), 2, 'README names the arrival chime in the tour and in the preferences')
        self.assertRegex(text, r'(?i)closing bell', 'README describes the closing bell')

    def test_changelog(self):
        text = (ROOT / 'CHANGELOG.md').read_text()
        # Revision at release (2026-12-06): one section counts, [Unreleased] or the first release after 2.10.0 (the heading
        # directly above [2.10.0]); no other section.
        parts = re.split(r'(?m)^## \[([^\]]+)\][^\n]*\n', text)
        sections = dict(zip(parts[1::2], parts[2::2]))
        order = parts[1::2]
        counted = [sections['Unreleased']] if 'Unreleased' in sections else []
        if '2.10.0' in order and order.index('2.10.0') > 0 and order[order.index('2.10.0') - 1] != 'Unreleased':
            counted.append(sections[order[order.index('2.10.0') - 1]])
        self.assertTrue(any(re.search(r'(?i)doorway', s) and re.search(r'(?i)closing bell', s) and re.search(r'(?i)presenter', s) for s in counted),
                        'CHANGELOG [Unreleased] or the first release after 2.10.0 describes the doorway, the closing bell and the hour-aware presenter')

    def test_programme_plan_note(self):
        text = (ROOT / 'docs/plans/listening-room-programme.md').read_text()
        p1 = text.split('### P1', 1)[1].split('### P2', 1)[0] if '### P1' in text else ''
        self.assertRegex(p1, r'(?i)hour', 'the programme plan\'s P1 notes that the presenter knows the hour and season')


if __name__ == '__main__':
    unittest.main()
