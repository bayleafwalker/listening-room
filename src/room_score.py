"""Every room has its own score: original generative music, composed by code from a seed.

Each room has a profile (key, mode, tempo, chord progression and instrument palette); any
other room id gets a profile chosen by its seed. The score is a seamless stereo loop: every
note, pad and reverb tail wraps around one circular buffer, so the end flows into the start.
Nothing is sampled or recorded and nothing is fetched; output is CC0-1.0 like the beds.

Rendering takes a few seconds, so it happens on first use and the result is cached under
$XDG_CACHE_HOME/listening-hub/scores/. Usage for a one-off render:

    python3 room_score.py ROOM_ID OUTPUT.(ogg|wav) [--seconds N]
"""
import argparse
import functools
import hashlib
import os
import re
import time
from pathlib import Path
import tempfile

import numpy as np

VERSION = 2
RATE = 32000
SECONDS = 150
TARGET_DBFS = -23.0
PEAK_CEILING = 10 ** (-3.2 / 20)

MODES = {
    'ionian': (0, 2, 4, 5, 7, 9, 11), 'dorian': (0, 2, 3, 5, 7, 9, 10), 'phrygian': (0, 1, 3, 5, 7, 8, 10),
    'lydian': (0, 2, 4, 6, 7, 9, 11), 'mixolydian': (0, 2, 4, 5, 7, 9, 10), 'aeolian': (0, 2, 3, 5, 7, 8, 10),
}
NOTE_NAMES = ('C', 'C#', 'D', 'Eb', 'E', 'F', 'F#', 'G', 'Ab', 'A', 'Bb', 'B')

# Hand-chosen for the built-in rooms. root: MIDI note of the tonic; progression: scale degrees
# (1-based); lead: the melodic voice; pad: the sustained bed; density: notes per beat (0..1).
PROFILES = {
    'midnight-library': {'root': 50, 'mode': 'aeolian', 'tempo': 56, 'progression': (1, 6, 3, 7),
                         'lead': 'felt', 'pad': 'warm', 'density': .42, 'reverb': 3.2,
                         'words': 'felt piano over a warm string bed, D minor, slow'},
    'night-drive': {'root': 57, 'mode': 'dorian', 'tempo': 74, 'progression': (1, 4, 6, 5),
                    'lead': 'glass', 'pad': 'bright', 'density': .55, 'reverb': 2.6,
                    'words': 'glassy arpeggios over a soft synth pad, A dorian'},
    'northern-quiet': {'root': 52, 'mode': 'lydian', 'tempo': 44, 'progression': (1, 2, 1, 5),
                       'lead': 'bell', 'pad': 'warm', 'density': .16, 'reverb': 4.5,
                       'words': 'sparse bells over a long open drone, E lydian'},
    'velvet-circuit': {'root': 58, 'mode': 'mixolydian', 'tempo': 86, 'progression': (1, 4, 7, 4),
                       'lead': 'vibes', 'pad': 'organ', 'density': .5, 'reverb': 2.0, 'swing': .62,
                       'words': 'swung vibraphone over a soft organ, B-flat mixolydian'},
    'after-hours': {'root': 54, 'mode': 'aeolian', 'tempo': 80, 'progression': (1, 6, 4, 5),
                    'lead': 'glass', 'pad': 'bright', 'density': .6, 'reverb': 2.8,
                    'words': 'bright glass notes over a neon pad, F-sharp minor'},
    'atomic-lounge': {'root': 60, 'mode': 'lydian', 'tempo': 70, 'progression': (1, 2, 4, 1),
                      'lead': 'vibes', 'pad': 'organ', 'density': .4, 'reverb': 2.4, 'swing': .58,
                      'words': 'lounge vibraphone and a valve organ, C lydian'},
    'finnish-discoveries': {'root': 55, 'mode': 'ionian', 'tempo': 64, 'progression': (1, 5, 6, 4),
                            'lead': 'pluck', 'pad': 'warm', 'density': .5, 'reverb': 2.6, 'pentatonic': True,
                            'words': 'kantele-like plucks in G major pentatonic, a midsummer bed'},
    'wizard-valley': {'root': 50, 'mode': 'dorian', 'tempo': 54, 'progression': (1, 7, 4, 1),
                      'lead': 'pluck', 'pad': 'choir', 'density': .38, 'reverb': 3.8,
                      'words': 'harp-like plucks over a wordless choir, D dorian'},
    'long-chant': {'root': 48, 'mode': 'phrygian', 'tempo': 40, 'progression': (1, 2, 1, 7),
                   'lead': 'bell', 'pad': 'choir', 'density': .22, 'reverb': 5.0, 'drone': .5,
                   'words': 'low chant voices and temple bells, C phrygian'},
}


def _seed(room_id):
    return int.from_bytes(hashlib.sha256(('room-score:%d:%s' % (VERSION, room_id)).encode()).digest()[:8], 'big')


def profile(room_id):
    """The room's profile; a seeded one for rooms without a hand-chosen profile."""
    room_id = (room_id or '').removeprefix('room-')
    if room_id in PROFILES:
        return dict(PROFILES[room_id], room_id=room_id)
    rng = np.random.default_rng(_seed(room_id))
    mode = str(rng.choice(sorted(MODES)))
    root = int(rng.integers(48, 60))
    progressions = ((1, 6, 3, 7), (1, 4, 6, 5), (1, 2, 1, 5), (1, 5, 6, 4), (1, 7, 4, 1))
    return {'room_id': room_id, 'root': root, 'mode': mode, 'tempo': int(rng.integers(44, 80)),
            'progression': progressions[int(rng.integers(len(progressions)))],
            'lead': str(rng.choice(['felt', 'bell', 'pluck', 'glass', 'vibes'])),
            'pad': str(rng.choice(['warm', 'choir', 'organ'])), 'density': float(rng.uniform(.2, .5)),
            'reverb': float(rng.uniform(2.5, 4.5)),
            'words': 'a seeded score in %s %s' % (NOTE_NAMES[root % 12], mode)}


def describe(room_id):
    value = profile(room_id)
    return {'room_id': value['room_id'], 'key': '%s %s' % (NOTE_NAMES[value['root'] % 12], value['mode']),
            'tempo': value['tempo'], 'lead': value['lead'], 'pad': value['pad'], 'words': value['words'],
            'version': VERSION}


def _hz(note):
    return 440.0 * 2 ** ((note - 69) / 12)


def _scale_note(root, steps, degree):
    """MIDI note for a 0-based scale degree (may exceed one octave)."""
    octave, index = divmod(degree, len(steps))
    return root + 12 * octave + steps[index]


# -- voices: each returns a mono numpy array -----------------------------------------------

def _envelope(n, attack, rate):
    a = max(1, int(attack * rate))
    env = np.ones(n)
    env[:a] = np.linspace(0, 1, a) ** 2 if a < n else np.linspace(0, 1, n) ** 2
    return env


def _note(kind, hz, seconds, rate, rng):
    n = int(seconds * rate)
    t = np.arange(n) / rate
    if kind == 'bell':          # two-operator FM with a decaying index: a soft temple bell
        index = 2.2 * np.exp(-t * 1.6)
        mod = np.sin(2 * np.pi * hz * 2.76 * t)
        out = np.sin(2 * np.pi * hz * t + index * mod) * np.exp(-t * 0.9)
        out += 0.25 * np.sin(2 * np.pi * hz * 4.07 * t) * np.exp(-t * 3)
    elif kind == 'felt':        # felt piano: few harmonics, fast upper decay, a soft attack
        out = sum((0.8 ** k) * np.sin(2 * np.pi * hz * k * (1 + 0.0004 * k * k) * t) * np.exp(-t * (0.9 + 0.9 * k))
                  for k in range(1, 6))
    elif kind == 'pluck':       # harp/kantele: bright attack, upper partials die first
        out = sum((1 / k) * np.sin(2 * np.pi * hz * k * t + rng.random()) * np.exp(-t * (1.1 + 1.4 * k))
                  for k in range(1, 9))
    elif kind == 'glass':       # glassy sine with a bright inharmonic shimmer
        out = (np.sin(2 * np.pi * hz * t) * np.exp(-t * 1.3)
               + 0.35 * np.sin(2 * np.pi * hz * 2.0 * t) * np.exp(-t * 2.2)
               + 0.18 * np.sin(2 * np.pi * hz * 5.4 * t) * np.exp(-t * 4.0))
    else:                       # vibes: the 1:4:10 bar partials and a slow, shallow vibrato
        trem = 1 - 0.18 * (0.5 - 0.5 * np.cos(2 * np.pi * 2.4 * t))
        out = (np.sin(2 * np.pi * hz * t) * np.exp(-t * 0.8)
               + 0.3 * np.sin(2 * np.pi * hz * 4 * t) * np.exp(-t * 2.5)
               + 0.08 * np.sin(2 * np.pi * hz * 10 * t) * np.exp(-t * 6)) * trem
    return out * _envelope(n, 0.012 if kind != 'felt' else 0.02, rate)


def _pad_voice(kind, hz, n, rate, rng):
    t = np.arange(n) / rate
    detune = 1 + rng.uniform(.0008, .0018)
    phase = rng.random(4) * 2 * np.pi
    if kind == 'choir':         # wordless 'ah': harmonics shaped by two vowel formants
        harmonics = np.arange(1, 16)
        freqs = hz * harmonics
        weights = np.exp(-((freqs - 700) / 260) ** 2) + 0.6 * np.exp(-((freqs - 1150) / 300) ** 2) + 0.25 / harmonics
    elif kind == 'organ':       # odd harmonics, a soft valve organ
        harmonics = np.array([1, 2, 3, 4, 6, 8])
        weights = np.array([1, .5, .35, .2, .12, .08])
    elif kind == 'bright':
        harmonics = np.arange(1, 10)
        weights = 1 / harmonics ** 1.1
    else:                       # warm strings
        harmonics = np.arange(1, 8)
        weights = 1 / harmonics ** 1.6
    vibrato = 1 + 0.0025 * np.sin(2 * np.pi * 0.21 * t + phase[0])
    cycles = np.cumsum(np.full(n, hz) * vibrato) / rate          # phase in cycles
    # One wavetable cycle of the summed harmonics (band-limited below Nyquist), read twice:
    # once in tune and once slightly sharp, for a slow chorus.
    size = 4096
    grid = np.arange(size) / size * 2 * np.pi
    table = np.zeros(size)
    for harmonic, weight in zip(harmonics, weights):
        if hz * harmonic * detune > rate * .45:
            break
        table += weight * np.sin(harmonic * grid + phase[1] * harmonic)
    out = (table[(cycles * size).astype(np.int64) % size]
           + table[((cycles * detune + phase[2] / (2 * np.pi)) * size).astype(np.int64) % size])
    return out / max(1e-9, np.abs(weights).sum())


# -- composition -----------------------------------------------------------------------------

def _place(buffer, start, signal, gains):
    """Add a mono signal into the circular stereo buffer at start with (left, right) gains."""
    n = buffer.shape[0]
    index = (start + np.arange(signal.size)) % n
    np.add.at(buffer[:, 0], index, signal * gains[0])
    np.add.at(buffer[:, 1], index, signal * gains[1])


def _pan(position):
    angle = (position + 1) * np.pi / 4
    return np.cos(angle), np.sin(angle)


def _reverb(dry, seconds, rate, rng, wet=.34):
    """Circular convolution with a decorrelated, darkening noise tail: the loop stays seamless."""
    n = dry.shape[0]
    length = min(n, int(seconds * rate))
    t = np.arange(length) / rate
    out = np.empty_like(dry)
    for channel in range(2):
        impulse = np.zeros(n)
        tail = rng.standard_normal(length) * np.exp(-6.9 * t / seconds)
        tail[:int(.012 * rate)] = 0        # a short pre-delay
        impulse[:length] = tail
        spectrum = np.fft.rfft(impulse)
        freqs = np.fft.rfftfreq(n, 1 / rate)
        spectrum *= 1 / (1 + (freqs / 2600) ** 2)     # air absorbs the highs
        wet_signal = np.fft.irfft(np.fft.rfft(dry[:, channel]) * spectrum, n)
        wet_signal *= np.sqrt(np.mean(dry[:, channel] ** 2) / max(1e-12, np.mean(wet_signal ** 2)))
        out[:, channel] = (1 - wet) * dry[:, channel] + wet * wet_signal
    return out


def render(room_id, seconds=SECONDS, rate=RATE):
    """The room's score as float32 stereo samples (n, 2), deterministic for room and version."""
    value = profile(room_id)
    rng = np.random.default_rng(_seed(value['room_id']))
    n = int(seconds * rate)
    beat = 60 / value['tempo']
    bar = 4 * beat
    chord_bars = 2 if value['tempo'] < 60 else 4
    chord_len = chord_bars * bar
    chords = max(4, int(round(seconds / chord_len)))
    chord_len = seconds / chords          # fit a whole number of chords into the loop
    steps = MODES[value['mode']]
    progression = value['progression']
    pad = np.zeros((n, 2))
    lead = np.zeros((n, 2))
    root = value['root']
    for index in range(chords):
        degree = progression[index % len(progression)] - 1
        tones = [_scale_note(root, steps, degree + k) for k in (0, 2, 4)]
        tones = [t + 12 if t < root else t for t in tones]
        if index % 2:
            tones.append(_scale_note(root, steps, degree + 6))       # a seventh every other chord
        start = int(index * chord_len * rate)
        length = int(chord_len * 1.5 * rate)                          # overlaps the next chord
        fade = np.sin(np.pi * np.arange(length) / length) ** 2
        for voice, tone in enumerate(tones):
            signal = _pad_voice(value['pad'], _hz(tone), length, rate, rng) * fade
            _place(pad, start, signal, _pan(-.5 + voice / max(1, len(tones) - 1)))
        # The motif belongs to the chord degree, so returning chords return their phrase.
        motif = np.random.default_rng((_seed(value['room_id']) + degree) % 2 ** 63)
        slots = int(chord_len / beat * 2)                             # eighth notes
        for slot in range(slots):
            if motif.random() > value['density'] * .5:
                continue
            swing = value.get('swing', .5)
            offset = (slot // 2) * beat + (beat * swing if slot % 2 else 0)
            pool = ([0, 2, 4, 7, 9] if value.get('pentatonic') else [0, 2, 4, 6, 7, 9])
            step = degree + int(motif.choice(pool))
            note = _scale_note(root + 12, steps, step)
            if value.get('pentatonic'):
                note = root + 12 + [0, 2, 4, 7, 9, 12, 14, 16, 19, 21][int(motif.integers(10))]
            if rng.random() < .15:                                    # a little variation each time
                note += 12 if note < root + 24 else -12
            length_s = 2.6 if value['lead'] in ('bell', 'vibes') else 2.0
            signal = _note(value['lead'], _hz(note), length_s, rate, rng) * float(rng.uniform(.55, .9))
            _place(lead, int((index * chord_len + offset + rng.normal(0, .008)) * rate), signal,
                   _pan(float(rng.uniform(-.6, .6))))
    t = np.arange(n) / rate
    drone_level = value.get('drone', .25)
    # Each partial is rounded to a whole number of cycles in the loop, so its phase meets itself at
    # the wrap (an unrounded drone jumps in phase there: a click every loop). At most 1/seconds Hz off.
    low, fifth = (round(_hz(note) * seconds) / seconds for note in (root - 12, root - 5))
    drone = np.sin(2 * np.pi * low * t) + .3 * np.sin(2 * np.pi * fifth * t)
    drone *= drone_level * (0.75 + 0.25 * np.sin(2 * np.pi * t / seconds * 3))   # whole cycles: seamless
    mix = 0.55 * pad / max(1e-9, np.sqrt(np.mean(pad ** 2))) + 0.45 * lead / max(1e-9, np.sqrt(np.mean(lead ** 2)))
    mix += (drone / max(1e-9, np.sqrt(np.mean(drone ** 2))) * .3 * drone_level)[:, None]
    mix = _reverb(mix, value['reverb'], rate, rng)
    mix -= mix.mean(axis=0)
    return _level(mix).astype(np.float32)


def _level(mix):
    """RMS to TARGET_DBFS, then a soft limiter below PEAK_CEILING, then RMS once more."""
    for _ in range(3):
        rms = np.sqrt(np.mean(mix ** 2))
        mix = mix * (10 ** (TARGET_DBFS / 20) / max(rms, 1e-12))
        knee = PEAK_CEILING * .7
        over = np.abs(mix) > knee
        mix[over] = np.sign(mix[over]) * (knee + (PEAK_CEILING - knee) * np.tanh((np.abs(mix[over]) - knee) / (PEAK_CEILING - knee)))
    return mix


# -- files -----------------------------------------------------------------------------------

def cache_directory():
    root = os.environ.get('XDG_CACHE_HOME') or str(Path.home() / '.cache')
    return Path(root) / 'listening-hub' / 'scores'


@functools.lru_cache(maxsize=1)
def _extension():
    try:
        import soundfile
        return 'ogg' if 'OGG' in soundfile.available_formats() else 'wav'
    except (ImportError, OSError):
        return 'wav'


def write(samples, path, rate=RATE):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix='.' + path.stem, suffix=path.suffix)
    os.close(handle)
    try:
        if path.suffix == '.ogg':
            import soundfile
            # In blocks: libsndfile's Vorbis encoder crashes on one very large write.
            with soundfile.SoundFile(temporary, 'w', rate, 2, format='OGG', subtype='VORBIS') as output:
                for start in range(0, len(samples), rate):
                    output.write(samples[start:start + rate])
        else:
            import wave
            pcm = (np.clip(samples, -1, 1) * 32767).astype('<i2')
            with wave.open(temporary, 'wb') as output:
                output.setnchannels(2)
                output.setsampwidth(2)
                output.setframerate(rate)
                output.writeframes(pcm.tobytes())
        os.replace(temporary, path)     # never a half-written score at the final name
    finally:
        Path(temporary).unlink(missing_ok=True)
    return path


ROOM_ID = re.compile(r'[a-z0-9][a-z0-9-]*')
RENDER_TIMEOUT = 120
ORPHAN_AGE = 300        # seconds: a temporary file this old belongs to a render that died


def room_identity(room_id):
    """The room id a score is cached under (lower-case letters, digits and dashes), or ValueError."""
    room_id = (room_id or '').removeprefix('room-')
    if not ROOM_ID.fullmatch(room_id):
        raise ValueError('Choose a room for its score')
    return room_id


def path_for(room_id):
    return cache_directory() / ('%s-v%d.%s' % (room_identity(room_id), VERSION, _extension()))


def _tidy(room_id, keep):
    """Remove this room's other score versions, and any render's temporary file left by a crash."""
    directory = cache_directory()
    if not directory.is_dir():
        return
    mine = re.compile(re.escape(room_id) + r'-v\d+\.(ogg|wav)')
    orphan = re.compile(r'\.[a-z0-9][a-z0-9-]*-v\d+.*\.(ogg|wav)')
    for path in directory.iterdir():
        try:
            if path != keep and mine.fullmatch(path.name):
                path.unlink(missing_ok=True)
            elif orphan.fullmatch(path.name) and time.time() - path.stat().st_mtime > ORPHAN_AGE:
                path.unlink(missing_ok=True)
        except OSError:
            pass


def ensure(room_id, cancel_event=None):
    """The cached score file for a room, rendering it first if needed.

    The render runs in a separate process: it briefly needs several hundred MB, which a long-lived
    session service should not keep. Setting cancel_event stops it within a tenth of a second.
    No network is involved either way."""
    room_id = room_identity(room_id)
    path = path_for(room_id)
    if path.is_file() and path.stat().st_size > 0:
        return path
    _tidy(room_id, path)
    import subprocess
    import sys
    try:
        process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), room_id, str(path)],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as error:
        raise ValueError('The room score could not be made on this computer') from error
    deadline = time.monotonic() + RENDER_TIMEOUT
    try:
        while process.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                raise ValueError('Room score cancelled')
            if time.monotonic() > deadline:
                raise ValueError('The room score could not be made on this computer')
            time.sleep(.1)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    if process.returncode or not path.is_file():
        raise ValueError('The room score could not be made on this computer')
    return path


SOURCE_PREFIX = 'score-'


def presets(rooms):
    """Offline-sound entries for room scores: [{'id': 'score-<room>', ...}] for (id, name) pairs."""
    return [{'id': SOURCE_PREFIX + room_id, 'name': 'Room score · ' + name, 'outdoor': False, 'kind': 'local',
             'source_id': SOURCE_PREFIX + room_id, 'score': True, 'available': True, 'license': 'CC0-1.0',
             'description': 'An original generative score for %s: %s. Made on this computer.' % (name, profile(room_id)['words']),
             'provenance': 'Original generative synthesis, seeded per room; no samples or recordings'}
            for room_id, name in rooms]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('room')
    parser.add_argument('output')
    parser.add_argument('--seconds', type=float, default=SECONDS)
    args = parser.parse_args(argv)
    write(render(args.room, seconds=args.seconds), args.output)


if __name__ == '__main__':
    main()
