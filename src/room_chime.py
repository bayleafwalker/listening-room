"""The arrival chime and the closing bell: small ceremonies, synthesised on this computer.

Like the room scores, nothing here is sampled or fetched. A chime is a few struck-bell notes (inharmonic partials
over the room's own key, from `room_score`'s profile), a pure function of (kind, room): the same request writes the
same samples. Both are kept well below a room score's loudness and start and end in silence.

    python3 roomctl.py chime arrival|closing [--room ID] --out FILE.wav

Playing one is a single short-lived mpv, spawned like the presenter's voice (`play`).
"""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import uuid
import wave

import numpy as np

import mpv_ipc
import room_score

VERSION = 1
RATE = 32000
KINDS = ('arrival', 'closing')
SECONDS = {'arrival': 3.4, 'closing': 18.0}
LOUDEST_DBFS = -27.0       # the loudest 400 ms (RMS): 4 dB under a room score's average, never above it
PEAK_DBFS = -9.0           # sample peak ceiling after normalising
PARTIALS = ((1.0, 1.0, 1.0), (2.0, .55, 1.7), (2.76, .35, 2.4), (5.4, .14, 4.2), (8.93, .05, 6.5))  # ratio, gain, decay rate
EDGE_SECONDS = .006


def known(kind):
    if kind not in KINDS:
        raise ValueError('Unknown chime %r: use arrival or closing' % (kind,))
    return kind


def _strike(hz, seconds, decay, rate):
    """One struck bell of `seconds`: partials that die at their own pace under a soft attack."""
    t = np.arange(int(seconds * rate)) / rate
    out = np.zeros_like(t)
    for ratio, gain, speed in PARTIALS:
        if hz * ratio < rate * .4:
            out += gain * np.sin(2 * np.pi * hz * ratio * t) * np.exp(-t * decay * speed)
    attack = min(len(t), max(1, int(EDGE_SECONDS * rate)))
    out[:attack] *= np.sin(np.linspace(0, np.pi / 2, attack)) ** 2
    return out


def _notes(kind, room_id):
    """[(start s, MIDI note, level, pan)]: three rising notes for the arrival, a low strike and a softer one for the bell."""
    profile = room_score.profile(room_id or 'default')
    steps = room_score.MODES[profile['mode']]
    root = profile['root']
    if kind == 'arrival':
        base = root + 12
        return [(0., room_score._scale_note(base, steps, 0), 1.0, .38), (.32, room_score._scale_note(base, steps, 2), .8, .5),
                (.66, room_score._scale_note(base, steps, 4), .65, .62)]
    low = root - 12
    return [(0., low, 1.0, .45), (5.5, low + 7, .5, .58)]


def render(kind, room_id=None):
    """(samples, rate): float64 stereo shaped (n, 2), peak under -9 dBFS, loudest 400 ms at -27 dBFS."""
    known(kind)
    total = SECONDS[kind]
    n = int(total * RATE)
    left, right = np.zeros(n), np.zeros(n)
    decay = 1.45 if kind == 'arrival' else .32
    for start, note, level, pan in _notes(kind, room_id):
        voice = _strike(room_score._hz(note), min(total - start, total), decay, RATE) * level
        offset = int(start * RATE)
        left[offset:offset + len(voice)] += voice * np.cos(pan * np.pi / 2)
        right[offset:offset + len(voice)] += voice * np.sin(pan * np.pi / 2)
    # The ending: every chime reaches exact silence; the bell's last seconds are one long, smooth fade.
    tail = (4.5 if kind == 'closing' else .6)
    x = np.clip((total - np.arange(n) / RATE) / tail, 0., 1.)
    shape = np.sin(x * np.pi / 2) ** 2
    out = np.stack([(left - left.mean()) * shape, (right - right.mean()) * shape], axis=1)   # no DC offset
    out *= np.minimum(1., np.sin(np.minimum(np.arange(n) / (EDGE_SECONDS * RATE), 1.) * np.pi / 2))[:, None] ** 2
    power = np.mean(out ** 2, axis=1)
    size, hop = int(.4 * RATE), int(.1 * RATE)
    cumulative = np.concatenate([[0.], np.cumsum(power)])
    loudest = max((cumulative[i + size] - cumulative[i]) / size for i in range(0, n - size + 1, hop))
    out *= 10 ** (LOUDEST_DBFS / 20) / np.sqrt(loudest)
    peak = float(np.max(np.abs(out)))
    if peak > 10 ** (PEAK_DBFS / 20):
        out *= 10 ** (PEAK_DBFS / 20) / peak
    return out, RATE


def pcm(samples):
    return np.clip(np.round(samples * 32767.), -32768, 32767).astype('<i2')


def write_wav(path, samples, rate):
    """16-bit stereo PCM, written to a temporary file and moved into place."""
    path = Path(path)
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix='.chime-')
    try:
        with os.fdopen(descriptor, 'wb') as handle, wave.open(handle, 'wb') as output:
            output.setparams((samples.shape[1], 2, rate, len(samples), 'NONE', ''))
            output.writeframes(pcm(samples).tobytes())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def cache_directory():
    return room_score.cache_directory().parent / 'chimes'


def file_for(kind, room_id=None):
    """The chime's WAV in the cache, made on first use (a fraction of a second)."""
    known(kind)
    label = ''.join(c for c in (room_id or 'default') if c.isalnum() or c in '-_')[:60] or 'default'
    path = cache_directory() / ('%s-%s-v%d.wav' % (kind, label, VERSION))
    if not path.is_file():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        samples, rate = render(kind, room_id)
        write_wav(path, samples, rate)
    return path


def duration(kind):
    return SECONDS[known(kind)]


def play(kind, room_id, level):
    """Ring a chime on its own player at `level` (0 to 1 of full). Returns {'unit', 'duration'}."""
    path = file_for(kind, room_id)
    mpv = shutil.which('mpv')
    if not mpv:
        raise ValueError('Chimes unavailable: mpv is not installed')
    identity = uuid.uuid4().hex[:12]
    unit = 'listening-hub-chime-' + identity + '.service'
    import presenter
    socket = presenter.runtime_dir() / ('chime-' + identity + '.sock')
    command = mpv_ipc.audio_player(mpv, socket, 'ListeningRoomChime') + [
        '--idle=no', '--ytdl=no', '--mute=no', '--volume=%.2f' % (max(0., min(1., level)) * 100), str(path)]
    mpv_ipc.spawn(lambda args: subprocess.run(args, check=True), unit, command)
    return {'unit': unit, 'duration': duration(kind)}


def stop(unit):
    """End a ringing chime (a new room was entered); a unit that already finished is not an error."""
    if unit:
        mpv_ipc.stop(lambda args, check=False: subprocess.run(args, check=check, capture_output=True), unit)
