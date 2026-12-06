"""Independent acceptance oracles for O16S (spatial soundscapes), criteria 1-9, 11, 12 and 14.

Owned by the O16S acceptance author, written from docs/plans/listening-room-spatial.md, not from the implementation.
The GUI criteria (the Headphones switch, the played file following it, a toggle while a bed plays) live in
tests/probes/listening-o16s-acceptance.py; the documentation criterion is a source-text check at the bottom.

What is measured: the rendered audio of the six procedural sound beds and of the room scores, in the two profiles
("speakers" = conservative, "headphones" = spatial). Every measure is defined here (FFT band-pass, framewise
level and interchannel level difference, windowed normalised cross-correlation within +-1 ms, a fold-down against
the channels' own power, 1/12-octave comb search, circular ILD series for the orbit, seam click scores). The
oracle-sanity classes feed the same measures deliberately broken signals (a mono copy, a delayed copy that
comb-filters, an anti-phase pair, a hard pan, a step at the seam, +3 dB) and require the measures to see them, so
a pass on the implementation cannot come from a blind measure. They pass on main; the rest fail until the
outcome exists.

INTERFACE SEAM (the only coupling to the implementation; the plan's "Escalate when" says what to do if it is not
how the implementer wants to expose it, and a rebinding is logged under "Acceptance revisions"):
  * render_atmospheres.write_assets(directory, spatial=PROFILE) writes atmospheres/<id>.wav for the six beds
    in that profile (stereo, 16-bit); without `spatial` it works as before.
  * room_score.render(room_id, spatial=PROFILE) returns float (n, 2) samples; room_score.path_for(room_id,
    spatial=PROFILE) and room_score.ensure(room_id, cancel_event=None, spatial=PROFILE) are the cache file and
    its maker, in a cache under $XDG_CACHE_HOME.
  PROFILE is the string 'speakers' or 'headphones'.
Set LISTENING_O16S_BED_IDS=a,b to measure fewer beds (not for acceptance runs).
"""
import importlib.util
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SRC = Path(os.environ.get('LISTENING_HUB_SOURCE', ROOT / 'src/listening_hub.py')).parent
sys.path.insert(0, str(SRC))
import atmosphere_catalogue as catalogue
import render_atmospheres as render_beds
import room_score

PROFILES = ('speakers', 'headphones')
BED_RATE = 24000
BED_SECONDS = 40
SCORE_RATE = 32000
ALL_BEDS = [item['id'] for item in catalogue.SOUNDS]
BEDS = [b for b in os.environ.get('LISTENING_O16S_BED_IDS', '').split(',') if b] or ALL_BEDS
CONTINUOUS = ('rain-glass', 'forest-wind', 'train-carriage', 'cafe-murmur')   # a wash with events on it, no silences
ROOMS = ('midnight-library', 'night-drive', 'velvet-circuit', 'long-chant')
BASELINE_COMMIT = 'af185b9'      # 2.9.2, the last release before the outcome: what "unchanged" means

# --- limits: author-set (plan: "How the open measurements are read") ------------------------------------------------
LOUDNESS_DB = 1.0                # criterion 8, against the baseline's measured A-weighted level
HP_ILD_SPREAD_DB = 4.0           # criterion 2: 5th-95th percentile of framewise ILD at least this wide
HP_ILD_MAX_DB = 15.0             #   and the 99th percentile of |ILD| at most this (placed, never hard-panned)
SP_ILD_SPREAD_DB = 3.0           # criterion 3: speakers: 5th-95th percentile within +-3 dB
SP_ILD_MAX_DB = 4.5
HP_IACC_MEDIAN = (0.25, 0.85)    # criterion 4: headphones: median 1 s IACC (+-1 ms) in this range
SP_IACC_MEDIAN_MIN = 0.92        #   speakers: median at least this
SP_IACC_P5_MIN = 0.80            #   and the 5th percentile at least this
ITD_HP_MAX_MS, ITD_SP_MAX_MS = 1.0, 0.35
ITD_COHERENT = 0.6               # a 50 ms frame is "one placed source" when its peak correlation (+-3 ms) is this
MIN_COHERENT_FRAMES = 5
HP_ITD_USED_SHARE = 0.15         # headphones: at least this share of coherent frames carries 0.15-1.0 ms of time cue
FOLD_LOSS_DB = {'headphones': 1.0, 'speakers': 0.5}       # criterion 5, broadband (A-weighted) fold-down loss
FOLD_BAND_DB = {'headphones': 3.0, 'speakers': 1.0}       #   worst 1/3-octave band 100 Hz-8 kHz
COMB_DIP_DB = {'headphones': 6.0, 'speakers': 3.0}        #   deepest 1/12-octave dip of the fold-down spectrum
EVENT_FOLD_DB = 6.0              #   an event's fold-down level at most this far under its louder channel
ORBIT_MIN_DB = 1.0               # criterion 6: orbit amplitude of the loud-frame ILD in 2 s windows (headphones)
ORBIT_BINS = range(1, 6)         #   dominant period 40/k s, k in 1..5 (8 s to the whole 40 s loop)
ORBIT_SHARE = 0.40               #   those bins carry this share of the 1-20 s slow modulation
ORBIT_RATE_DB_S = 6.0            #   and the 4 s smoothed ILD never moves faster than this
SP_ORBIT_MAX_DB = 1.5
SEAM_EXCESS = 1.2                # criterion 7 (the same bound and click score as O7's beds)
SEAM_RATIO = 2.5                 #   room scores (the same predictor and bound as the Million suite)
PEAK_BED, PEAK_SCORE = 0.70, 10 ** (-3.2 / 20) + 0.02

# What 2.9.2 measured with this file's own level definition (mean over channels of the A-weighted power, dB),
# written down so the baseline is a fact and not a moving target; test_baseline_constants_match checks them
# against a render of the commit when git has it.
BASELINE_BED_A = {'rain-glass': -31.479, 'fireplace': -31.074, 'distant-thunder': -31.057,
                  'forest-wind': -31.395, 'train-carriage': -31.100, 'cafe-murmur': -31.164}
BASELINE_SCORE_A = {'midnight-library': -26.326, 'night-drive': -24.810, 'velvet-circuit': -24.580, 'long-chant': -23.746}
# median 1 s IACC of the 2.9 scores (they are already stereo: voices panned by a constant-power law)
BASELINE_SCORE_IACC = {'midnight-library': 0.723, 'night-drive': 0.700, 'velvet-circuit': 0.668, 'long-chant': 0.672}


# --- analysis primitives -------------------------------------------------------------------------------------------

def bandpass(x, lo, hi, rate):
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / rate)
    X[(f < lo) | (f >= hi)] = 0
    return np.fft.irfft(X, len(x))


def a_weight_db(f):
    f2 = np.asarray(f, float) ** 2
    ra = (12194 ** 2 * f2 ** 2) / ((f2 + 20.6 ** 2) * np.sqrt((f2 + 107.7 ** 2) * (f2 + 737.9 ** 2)) * (f2 + 12194 ** 2))
    return 20 * np.log10(np.maximum(ra, 1e-12)) + 2.0


def a_power(x, rate):
    """A-weighted mean power of one channel (linear)."""
    X = np.abs(np.fft.rfft(x)) ** 2 / len(x) ** 2
    f = np.fft.rfftfreq(len(x), 1 / rate)
    w = 10 ** (a_weight_db(np.maximum(f, 1)) / 10)
    return float((2 * X * w)[f >= 20].sum())


def a_level(stereo, rate):
    """A-weighted level in dB: the mean over the channels of each channel's A-weighted power. A mono bed
    played on both channels, and the same bed placed without losing or adding energy, read the same."""
    return 10 * np.log10(np.mean([a_power(stereo[:, c], rate) for c in range(stereo.shape[1])]) + 1e-20)


def frame_energy(x, size, hop):
    c = np.concatenate([[0], np.cumsum(x * x)])
    starts = np.arange(0, len(x) - size + 1, hop)
    return (c[starts + size] - c[starts]) / size


def split_band(stereo, rate, lo=150, hi=6000):
    return bandpass(stereo[:, 0], lo, hi, rate), bandpass(stereo[:, 1], lo, hi, rate)


def loud_mask(l, r, size, hop, floor_db=30):
    e = frame_energy(l, size, hop) + frame_energy(r, size, hop)
    return e >= e.max() * 10 ** (-floor_db / 10)


def ild_frames(stereo, rate):
    """Framewise (50 ms, hop 25 ms) level difference L - R in dB over 150 Hz-6 kHz, loud frames only."""
    l, r = split_band(stereo, rate)
    size, hop = int(.05 * rate), int(.025 * rate)
    el, er = frame_energy(l, size, hop), frame_energy(r, size, hop)
    keep = loud_mask(l, r, size, hop)
    return (10 * np.log10((el + 1e-14) / (er + 1e-14)))[keep]


def xcorr_peak(a, b, max_lag, prefer=0):
    """Normalised cross-correlation of a and b for lags -max_lag..max_lag samples: (peak value, lag of the peak)."""
    n = len(a)
    size = 1 << int(np.ceil(np.log2(2 * n)))
    cc = np.fft.irfft(np.fft.rfft(a, size) * np.conj(np.fft.rfft(b, size)), size)
    lags = np.arange(-max_lag, max_lag + 1)
    values = cc[lags % size] / (np.sqrt(np.sum(a * a) * np.sum(b * b)) + 1e-20)
    best = int(np.argmax(values))
    if prefer:
        # a periodic signal correlates with itself at other lags: a lag outside +-prefer samples counts only when it
        # is clearly better (0.1 higher) than the best one inside
        inside = np.abs(lags) <= prefer
        best_in = int(np.argmax(np.where(inside, values, -2)))
        if values[best] < values[best_in] + 0.1:
            best = best_in
    return float(values[best]), int(lags[best])


def iacc_windows(stereo, rate):
    """Maximum normalised cross-correlation within +-1 ms, per 1 s window (hop 0.5 s), loud windows only."""
    l, r = split_band(stereo, rate)
    size, hop, lag = rate, rate // 2, int(round(.001 * rate))
    e = frame_energy(l, size, hop) + frame_energy(r, size, hop)
    keep = e >= e.max() * 1e-4
    out = []
    for index, start in enumerate(range(0, len(l) - size + 1, hop)):
        if keep[index]:
            out.append(xcorr_peak(l[start:start + size], r[start:start + size], lag)[0])
    return np.array(out)


def coherent_lags(stereo, rate):
    """Lags (ms) of the 50 ms frames that are one placed source: loud frames whose cross-correlation peak
    within +-3 ms is at least ITD_COHERENT. Also returns the number of loud frames."""
    l, r = split_band(stereo, rate)
    size = int(.05 * rate)
    lag = int(round(.003 * rate))
    e = frame_energy(l, size, size) + frame_energy(r, size, size)
    loud = e >= e.max() * 10 ** (-2.0)       # within 20 dB of the loudest frame
    lags = []
    for index, start in enumerate(range(0, len(l) - size + 1, size)):
        if loud[index]:
            value, at = xcorr_peak(l[start:start + size], r[start:start + size], lag, int(round(.001 * rate)))
            if value >= ITD_COHERENT:
                lags.append(at / rate * 1000)
    return np.array(lags), int(loud.sum())


def fold(stereo):
    return (stereo[:, 0] + stereo[:, 1]) / np.sqrt(2)


def fold_loss_db(stereo, rate):
    """A-weighted level of the (L+R)/sqrt2 fold-down minus the channels' mean A-weighted level (0 for
    uncorrelated channels, +3 for identical ones, -inf for anti-phase ones). A loss is a negative number."""
    return 10 * np.log10(a_power(fold(stereo), rate) + 1e-20) - a_level(stereo, rate)


def welch(x, rate, seg=8192):
    window = np.hanning(seg)
    total, count = 0, 0
    for s in range(0, len(x) - seg, seg // 2):
        total = total + np.abs(np.fft.rfft(x[s:s + seg] * window)) ** 2
        count += 1
    return np.fft.rfftfreq(seg, 1 / rate), total / count


def fold_band_dips(stereo, rate):
    """(worst 1/3-octave band dB, deepest 1/12-octave dip dB), each of the fold-down against the channels' mean
    power (negative numbers are losses), over 100 Hz-8 kHz."""
    f, pl = welch(stereo[:, 0], rate)
    _, pr = welch(stereo[:, 1], rate)
    _, pf = welch(fold(stereo), rate)
    mean = (pl + pr) / 2

    def octave_fraction(fraction):
        out, centre = [], 100.0
        while centre * 2 ** (fraction / 2) < min(8000, rate / 2 * .95):
            lo, hi = centre / 2 ** (fraction / 2), centre * 2 ** (fraction / 2)
            sel = (f >= lo) & (f < hi)
            if sel.sum() >= 2:
                out.append(10 * np.log10(pf[sel].sum() / (mean[sel].sum() + 1e-30) + 1e-20))
            centre *= 2 ** fraction
        return min(out)
    return octave_fraction(1 / 3), octave_fraction(1 / 12 * 1.0)


def fold_event_check(stereo, rate):
    """Events are peaks of max(envL, envR) (20 ms) that stand 9 dB over their 1 s median and are the largest
    within +-250 ms. Returns (worst dB the fold-down sits under the louder channel at an event, event count,
    event count found in the fold-down by the same detector)."""
    size = int(.02 * rate)

    def env(x):
        e = np.sqrt(frame_energy(np.pad(x, (size // 2, size // 2)), size, 1))[:len(x)]
        return e

    el, er, ef = env(stereo[:, 0]), env(stereo[:, 1]), env(fold(stereo))
    union = np.maximum(el, er)

    def peaks(e):
        step = int(.01 * rate)
        coarse = e[::step]
        half, wide = int(.25 / .01), int(1 / .01)
        found = []
        for i in range(len(coarse)):
            lo, hi = max(0, i - half), min(len(coarse), i + half + 1)
            window = coarse[max(0, i - wide):i + wide + 1]
            if coarse[i] >= coarse[lo:hi].max() and coarse[i] > 2.8 * np.median(window) and coarse[i] > e.max() * 10 ** (-40 / 20):
                found.append(i * step)
        return found

    ev_union, ev_fold = peaks(union), peaks(ef)
    worst = 0.0
    for at in ev_union:
        lo, hi = max(0, at - size), min(len(union), at + size)
        worst = min(worst, 20 * np.log10(ef[lo:hi].max() / (union[lo:hi].max() + 1e-20) + 1e-20))
    return worst, len(ev_union), len(ev_fold)


def orbit_series(stereo, rate, window=2.0):
    """ILD (dB) of the loud frames of each 2 s window (circular, one value per window)."""
    l, r = split_band(stereo, rate)
    size, hop = int(.1 * rate), int(.05 * rate)
    el, er = frame_energy(l, size, hop), frame_energy(r, size, hop)
    per = int(window / .05)
    out = []
    for w in range(len(el) // per):
        a, b = el[w * per:(w + 1) * per], er[w * per:(w + 1) * per]
        top = (a + b) >= np.percentile(a + b, 70)
        out.append(10 * np.log10((a[top].sum() + 1e-14) / (b[top].sum() + 1e-14)))
    return np.array(out)


def orbit_report(series):
    """(dominant bin k, its amplitude dB, share of the slow modulation held by k = 1..5, max slew dB/s of the
    4 s smoothed series)."""
    a = series - series.mean()
    amp = 2 * np.abs(np.fft.rfft(a)) / len(a)
    bins = amp[1:len(a) // 2 + 1]
    k = int(np.argmax(bins)) + 1
    share = float((bins[:5] ** 2).sum() / ((bins ** 2).sum() + 1e-20))
    kernel = np.ones(2) / 2
    smooth = np.fft.irfft(np.fft.rfft(a) * np.fft.rfft(np.pad(kernel, (0, len(a) - 2))), len(a))
    slew = float(np.abs(np.diff(np.concatenate([smooth, smooth[:1]])).max() / 2.0))
    return k, float(bins[k - 1]), share, slew


def seam_excess(x, rate):
    """O7's click score at the loop join: the biggest difference within +-2 ms of the seam over the 99.99th
    percentile of the rest of the tiled signal, on the signal (2nd difference) and its sub-300 Hz part (1st), and
    the local-mean step over 1 ms either side."""
    n = len(x)
    w = int(.002 * rate)
    tiled = np.concatenate([x, x])
    score = 0.0
    for order, signal in ((2, tiled), (1, bandpass(tiled, 0, 300, rate))):
        d = np.abs(np.diff(signal, order))
        edge = int(.1 * rate)
        rest = np.concatenate([d[edge:n - w], d[n + w:-edge]])
        score = max(score, float(d[n - w:n + w].max() / np.percentile(rest, 99.99)))
    m = int(.001 * rate)
    c = np.concatenate([[0], np.cumsum(tiled)])
    idx = np.arange(m, 2 * n - m)
    step = np.abs((c[idx + m] - c[idx]) - (c[idx] - c[idx - m])) / m
    at = n - m
    others = np.concatenate([step[:at - m], step[at + m:]])
    return max(score, float(step[at - 2:at + 3].max() / np.percentile(others, 99.9)))


def seam_ratio(x, order=32, span=4000, probe=32):
    """The Million suite's predictor: how unexpected the wrap is, worst over channels (a seamless loop stays near 1)."""
    worst = 0.0
    for channel in range(x.shape[1]):
        y = np.concatenate([x[-span - order:, channel], x[:probe, channel]]).astype(float)
        rows = np.lib.stride_tricks.sliding_window_view(y[:-1], order)
        target = y[order:]
        coef, *_ = np.linalg.lstsq(rows[:span], target[:span], rcond=None)
        residual = np.abs(rows @ coef - target)
        worst = max(worst, residual[span:].max() / np.percentile(residual[:span], 99))
    return worst


def seam_level_and_ild_jump(stereo, rate):
    """(level jump dB, ILD jump dB) across the seam over the biggest such jump anywhere else (<= 0 is fine):
    100 ms RMS per channel, and 200 ms ILD."""
    n = len(stereo)
    tiled = np.concatenate([stereo, stereo])
    out = []
    for w, kind in ((int(.1 * rate), 'level'), (int(.2 * rate), 'ild')):
        c = np.concatenate([np.zeros((1, 2)), np.cumsum(tiled ** 2, axis=0)])
        rms = lambda a, b: np.sqrt((c[b] - c[a]) / (b - a)) + 1e-9
        if kind == 'level':
            jump = lambda at: float(np.abs(20 * np.log10(rms(at, at + w) / rms(at - w, at))).max())
        else:
            ild = lambda a, b: 20 * np.log10(rms(a, b)[0] / rms(a, b)[1])
            jump = lambda at: abs(float(ild(at, at + w) - ild(at - w, at)))
        seam = jump(n)
        others = max(jump(at) for at in range(w, n - w, w // 2))
        out.append(seam - others)
    return tuple(out)


# --- rendered material (each rendered once per run) ----------------------------------------------------------------

_cache = {}


class InterfaceMissing(AssertionError):
    pass


def read_wav(path):
    with wave.open(str(path)) as w:
        channels, width, rate, frames = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        data = np.frombuffer(w.readframes(frames), '<i2').astype(float) / 32768
    return data.reshape(-1, channels), rate, width


def bed_set(profile, tag=''):
    """{bed id: (n, channels) float}, rate, directory for one profile, through the asset build's entry point."""
    key = ('beds', profile, tag)
    if key not in _cache:
        tmp = tempfile.TemporaryDirectory()
        try:
            render_beds.write_assets(tmp.name, spatial=profile)
        except TypeError as error:
            raise InterfaceMissing('render_atmospheres.write_assets(directory, spatial=%r) is not accepted: %s' % (profile, error))
        out = {}
        for identity in ALL_BEDS:
            data, rate, width = read_wav(Path(tmp.name) / 'atmospheres' / (identity + '.wav'))
            out[identity] = (data, rate, width)
        _cache[key] = (out, tmp)
    return _cache[key][0]


def bed(profile, identity):
    data, rate, _ = bed_set(profile)[identity]
    assert data.shape[1] == 2, '%s %s is not stereo (%d channel(s))' % (profile, identity, data.shape[1])
    return data, rate


def render_score(profile, room):
    try:
        return np.asarray(room_score.render(room, spatial=profile), float)
    except TypeError as error:
        raise InterfaceMissing('room_score.render(room, spatial=%r) is not accepted: %s' % (profile, error))


def score(profile, room):
    key = ('score', profile, room)
    if key not in _cache:
        _cache[key] = render_score(profile, room)
    return _cache[key]


def baseline_module(name):
    """The module as of BASELINE_COMMIT, or None when git cannot supply it."""
    key = ('baseline', name)
    if key not in _cache:
        module = None
        try:
            text = subprocess.run(['git', '-C', str(ROOT), 'show', '%s:src/%s.py' % (BASELINE_COMMIT, name)],
                                  capture_output=True, check=True, timeout=30).stdout
            folder = tempfile.mkdtemp(prefix='o16s-baseline-')
            _cache[('baseline-dir', name)] = folder
            path = Path(folder) / ('baseline_%s.py' % name)
            path.write_bytes(text)
            spec = importlib.util.spec_from_file_location('baseline_' + name, str(path))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        except (subprocess.SubprocessError, OSError, FileNotFoundError):
            module = None
        _cache[key] = module
    return _cache[key]


def decode(path):
    import soundfile
    data, rate = soundfile.read(str(path), dtype='float64', always_2d=True)
    return data, rate


# --- helpers shared by the checks ----------------------------------------------------------------------------------

def headphone_width_problems(stereo, rate):
    """Why this stereo signal is not a spatial (headphone) presentation: a list of strings, empty when it is."""
    out = []
    ild = ild_frames(stereo, rate)
    lo, hi = np.percentile(ild, [5, 95])
    if hi - lo < HP_ILD_SPREAD_DB:
        out.append('ILD 5-95 percentile spread %.2f dB < %.1f' % (hi - lo, HP_ILD_SPREAD_DB))
    if np.percentile(np.abs(ild), 99) > HP_ILD_MAX_DB:
        out.append('ILD p99 %.1f dB > %.1f (hard-panned)' % (np.percentile(np.abs(ild), 99), HP_ILD_MAX_DB))
    median = float(np.median(iacc_windows(stereo, rate)))
    if not HP_IACC_MEDIAN[0] <= median <= HP_IACC_MEDIAN[1]:
        out.append('median IACC %.2f outside %s' % (median, HP_IACC_MEDIAN))
    return out


def speaker_problems(stereo, rate):
    out = []
    ild = ild_frames(stereo, rate)
    lo, hi = np.percentile(ild, [5, 95])
    if lo < -SP_ILD_SPREAD_DB or hi > SP_ILD_SPREAD_DB:
        out.append('ILD 5-95 percentile %.2f..%.2f dB outside +-%.1f' % (lo, hi, SP_ILD_SPREAD_DB))
    if np.percentile(np.abs(ild), 99) > SP_ILD_MAX_DB:
        out.append('ILD p99 %.1f dB > %.1f' % (np.percentile(np.abs(ild), 99), SP_ILD_MAX_DB))
    iacc = iacc_windows(stereo, rate)
    if np.median(iacc) < SP_IACC_MEDIAN_MIN or np.percentile(iacc, 5) < SP_IACC_P5_MIN:
        out.append('IACC median %.2f (min %.2f), p5 %.2f (min %.2f)' % (
            np.median(iacc), SP_IACC_MEDIAN_MIN, np.percentile(iacc, 5), SP_IACC_P5_MIN))
    return out


def fold_problems(stereo, rate, profile):
    out = []
    loss = fold_loss_db(stereo, rate)
    if loss < -FOLD_LOSS_DB[profile]:
        out.append('fold-down loses %.2f dB (limit %.1f)' % (-loss, FOLD_LOSS_DB[profile]))
    band, dip = fold_band_dips(stereo, rate)
    if band < -FOLD_BAND_DB[profile]:
        out.append('1/3-octave band loses %.2f dB (limit %.1f)' % (-band, FOLD_BAND_DB[profile]))
    if dip < -COMB_DIP_DB[profile]:
        out.append('1/12-octave dip %.2f dB (limit %.1f): comb filtering' % (-dip, COMB_DIP_DB[profile]))
    worst, found, kept = fold_event_check(stereo, rate)
    if worst < -EVENT_FOLD_DB:
        out.append('an event sits %.1f dB under its louder channel in the fold-down (limit %.1f)' % (-worst, EVENT_FOLD_DB))
    if found and kept < .9 * found:
        out.append('fold-down keeps %d of %d events' % (kept, found))
    return out


def seam_problems(stereo, rate):
    out = []
    for name, x in (('left', stereo[:, 0]), ('right', stereo[:, 1]), ('fold-down', fold(stereo)),
                    ('side (L-R)', (stereo[:, 0] - stereo[:, 1]) / np.sqrt(2))):
        value = seam_excess(x, rate)
        if value >= SEAM_EXCESS:
            out.append('%s seam click score %.2f >= %.1f' % (name, value, SEAM_EXCESS))
    level, ild = seam_level_and_ild_jump(stereo, rate)
    if level > 1.0:
        out.append('level jump at the seam is %.1f dB over the largest elsewhere (limit 1.0)' % level)
    if ild > 1.5:
        out.append('ILD jump at the seam is %.1f dB over the largest elsewhere (limit 1.5)' % ild)
    return out


def itd_problems(stereo, rate, profile):
    lags, loud = coherent_lags(stereo, rate)
    out = []
    if len(lags) < MIN_COHERENT_FRAMES:
        return ['only %d placed (coherent) frames among %d loud ones: no events are placed in space' % (len(lags), loud)]
    limit = ITD_HP_MAX_MS if profile == 'headphones' else ITD_SP_MAX_MS
    over = np.abs(lags) > limit
    if over.mean() > .05:
        out.append('%.0f%% of placed frames carry more than %.2f ms of interchannel delay (max %.2f)' % (
            100 * over.mean(), limit, np.abs(lags).max()))
    if profile == 'headphones':
        used = ((np.abs(lags) >= .15) & (np.abs(lags) <= ITD_HP_MAX_MS)).mean()
        if used < HP_ITD_USED_SHARE:
            out.append('only %.0f%% of placed frames use a 0.15-1.0 ms time cue (need %.0f%%)' % (100 * used, 100 * HP_ITD_USED_SHARE))
    return out


# --- oracle sanity: the measures see what they are meant to see (these pass on main) -------------------------------

def noise_pair(rate=24000, seconds=20, seed=3):
    rng = np.random.default_rng(seed)
    x = rng.standard_normal(rate * seconds)
    x = bandpass(x, 100, 9000, rate) * (1 + .8 * np.sin(2 * np.pi * np.arange(len(x)) / rate * 1.7))
    clicks = np.zeros(len(x))
    for at in rng.integers(0, len(x) - 2000, 40):
        clicks[at:at + 400] += rng.standard_normal(400) * 6 * np.exp(-np.arange(400) / 80)
    return (x + clicks) * .03


def delayed(x, samples):
    return np.roll(x, samples)


class OracleSanity(unittest.TestCase):
    def test_a_mono_copy_is_not_spatial_and_is_a_good_speaker_signal(self):
        x = noise_pair()
        both = np.stack([x, x], axis=1)
        self.assertTrue(headphone_width_problems(both, 24000))
        self.assertEqual(speaker_problems(both, 24000), [])

    def test_a_hard_pan_is_seen(self):
        x = noise_pair()
        hard = np.stack([x, x * .01], axis=1)
        self.assertTrue(any('hard-panned' in p or 'spread' in p for p in headphone_width_problems(hard, 24000)))
        self.assertTrue(speaker_problems(hard, 24000))

    def test_independent_noise_is_wide_and_a_fair_fold_down(self):
        a, b = noise_pair(seed=3), noise_pair(seed=9)
        pair = np.stack([a, b], axis=1)
        self.assertGreater(fold_loss_db(pair, 24000), -.6)
        self.assertTrue(speaker_problems(pair, 24000))

    def test_an_antiphase_pair_loses_the_fold_down(self):
        x = noise_pair()
        pair = np.stack([x, -x], axis=1)
        self.assertTrue(fold_problems(pair, 24000, 'headphones'))

    def test_a_delayed_copy_comb_filters_the_fold_down_and_is_seen(self):
        x = noise_pair()
        for samples in (17, 24, 48):                                 # 0.7, 1.0 and 2.0 ms
            pair = np.stack([x, delayed(x, samples) * .9], axis=1)
            problems = fold_problems(pair, 24000, 'headphones')
            self.assertTrue(any('comb' in p or 'band' in p or 'fold-down loses' in p for p in problems), (samples, problems))

    def test_a_clean_decorrelated_placement_passes_the_fold_down(self):
        a = noise_pair()
        rng = np.random.default_rng(5)
        phase = np.exp(1j * rng.uniform(-np.pi, np.pi, len(a) // 2 + 1))
        side = np.fft.irfft(np.fft.rfft(a) * phase, len(a))          # same spectrum, scrambled phase
        pair = np.stack([a * .8 + side * .5, a * .8 - side * .5], axis=1) * .8
        problems = fold_problems(pair, 24000, 'headphones')
        self.assertEqual([p for p in problems if 'comb' in p or 'band' in p or 'loses' in p and 'events' not in p], [], problems)

    def test_a_step_at_the_seam_is_seen_and_a_clean_loop_is_not(self):
        x = noise_pair()
        n = len(x)
        t = np.arange(n)
        # a loop built from whole cycles has no seam: periodic noise (circularly filtered) plus a whole-cycle tone
        tone = np.sin(2 * np.pi * round(440 * n / 24000) * t / n)
        seamless = np.stack([x + tone * .1, x * .9 + tone * .1], axis=1)
        self.assertEqual(seam_problems(seamless, 24000), [])
        broken = seamless.copy()
        broken[:, 0] += np.linspace(0, .25 * np.abs(broken).max(), n)
        self.assertTrue(any('left' in p for p in seam_problems(broken, 24000)))

    def test_three_db_is_a_loudness_change(self):
        x = noise_pair()
        pair = np.stack([x, x], axis=1)
        self.assertAlmostEqual(a_level(pair * 10 ** (3 / 20), 24000) - a_level(pair, 24000), 3.0, delta=.01)

    def test_a_slow_pan_is_an_orbit_and_a_random_one_is_not(self):
        rate, n = 24000, 24000 * 40
        x = noise_pair(rate, 40)
        t = np.arange(n) / rate
        pan = 5 * np.sin(2 * np.pi * t / 20)                            # +-5 dB, a 20 s orbit
        gains = 10 ** (np.stack([pan / 2, -pan / 2], axis=1) / 20)
        slow = x[:, None] * gains
        k, amp, share, slew = orbit_report(orbit_series(slow, rate))
        self.assertEqual(k, 2)
        self.assertGreater(amp, 3)
        self.assertGreater(share, .8)
        rng = np.random.default_rng(1)
        jitter = np.repeat(rng.uniform(-5, 5, 400), n // 400)
        fast = x[:, None] * 10 ** (np.stack([jitter / 2, -jitter / 2], axis=1) / 20)
        k2, amp2, share2, _ = orbit_report(orbit_series(fast, rate))
        self.assertLess(share2, ORBIT_SHARE + .3)


# --- the beds ------------------------------------------------------------------------------------------------------

class Contract(unittest.TestCase):
    """1. Stereo beds in both profiles; the asset build still works as before."""

    def test_both_profiles_are_stereo_16_bit_with_the_same_length_and_rate(self):
        for profile in PROFILES:
            for identity in BEDS:
                with self.subTest(profile=profile, bed=identity):
                    data, rate = bed(profile, identity)
                    self.assertEqual(bed_set(profile)[identity][2], 2)
                    self.assertEqual(rate, BED_RATE)
                    self.assertEqual(len(data), BED_RATE * BED_SECONDS)

    def test_the_asset_build_without_a_profile_still_works(self):
        with tempfile.TemporaryDirectory() as folder:
            manifest = render_beds.write_assets(folder)
            self.assertEqual({s['id'] for s in manifest['sounds']}, set(ALL_BEDS))
            for item in manifest['sounds']:
                self.assertTrue((Path(folder) / 'atmospheres' / item['file']).stat().st_size > 1000)


class HeadphonesAreSpatial(unittest.TestCase):
    """2 and 4. On headphones a bed has width: events sit at different places, with level and time cues."""

    def test_width_and_correlation(self):
        for identity in BEDS:
            with self.subTest(bed=identity):
                data, rate = bed('headphones', identity)
                self.assertEqual(headphone_width_problems(data, rate), [])

    def test_time_cues_stay_inside_an_interaural_delay(self):
        for identity in BEDS:
            with self.subTest(bed=identity):
                data, rate = bed('headphones', identity)
                self.assertEqual(itd_problems(data, rate, 'headphones'), [])

    def test_the_headphone_bed_is_measurably_wider_than_the_speaker_bed(self):
        for identity in BEDS:
            with self.subTest(bed=identity):
                hp, rate = bed('headphones', identity)
                sp, _ = bed('speakers', identity)
                self.assertLess(np.median(iacc_windows(hp, rate)), np.median(iacc_windows(sp, rate)) - .05)


class SpeakersAreConservative(unittest.TestCase):
    """3. On speakers the bed stays near-mono: small level placement, hardly any time cue."""

    def test_correlation_and_level_difference(self):
        for identity in BEDS:
            with self.subTest(bed=identity):
                data, rate = bed('speakers', identity)
                self.assertEqual(speaker_problems(data, rate), [])

    def test_no_time_cue_beyond_a_fraction_of_a_millisecond(self):
        for identity in BEDS:
            with self.subTest(bed=identity):
                data, rate = bed('speakers', identity)
                lags, _ = coherent_lags(data, rate)
                if len(lags):
                    self.assertLessEqual(float(np.percentile(np.abs(lags), 95)), ITD_SP_MAX_MS, identity)


class MonoCompatibility(unittest.TestCase):
    """5. The mono fold-down neither comb-filters nor loses events, in both profiles."""

    def test_fold_down_of_every_bed(self):
        for profile in PROFILES:
            for identity in BEDS:
                with self.subTest(profile=profile, bed=identity):
                    data, rate = bed(profile, identity)
                    self.assertEqual(fold_problems(data, rate, profile), [])

    def test_fold_down_keeps_the_bed_audible_at_its_loudest(self):
        # adversarial: the loudest second of the fold-down is not quieter than 1.5 dB under the channels' own
        for profile in PROFILES:
            for identity in BEDS:
                with self.subTest(profile=profile, bed=identity):
                    data, rate = bed(profile, identity)
                    size = rate
                    f = fold(data)
                    peak = max(float(np.sqrt(np.mean(f[s:s + size] ** 2))) for s in range(0, len(f) - size, size // 2))
                    channels = max(float(np.sqrt(np.mean(data[s:s + size] ** 2))) for s in range(0, len(f) - size, size // 2))
                    self.assertGreater(20 * np.log10(peak / channels), -1.5)


class Orbit(unittest.TestCase):
    """6. Placement moves slowly and loops: whole orbits per loop, 8-40 s periods, no whirling."""

    def test_headphone_beds_orbit_slowly(self):
        for identity in [b for b in CONTINUOUS if b in BEDS]:
            with self.subTest(bed=identity):
                data, rate = bed('headphones', identity)
                k, amp, share, slew = orbit_report(orbit_series(data, rate))
                self.assertIn(k, ORBIT_BINS, 'dominant ILD modulation has period 40/%d s' % k)
                self.assertGreaterEqual(amp, ORBIT_MIN_DB)
                self.assertGreaterEqual(share, ORBIT_SHARE, 'the slow orbit is not what moves the image')
                self.assertLessEqual(slew, ORBIT_RATE_DB_S)

    def test_speaker_beds_hardly_move(self):
        for identity in [b for b in CONTINUOUS if b in BEDS]:
            with self.subTest(bed=identity):
                data, rate = bed('speakers', identity)
                _, amp, _, _ = orbit_report(orbit_series(data, rate))
                self.assertLessEqual(amp, SP_ORBIT_MAX_DB)


class LoopSeams(unittest.TestCase):
    """7. No clicks, level steps or image jumps where the loop wraps, in either profile."""

    def test_every_bed_wraps_cleanly(self):
        for profile in PROFILES:
            for identity in BEDS:
                with self.subTest(profile=profile, bed=identity):
                    data, rate = bed(profile, identity)
                    self.assertEqual(seam_problems(data, rate), [])

    def test_no_clipping_headroom_and_no_dc(self):
        for profile in PROFILES:
            for identity in BEDS:
                with self.subTest(profile=profile, bed=identity):
                    data, _ = bed(profile, identity)
                    self.assertEqual(int((np.abs(data) >= 32767 / 32768).sum()), 0)
                    self.assertLess(np.abs(data).max(), PEAK_BED)
                    self.assertLess(np.abs(data.mean(axis=0)).max(), 1e-2)


class Loudness(unittest.TestCase):
    """8. A spatial bed is as loud as the 2.9 bed, within 1 dB (A-weighted), and the two profiles match."""

    def test_against_the_baseline(self):
        for profile in PROFILES:
            for identity in BEDS:
                with self.subTest(profile=profile, bed=identity):
                    data, rate = bed(profile, identity)
                    self.assertIsNotNone(BASELINE_BED_A[identity], 'baseline constant not set')
                    self.assertAlmostEqual(a_level(data, rate), BASELINE_BED_A[identity], delta=LOUDNESS_DB)

    def test_the_two_profiles_are_equally_loud(self):
        for identity in BEDS:
            with self.subTest(bed=identity):
                hp, rate = bed('headphones', identity)
                sp, _ = bed('speakers', identity)
                self.assertAlmostEqual(a_level(hp, rate), a_level(sp, rate), delta=LOUDNESS_DB)

    def test_baseline_constants_match_the_commit_when_git_has_it(self):
        base = baseline_module('render_atmospheres')
        if base is None:
            self.skipTest('git cannot supply %s' % BASELINE_COMMIT)
        for identity in ('rain-glass', 'distant-thunder'):
            mono = np.asarray(base.render(identity), float) / 32768
            self.assertAlmostEqual(a_level(np.stack([mono, mono], axis=1), BED_RATE), BASELINE_BED_A[identity], delta=.05)


class DeterminismAndProfiles(unittest.TestCase):
    """1 (determinism). The same profile renders the same bytes, and the two profiles are different sounds."""

    def test_same_profile_same_bytes(self):
        import hashlib
        for profile in PROFILES:
            with self.subTest(profile=profile):
                first = bed_set(profile)
                with tempfile.TemporaryDirectory() as folder:
                    render_beds.write_assets(folder, spatial=profile)
                    for identity in BEDS:
                        again, _, _ = read_wav(Path(folder) / 'atmospheres' / (identity + '.wav'))
                        self.assertTrue(np.array_equal(first[identity][0], again), identity)

    def test_the_profiles_differ(self):
        for identity in BEDS:
            with self.subTest(bed=identity):
                hp, _ = bed('headphones', identity)
                sp, _ = bed('speakers', identity)
                self.assertFalse(np.array_equal(hp, sp))


# --- the room scores -----------------------------------------------------------------------------------------------

class ScoresStayAScore(unittest.TestCase):
    """9. Scores (voices placed in space, optional for width) keep every guarantee in both profiles."""

    def test_shape_loudness_peak_and_seam(self):
        for profile in PROFILES:
            for room in ROOMS:
                with self.subTest(profile=profile, room=room):
                    x = score(profile, room)
                    self.assertEqual(x.shape, (int(room_score.SECONDS * SCORE_RATE), 2))
                    self.assertIsNotNone(BASELINE_SCORE_A[room], 'baseline constant not set')
                    self.assertAlmostEqual(a_level(x, SCORE_RATE), BASELINE_SCORE_A[room], delta=LOUDNESS_DB)
                    self.assertLessEqual(np.abs(x).max(), PEAK_SCORE)
                    self.assertLess(seam_ratio(x), SEAM_RATIO)

    def test_fold_down(self):
        for profile in PROFILES:
            for room in ROOMS:
                with self.subTest(profile=profile, room=room):
                    x = score(profile, room)
                    loss = fold_loss_db(x, SCORE_RATE)
                    self.assertGreaterEqual(loss, -FOLD_LOSS_DB[profile])
                    band, dip = fold_band_dips(x, SCORE_RATE)
                    self.assertGreaterEqual(band, -FOLD_BAND_DB[profile])
                    self.assertGreaterEqual(dip, -COMB_DIP_DB[profile])

    def test_never_wider_on_speakers_than_2_9_and_never_narrower_on_headphones_than_speakers(self):
        for room in ROOMS:
            with self.subTest(room=room):
                sp = np.median(iacc_windows(score('speakers', room), SCORE_RATE))
                hp = np.median(iacc_windows(score('headphones', room), SCORE_RATE))
                self.assertIsNotNone(BASELINE_SCORE_IACC[room], 'baseline constant not set')
                self.assertGreaterEqual(sp, BASELINE_SCORE_IACC[room] - .02, 'speakers are wider than 2.9')
                self.assertLessEqual(hp, sp + .001)

    def test_same_profile_same_samples_and_the_profiles_differ(self):
        for room in ROOMS[:2]:
            with self.subTest(room=room):
                a = render_score('headphones', room)
                self.assertTrue(np.array_equal(a, score('headphones', room)))
                self.assertFalse(np.array_equal(score('headphones', room), score('speakers', room)))

    def test_baseline_constants_match_the_commit_when_git_has_it(self):
        base = baseline_module('room_score')
        if base is None:
            self.skipTest('git cannot supply %s' % BASELINE_COMMIT)
        x = np.asarray(base.render('midnight-library'), float)
        self.assertAlmostEqual(a_level(x, SCORE_RATE), BASELINE_SCORE_A['midnight-library'], delta=.05)
        self.assertAlmostEqual(float(np.median(iacc_windows(x, SCORE_RATE))), BASELINE_SCORE_IACC['midnight-library'], delta=.02)


# --- caches and toggling -------------------------------------------------------------------------------------------

class CacheEnvironment:
    """A private XDG_CACHE_HOME for the duration of one test."""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix='o16s-cache-')
        self.saved = os.environ.get('XDG_CACHE_HOME')
        os.environ['XDG_CACHE_HOME'] = self.folder

    def tearDown(self):
        if self.saved is None:
            os.environ.pop('XDG_CACHE_HOME', None)
        else:
            os.environ['XDG_CACHE_HOME'] = self.saved
        shutil.rmtree(self.folder, ignore_errors=True)


def ensure(room, profile, cancel_event=None):
    try:
        return room_score.ensure(room, cancel_event, spatial=profile)
    except TypeError as error:
        raise InterfaceMissing('room_score.ensure(room, cancel_event, spatial=%r) is not accepted: %s' % (profile, error))


def path_for(room, profile):
    try:
        return room_score.path_for(room, spatial=profile)
    except TypeError as error:
        raise InterfaceMissing('room_score.path_for(room, spatial=%r) is not accepted: %s' % (profile, error))


class ScoreCache(CacheEnvironment, unittest.TestCase):
    """11. The cache follows the toggle: one file per profile, never the wrong one, no thrash, 2.9 caches handled."""
    ROOM = 'night-drive'

    def test_each_profile_has_its_own_cache_file(self):
        self.assertNotEqual(path_for(self.ROOM, 'headphones'), path_for(self.ROOM, 'speakers'))
        self.assertEqual(path_for(self.ROOM, 'headphones').parent, room_score.cache_directory())

    def test_each_profile_gets_the_right_sound(self):
        h, s = ensure(self.ROOM, 'headphones'), ensure(self.ROOM, 'speakers')
        self.assertNotEqual(h, s)
        hd, hr = decode(h)
        sd, sr = decode(s)
        self.assertEqual((hr, sr), (SCORE_RATE, SCORE_RATE))
        self.assertLess(np.median(iacc_windows(hd, hr)), np.median(iacc_windows(sd, sr)) - .01)
        self.assertAlmostEqual(a_level(hd, hr), a_level(sd, sr), delta=LOUDNESS_DB)

    def test_toggling_back_and_forth_reuses_both_files(self):
        h = ensure(self.ROOM, 'headphones')
        s = ensure(self.ROOM, 'speakers')
        before = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in (h, s)}
        started = time.monotonic()
        self.assertEqual(ensure(self.ROOM, 'headphones'), h)
        self.assertEqual(ensure(self.ROOM, 'speakers'), s)
        self.assertEqual(ensure(self.ROOM, 'headphones'), h)
        self.assertLess(time.monotonic() - started, 2.0, 'a cached score is returned at once')
        self.assertEqual({p: (p.stat().st_mtime_ns, p.stat().st_size) for p in (h, s)}, before,
                         'a toggle rebuilt or removed a cached score')

    def test_a_2_9_cache_is_valid_or_rebuilt_never_the_wrong_sound(self):
        # Decision recorded in the plan (criterion 11): a 2.9 file (<room>-v2.<ext>) is never served as the
        # headphone score. It may serve the speaker score only if it is a valid one, i.e. no wider than 2.9
        # itself; the file the app is given always passes the measures of the profile it asked for.
        base = baseline_module('room_score')
        if base is None:
            self.skipTest('git cannot supply %s' % BASELINE_COMMIT)
        old = room_score.cache_directory() / ('%s-v2.%s' % (self.ROOM, room_score._extension()))
        room_score.write(np.asarray(base.render(self.ROOM), np.float32), old)
        old_bytes = old.read_bytes()
        h = ensure(self.ROOM, 'headphones')
        self.assertNotEqual(h.read_bytes(), old_bytes, 'the 2.9 score was served on headphones')
        hd, hr = decode(h)
        old_iacc = float(np.median(iacc_windows(decode(old)[0], hr)))
        self.assertLess(float(np.median(iacc_windows(hd, hr))), old_iacc - .01, 'the headphone score is no wider than 2.9')
        s = ensure(self.ROOM, 'speakers')
        sd, sr = decode(s)
        self.assertGreaterEqual(float(np.median(iacc_windows(sd, sr))), old_iacc - .02)
        self.assertAlmostEqual(a_level(sd, sr), a_level(decode(old)[0], sr), delta=LOUDNESS_DB)

    def test_a_damaged_cache_file_is_replaced(self):
        h = ensure(self.ROOM, 'headphones')
        good = h.read_bytes()
        h.write_bytes(b'')
        again = ensure(self.ROOM, 'headphones')
        self.assertEqual(again, h)
        self.assertEqual(decode(again)[0].shape[1], 2)
        self.assertGreater(len(again.read_bytes()), 1000)
        self.assertEqual(len(decode(again)[0]), len(decode(io_bytes(good, h))[0]))


def io_bytes(data, like):
    folder = Path(tempfile.mkdtemp(prefix='o16s-copy-'))
    path = folder / like.name
    path.write_bytes(data)
    return path


class ToggleWhileRendering(CacheEnvironment, unittest.TestCase):
    """12. A toggle while a score is being made: the first is cancelled at once and leaves nothing behind, the
    second is made, and the first can be made afterwards."""
    ROOM = 'velvet-circuit'

    def test_cancel_one_profile_then_make_the_other(self):
        stop = threading.Event()
        outcome = []

        def work():
            try:
                outcome.append(ensure(self.ROOM, 'headphones', stop))
            except (ValueError, InterfaceMissing) as error:
                outcome.append(error)
        thread = threading.Thread(target=work)
        thread.start()
        time.sleep(.3)
        began = time.monotonic()
        stop.set()
        thread.join(5)
        self.assertFalse(thread.is_alive(), 'the cancelled render is still running')
        if isinstance(outcome[0], InterfaceMissing):
            raise outcome[0]
        self.assertLess(time.monotonic() - began, 1.0)
        if isinstance(outcome[0], ValueError):
            self.assertFalse(path_for(self.ROOM, 'headphones').exists(), 'a cancelled render left a score')
        s = ensure(self.ROOM, 'speakers')
        self.assertGreater(s.stat().st_size, 1000)
        h = ensure(self.ROOM, 'headphones')
        self.assertNotEqual(h, s)
        self.assertEqual(decode(h)[0].shape[1], 2)
        leftovers = [p.name for p in room_score.cache_directory().iterdir() if p.name.startswith('.')]
        self.assertEqual(leftovers, [])


# --- documentation (criterion 14 of the plan is a source-text check) ----------------------------------------------

class Documentation(unittest.TestCase):
    def test_readme_and_changelog_describe_it(self):
        readme = (ROOT / 'README.md').read_text().lower()
        self.assertIn('headphones', readme)
        self.assertTrue('spatial' in readme or 'stereo' in readme)
        changelog = (ROOT / 'CHANGELOG.md').read_text()
        sections = changelog.split('\n## ')
        for section in sections:
            head = section.splitlines()[0] if section.splitlines() else ''
            # Revision at release (2026-12-06, integration owner): "the release that shipped it" was a guessed list
            # (2.9.3, 2.10.0, 3.0.0) and O16S ships in 2.12.0. Any release after 2.9.2 counts, as in O16A; the
            # required content (Headphones, spatial, mono) is unchanged.
            version = re.match(r'\[(\d+)\.(\d+)\.(\d+)\]', head)
            if head.startswith('[Unreleased]') or (version and tuple(map(int, version.groups())) > (2, 9, 2)):
                text = section.lower()
                if 'headphones' in text and 'spatial' in text and 'mono' in text:
                    return
        self.fail('CHANGELOG has no [Unreleased] (or the release that shipped it) entry naming Headphones, spatial and mono compatibility')


if __name__ == '__main__':
    unittest.main()
