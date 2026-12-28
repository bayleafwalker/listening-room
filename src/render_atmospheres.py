"""Unpack the Night masters for playback or render the procedural reference set.

Usage: python render_atmospheres.py ASSET_DIRECTORY [--procedural]

Only the procedural reference set is CC0-1.0.
The procedural textures repeat over forty seconds; all envelopes, filters and events wrap
around the same circular buffer. No third-party recordings, speech or network
access. Plain Python for the mono beds; the stereo presentations (O16S) also need numpy, which the asset build provides.

Each sound is built from the events that define it rather than from a filtered
noise bed: rain is thousands of small droplet ringings over a soft wash, a fire
is a low roar with clustered crackles and pops, thunder is long rolling rumbles
over light rain, wind is gust envelopes driving band-limited leaf rustle, the
train is a sway-modulated rumble with paired rail-joint clacks, and the cafe is
formant-shaped nonverbal babble with cup clinks and chair movement.

Level target: every bed is scaled to the same A-weighted RMS (A_TARGET_DB, the
measure of how loud a sound seems on ordinary speakers, not raw RMS, which
overrates deep rumbles), then peaks are softly limited below 0.65 of full scale.
"""
from array import array
import argparse
import functools
import hashlib
import json
import math
from pathlib import Path
import random
import sys
import wave

from atmosphere_catalogue import NIGHT_PROVENANCE, NIGHT_RATE, SOUNDS

RATE = 24000
SECONDS = 40
A_TARGET_DB = -31.0  # A-weighted RMS every bed is matched to (dB re full scale); low enough that thunder's raw RMS stays below -12 dBFS
TARGET_RMS = 10 ** (A_TARGET_DB / 20)  # kept for callers: the same target as a linear A-weighted RMS
PEAK_CEILING = .65
CONTROL_RATE = 100


def silence(count):
    return array('f', bytes(4 * count))


def noise(rng, count):
    return array('f', (rng.uniform(-1, 1) for _ in range(count)))


def lowpass(samples, cutoff, rate):
    """Circular one-pole filter; warm up across the preceding loop boundary."""
    a = 1 - math.exp(-2 * math.pi * cutoff / rate)
    value = 0.0
    warmup = min(len(samples), max(32, int(rate * 10 / max(cutoff, .1))))
    for sample in samples[-warmup:]:
        value += a * (sample - value)
    result = array('f')
    for sample in samples:
        value += a * (sample - value)
        result.append(value)
    return result


def biquad(samples, kind, freq, q, rate):
    """Circular two-pole filter ('lp', 'hp' or 'bp'), primed across the loop seam."""
    freq = min(freq, .45 * rate)
    w = math.tau * freq / rate
    cw, alpha = math.cos(w), math.sin(w) / (2 * q)
    if kind == 'bp':
        b0, b1, b2 = alpha, 0.0, -alpha
    elif kind == 'lp':
        b0, b1, b2 = (1 - cw) / 2, 1 - cw, (1 - cw) / 2
    else:
        b0, b1, b2 = (1 + cw) / 2, -(1 + cw), (1 + cw) / 2
    a0 = 1 + alpha
    b0, b1, b2 = b0 / a0, b1 / a0, b2 / a0
    a1, a2 = -2 * cw / a0, (1 - alpha) / a0
    x1 = x2 = y1 = y2 = 0.0
    count = len(samples)
    warm = min(count, int(rate * (.05 + 12 * q / (math.pi * freq))))
    for x in samples[count - warm:]:
        y = b0 * x + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        x2, x1, y2, y1 = x1, x, y1, y
    out = array('f')
    append = out.append
    for x in samples:
        y = b0 * x + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        x2, x1, y2, y1 = x1, x, y1, y
        append(y)
    return out


def ring(buf, start, freq, tau, amp, rate, phase=0.0):
    """A wrapped damped sinusoid (a droplet, clink or thump), exact by recurrence."""
    n = len(buf)
    count = min(n, max(4, int(tau * 6 * rate)))
    r = math.exp(-1 / (tau * rate))
    w = math.tau * min(freq, .45 * rate) / rate
    c, r2 = 2 * r * math.cos(w), r * r
    y1, y2 = amp * math.sin(phase), amp * math.sin(phase - w) / r
    ramp = max(2, int(.0003 * rate))
    for j in range(count):
        if j:
            y = c * y1 - r2 * y2
            y2, y1 = y1, y
        buf[(start + j) % n] += y1 * (min(1.0, (j + 1) / ramp) if j < ramp else 1.0)


def burst(buf, start, length, amp, rng):
    """A short wrapped noise snap with a squared linear decay."""
    n = len(buf)
    length = max(2, length)
    for j in range(length):
        buf[(start + j) % n] += amp * rng.uniform(-1, 1) * (1 - j / length) ** 2


def scaled(rng, count, knots, lo, hi, power=1.0):
    """Circular smooth random control curve across the whole loop, `knots` points."""
    knots = max(2, int(knots))
    values = [lo + (hi - lo) * rng.random() ** power for _ in range(knots)]
    out = array('f')
    for i in range(count):
        pos = i * knots / count
        a = int(pos)
        f = pos - a
        f = f * f * (3 - 2 * f)
        out.append(values[a] + (values[(a + 1) % knots] - values[a]) * f)
    return out


def upsample(control, count):
    """Circular linear interpolation of a control-rate curve onto the sample grid."""
    k = len(control)
    out = array('f')
    for i in range(count):
        pos = i * k / count
        a = int(pos)
        f = pos - a
        out.append(control[a] + (control[(a + 1) % k] - control[a]) * f)
    return out


def control_length(seconds):
    return max(8, int(seconds * CONTROL_RATE))


def add_bump(curve, center_seconds, rise, fall, amp, tail=2.0):
    """Cosine rise, then a cosine (tail=0) or exponential-ish (tail>0) fall, wrapped."""
    k = len(curve)
    rise_n, fall_n = max(1, int(rise * CONTROL_RATE)), max(1, int(fall * CONTROL_RATE))
    center = int(center_seconds * CONTROL_RATE)
    for j in range(-rise_n, fall_n):
        if j < 0:
            shape = .5 - .5 * math.cos(math.pi * (j + rise_n) / rise_n)
        elif tail:
            shape = math.exp(-tail * j / fall_n) * (.5 + .5 * math.cos(math.pi * j / fall_n))
        else:
            shape = .5 + .5 * math.cos(math.pi * j / fall_n)
        curve[(center + j) % k] += amp * shape


def multiply(a, b, power=1.0):
    if power == 1.0:
        return array('f', (x * y for x, y in zip(a, b)))
    return array('f', (x * abs(y) ** power for x, y in zip(a, b)))


def mix(count, *layers):
    out = silence(count)
    for weight, layer in layers:
        for i in range(count):
            out[i] += weight * layer[i]
    return out


def parts(count, wash=(), events=(), drift=(), sources=()):
    """A bed as its placeable layers (each already weighted). `wash` is the diffuse continuous part, `events` the
    discrete sounds that are placed in space one by one, `drift` is a continuous sound that has a place (a gust, a
    roll of thunder) which changes only now and then, and `sources` are talkers that stay where they sit (one signal each). The
    layers add up to exactly the mono bed."""
    return {'wash': mix(count, *wash), 'events': mix(count, *events), 'drift': mix(count, *drift),
            'sources': list(sources)}


def flatten(layers):
    """The mono bed: wash, events and sources added."""
    count = len(layers['wash'])
    return mix(count, (1.0, layers['wash']), (1.0, layers['events']), (1.0, layers['drift']),
               *[(1.0, voice) for voice in layers['sources']])


def tscale(seconds):
    return min(1.0, seconds / SECONDS)


def reflections(signal, rate, taps):
    """Short, dark reflections. Delays wrap so tails survive the loop boundary."""
    result = signal[:]
    for delay, gain, cutoff in taps:
        tail = lowpass(signal, cutoff, rate)
        offset = round(delay * rate) % len(signal)
        for i, sample in enumerate(tail[-offset:] + tail[:-offset]):
            result[i] += gain * sample
    return result


def rain_layer(rng, count, rate, seconds, density=1.0, level=1.0, wash_level=.064, spread=.75, close=True):
    """Wash, dense small droplets with varied pitch and level, plinks and runnels."""
    white = noise(rng, count)
    wash = mix(count, (.55, biquad(white, 'bp', 3000, .4, rate)),
               (.135, biquad(white, 'lp', 700, .7, rate)))
    wash = multiply(wash, scaled(rng, count, seconds * .5, .8, 1.15))
    out = silence(count)
    # Keep splashes independent so varying their duration leaves the storm timeline intact.
    splash = random.Random('rain on the pane')
    spray = silence(count) if close else None
    for _ in range(max(2, int(seconds * 125 * density))):
        at = rng.randrange(count)
        pitch = math.exp(rng.uniform(math.log(1550), math.log(5600)))
        decay = rng.uniform(.0012, .0042)
        strength = .30 * math.tanh(.118 * math.exp(rng.gauss(0, spread)))
        if close:
            burst(spray, at, int(rate * decay * 1.6), min(strength, .15) * 1.35, splash)
            decay *= .64
        ring(out, at, pitch, decay, strength, rate)
    for _ in range(max(1, int(seconds * 7 * density))):
        ring(out, rng.randrange(count), rng.uniform(1100, 2800), rng.uniform(.006, .014),
             .05 * math.exp(rng.gauss(0, .4)), rate)
    for _ in range(max(1, int(seconds * .55 * density))):
        start = rng.randrange(count)
        ring(out, start, rng.uniform(550, 1100), rng.uniform(.016, .030),
             .065 * math.exp(rng.gauss(0, .3)), rate)
        ring(out, start, rng.uniform(2800, 4200), .004, .12, rate)
    runnels = silence(control_length(seconds))
    for _ in range(max(1, int(seconds / 4.5 * density))):
        add_bump(runnels, rng.uniform(0, seconds), rng.uniform(.25, .6),
                 rng.uniform(.5, 1.3), rng.uniform(.5, 1.0), tail=0)
    # A rivulet breaks into small taps along the sill.
    for i, flow in enumerate(runnels):
        if close and flow and rng.random() < flow * .14:
            ring(out, int(i * rate / CONTROL_RATE), rng.uniform(720, 1550), .009, .05 * flow, rate)
    if close:
        out = mix(count, (1.0, out), (1.0, biquad(spray, 'bp', 3700, .8, rate)))
    out = reflections(out, rate, ((.0037, .34, 1850), (.012, .21, 1200)))
    trickle = multiply(biquad(white, 'bp', 3650, 1.1, rate), upsample(runnels, count))
    return parts(count, wash=[(level * wash_level, wash), (level * .067, trickle)], events=[(level, out)])


def fire(rng, count, rate, seconds):
    white = noise(rng, count)
    roar = mix(count, (1.25, biquad(white, 'lp', 115, .7, rate)),
               (.23, biquad(white, 'bp', 380, 1.15, rate)))
    flicker = scaled(rng, count, seconds * 1.4, .55, 1.1)
    out = multiply(roar, flicker)
    hiss_env = silence(control_length(seconds))
    for _ in range(max(1, int(seconds / 7))):
        add_bump(hiss_env, rng.uniform(0, seconds), rng.uniform(.15, .4),
                 rng.uniform(.4, 1.0), rng.uniform(.5, 1.0), tail=0)
    hiss = multiply(biquad(white, 'hp', 4500, .7, rate), upsample(hiss_env, count))
    events = silence(count)
    for _ in range(max(1, int(seconds * 2.3))):
        cluster = rng.randrange(count)
        for _ in range(rng.randint(1, 7)):
            at = (cluster + int(rng.expovariate(1 / .05) * rate)) % count
            kind = rng.random()
            if kind < .78:
                burst(events, at, int(rng.uniform(.001, .005) * rate),
                      .40 * math.tanh(.34 * math.exp(rng.gauss(0, .85))), rng)
            elif kind < .97:
                ring(events, at, rng.uniform(700, 2400), rng.uniform(.002, .006),
                     .18 * math.tanh(1.32 * math.exp(rng.gauss(0, .5))), rate, phase=1.2)
                burst(events, at, int(.003 * rate), .20, rng)
            else:
                ring(events, at, rng.uniform(240, 520), rng.uniform(.005, .010), .094, rate, phase=1.2)
                burst(events, at, int(.006 * rate), .26, rng)
    # A hollow log answers each snap with a softer, lower knock.
    wood = biquad(events, 'bp', 460, 2.2, rate)
    sparks = biquad(events, 'lp', 5400, .7, rate)
    return parts(count, wash=[(.255, out), (.023, hiss)], events=[(.85, sparks), (.62, wood)])


def thunder(rng, count, rate, seconds):
    scale = tscale(seconds)
    # Light rain that is clearly audible between the rolls: a few evenly sized droplets plus a wash that swells and
    # fades over seconds. Sharp or dense droplets would either hide a loop-seam click or make thunder sound like
    # the rain bed; the swells keep the rain below the rain-on-glass bed's typical level.
    rain = rain_layer(rng, count, rate, seconds, density=.15, level=.15, wash_level=0, spread=.3, close=False)
    wash = biquad(noise(rng, count), 'bp', 3200, .5, rate)
    swell = scaled(rng, count, seconds * .5, .1, 1.0, power=3.5)
    white = noise(rng, count)
    sub = mix(count, (1.0, biquad(white, 'lp', 80, .8, rate)), (.8, biquad(white, 'bp', 48, 1.4, rate)))
    body = biquad(white, 'lp', 210, .7, rate)
    envelope = silence(control_length(seconds))
    rolls = max(2, round(seconds / 9.5))
    spacing = seconds / rolls
    for r in range(rolls):
        at = (r + .5 + rng.uniform(-.35, .35)) * spacing
        add_bump(envelope, at, rng.uniform(.3, .8) * scale, 3.5 * scale + rng.uniform(0, 1.5) * scale,
                 rng.uniform(.7, 1.0), tail=2.2)
        for _ in range(rng.randint(3, 5)):
            add_bump(envelope, at + rng.uniform(.5, 4.5) * scale, rng.uniform(.3, .7) * scale,
                     rng.uniform(1.4, 2.6) * scale, rng.uniform(.25, .6), tail=2.0)
    # a faint continuous rumble under the rolls, so the quiet between them is never silent
    env = array('f', (e + .036 for e in upsample(envelope, count)))
    # The high front arrives first. Low echoes return from farther away
    # after the front has passed, with less bass below a speaker's range.
    rumble = multiply(biquad(sub, 'hp', 21, .7, rate), env)
    rumble = reflections(rumble, rate, ((.31, .34, 105), (.83, .22, 75), (1.24, .16, 60)))
    front = array('f', (b * e * e for b, e in zip(body, env)))
    return parts(count, wash=[(1.0, rain['wash']), (.05, multiply(wash, swell))],
                 events=[(1.0, rain['events'])], drift=[(1.96, rumble), (.75, front)])


def wind(rng, count, rate, seconds):
    scale = tscale(seconds)
    white = noise(rng, count)
    gusts = silence(control_length(seconds))
    n_gusts = max(2, round(seconds / 6))
    for k in range(n_gusts):
        add_bump(gusts, (k + rng.uniform(.1, .9)) * seconds / n_gusts,
                 rng.uniform(1.2, 2.6) * scale, rng.uniform(1.8, 3.4) * scale,
                 rng.uniform(.5, 1.0), tail=0)
    curve = array('f', (min(1.4, .10 + g) for g in gusts))
    gust = upsample(curve, count)
    howl = multiply(mix(count, (1.0, biquad(white, 'lp', 220, .7, rate)),
                        (.45, biquad(white, 'bp', 600, .5, rate))), gust)
    flutter = scaled(rng, count, seconds * 28, .15, 1.0, power=1.6)
    leaves = multiply(multiply(mix(count, (1.0, biquad(white, 'bp', 3300, .8, rate)),
                                   (.2, biquad(white, 'bp', 5600, 1.0, rate))), flutter),
                      gust, power=1.7)
    ticks = silence(count)
    wanted = int(seconds * 55)
    placed = 0
    while placed < wanted:
        at = rng.randrange(count)
        if rng.random() < gust[at] ** 1.5 / 1.4:
            burst(ticks, at, int(rng.uniform(.003, .008) * rate), .09 * math.exp(rng.gauss(0, .5)), rng)
        placed += 1
    ticks = biquad(ticks, 'hp', 2200, .7, rate)
    # The canopy keeps moving after the near branches settle.
    canopy = biquad(noise(rng, count), 'bp', 1350, .9, rate)
    lag = int(.52 * rate)
    canopy = multiply(canopy, gust[-lag:] + gust[:-lag], power=1.35)
    return parts(count, wash=[(.30, leaves), (.16, canopy)], events=[(.28, ticks)], drift=[(1.0, howl)])


def train(rng, count, rate, seconds):
    white = noise(rng, count)
    beats = max(1, round(seconds / .9))
    sway_a = max(1, round(.21 * seconds))
    sway_b = max(1, round(.13 * seconds))
    sway = array('f', (1 + .18 * math.sin(math.tau * sway_a * i / count + 1.1)
                       + .105 * math.sin(math.tau * sway_b * i / count) for i in range(count)))
    rumble = multiply(mix(count, (1.0, biquad(white, 'lp', 115, .7, rate)),
                          (.8, biquad(white, 'bp', 58, 1.2, rate))), sway)
    hiss = biquad(white, 'bp', 1000, .5, rate)
    clacks = silence(count)
    period = count / beats
    for beat in range(beats):
        first = int(period * (beat + .5) + rng.uniform(-.004, .004) * rate) % count  # seam falls between clacks
        level = rng.uniform(.9, 1.04) * sway[first]
        for gap, weight, low in ((0.0, 1.0, 190), (.15, .72, 160)):
            at = (first + int(gap * rate)) % count
            ring(clacks, at, low, .041, .46 * level * weight, rate, phase=1.2)
            ring(clacks, at, low * 2.3, .020, .22 * level * weight, rate, phase=1.2)
            ring(clacks, at, 1350, .006, .16 * level * weight, rate, phase=1.2)
            burst(clacks, at, int(.008 * rate), .30 * level * weight, rng)
    # A carriage panel resonates with wheel noise and the passing joints.
    panel = biquad(white, 'bp', 245, 3.2, rate)
    panel = multiply(panel, scaled(rng, count, seconds * .34, .3, 1.2))
    clacks = reflections(clacks, rate, ((.023, .36, 650), (.059, .24, 440)))
    return parts(count, wash=[(1.0, rumble), (.081, hiss), (.22, panel)], events=[(1.0, clacks)])


VOWELS = ((730, 1090), (530, 1840), (270, 2290), (570, 840), (300, 870), (660, 1720), (440, 1020))


def babble_voice(rng, buf, rate, seconds, level):
    """One nonverbal talker: voiced syllables shaped by drifting vowel formants."""
    n = len(buf)
    base = rng.choice((rng.uniform(95, 140), rng.uniform(170, 240)))
    t = rng.uniform(0, 2)
    while t < seconds:
        phrase_end = t + rng.uniform(.8, 2.4)
        phrase_level = level * rng.uniform(.5, 1.0)
        while t < phrase_end:
            length = int(rng.uniform(.11, .26) * rate)
            f1, f2 = rng.choice(VOWELS)
            f1, f2 = f1 * rng.uniform(.93, 1.07), f2 * rng.uniform(.93, 1.07)
            sections = []
            for freq, q in ((f1, 5.0), (f2, 7.0), (2650, 6.0)):
                w = math.tau * min(freq, .45 * rate) / rate
                alpha = math.sin(w) / (2 * q)
                a0 = 1 + alpha
                sections.append([alpha / a0, -alpha / a0, -2 * math.cos(w) / a0, (1 - alpha) / a0, 0.0, 0.0, 0.0, 0.0])
            start = int(t * rate)
            f0 = base * rng.uniform(.9, 1.12)
            glide = rng.uniform(-.08, .08)
            phase = rng.random()
            consonant = rng.random() < .4
            for j in range(length):
                phase += f0 * (1 + glide * (j / length - .5)) / rate
                phase -= int(phase)
                x = 2 * phase - 1
                total = 0.0
                for s, weight in zip(sections, (1.0, .55, .12)):
                    y = s[0] * x + s[1] * s[5] - s[2] * s[6] - s[3] * s[7]
                    s[5], s[4], s[7], s[6] = s[4], x, s[6], y
                    total += weight * y
                if consonant and j < int(.02 * rate):
                    total += .5 * rng.uniform(-1, 1) * (1 - j / (.02 * rate))
                buf[(start + j) % n] += phrase_level * total * math.sin(math.pi * j / length) ** 2
            t += length / rate + rng.uniform(.01, .06)
        t += rng.uniform(.4, 2.4)


def cafe(rng, count, rate, seconds):
    white = noise(rng, count)
    room = multiply(mix(count, (1.0, biquad(white, 'bp', 650, .35, rate)),
                        (.5, biquad(white, 'lp', 220, .7, rate))), scaled(rng, count, seconds * .4, .8, 1.2))
    talkers = []
    for weight in (1.0, .55, .4, .3):
        voice = silence(count)
        babble_voice(rng, voice, rate, seconds, weight)
        talkers.append(lowpass(lowpass(voice, 1800, rate), 3500, rate))
    clinks = silence(count)
    for _ in range(max(1, int(seconds / 4))):
        at = rng.randrange(count)
        base = rng.uniform(1850, 3350)
        for _ in range(rng.randint(1, 3)):
            tau = rng.uniform(.04, .11)
            for ratio, weight, decay in ((1.0, 1.0, 1.0), (2.32, .5, .6), (4.17, .25, .4)):
                pitch = base * ratio * rng.uniform(.99, 1.01)
                strength = .108 * weight * rng.uniform(.7, 1.0)
                if pitch < .45 * rate:
                    ring(clinks, at, pitch, tau * decay, strength, rate, phase=1.0)
            at = (at + int(rng.uniform(.08, .3) * rate)) % count
            base *= rng.uniform(.85, 1.2)
    moves = silence(count)
    for _ in range(max(1, int(seconds / 10))):
        at = rng.randrange(count)
        if rng.random() < .5:
            ring(moves, at, rng.uniform(70, 110), .06, .16, rate, phase=1.0)
            burst(moves, at, int(.05 * rate), .12, rng)
        else:
            length = int(rng.uniform(.35, .8) * rate)
            scrape = biquad(noise(rng, length), 'bp', rng.uniform(220, 380), 1.2, rate)
            for j in range(length):
                moves[(at + j) % count] += .35 * scrape[j] * math.sin(math.pi * j / length) ** 2
    # Early returns from the walls soften individual syllables.
    voices = [reflections(voice, rate, ((.031, .37, 1450), (.067, .28, 1100), (.113, .18, 850)))
              for voice in talkers]
    return parts(count, wash=[(.16, room)], events=[(.81, clinks), (.75, moves)],
                 sources=[mix(count, (gain, voice)) for gain, voice in zip((.59, .82, .82, .90), voices)])


VOICES = {'rain-glass': lambda rng, count, rate, seconds: rain_layer(rng, count, rate, seconds),
          'fireplace': fire, 'distant-thunder': thunder, 'forest-wind': wind,
          'train-carriage': train, 'cafe-murmur': cafe}


def a_weighted_rms(samples, rate=RATE):
    """A-weighted RMS (IEC 61672 curve, 0 dB at 1 kHz) via bilinear one-pole sections; linear in the input level."""
    def section(kind, freq):
        k = math.tan(math.pi * freq / rate)
        if kind == 'hp':
            return 1 / (1 + k), -1 / (1 + k), -(1 - k) / (1 + k)
        return k / (1 + k), k / (1 + k), -(1 - k) / (1 + k)
    stages = [section('hp', 20.6)] * 2 + [section('hp', 107.7), section('hp', 737.9)] + [section('lp', min(12194, .4 * rate))] * 2
    x = samples
    for b0, b1, a1 in stages:
        out = array('f', bytes(4 * len(x)))
        px = py = 0.0
        for i, v in enumerate(x):
            py = b0 * v + b1 * px - a1 * py
            px = v
            out[i] = py
        x = out
    # gain that makes the cascade 0 dB at 1 kHz
    w = 2 * math.pi * 1000 / rate
    z = complex(math.cos(w), -math.sin(w))
    h = 1.0
    for b0, b1, a1 in stages:
        h *= (b0 + b1 * z) / (1 + a1 * z)
    gain = 1 / abs(h)
    return gain * math.sqrt(sum(v * v for v in x) / len(x))


def normalise(samples):
    """Remove DC, set the A-weighted target level, then softly limit peaks below the ceiling."""
    count = len(samples)
    mean = sum(samples) / count
    centred = [x - mean for x in samples]
    knee = PEAK_CEILING * .78
    span = PEAK_CEILING - knee
    result = centred
    for _ in range(3):
        gain = TARGET_RMS / max(a_weighted_rms(result), 1e-9)
        result = [x * gain for x in result]
        result = [math.copysign(knee + span * math.tanh((abs(x) - knee) / span), x) if abs(x) > knee else x
                  for x in result]
    mean = sum(result) / count
    return array('h', (round((x - mean) * 32767) for x in result))


@functools.lru_cache(maxsize=8)
def layers_of(identity, rate=RATE, seconds=SECONDS):
    """The bed's placeable layers (see parts()); deterministic for the identity."""
    if identity not in {item['id'] for item in SOUNDS}:
        raise ValueError('Unknown atmosphere')
    if rate < 8000 or seconds < 2:
        raise ValueError('Sound beds need at least two seconds at 8 kHz')
    rng = random.Random(int.from_bytes(hashlib.sha256(identity.encode()).digest()[:8], 'big'))
    return VOICES[identity](rng, int(rate * seconds), rate, seconds)


@functools.lru_cache(maxsize=8)
def render(identity, rate=RATE, seconds=SECONDS):
    """The mono reference bed, as 16-bit samples."""
    return normalise(flatten(layers_of(identity, rate, seconds)))


# -- spatial presentation ------------------------------------------------------------------------------------
#
# Two profiles of the same bed. 'headphones' places the discrete events across the stereo image with a level
# difference and an interaural delay of up to 0.8 ms, spreads the diffuse part into two decorrelated channels
# and swings the whole scene slowly (whole orbits per loop). 'speakers' keeps a near-mono image: small level
# differences, no delay, almost no decorrelation, a barely perceptible swing.
#
# Mono compatibility is by construction, not by luck. The diffuse part is mid/side, L = a*m + b*s and
# R = a*m - b*s, so the (L+R)/sqrt2 fold-down is the mid alone: a decorrelated side channel cannot cancel
# anything, and it is high-passed so the low rumble stays centred. Events carry a delay and a level difference
# that agree (a source on the left is both louder and earlier on the left) with a different delay for every
# event, so their comb notches fall at different frequencies and average out in the fold-down; the
# frequency range of the delay stays inside what the ear reads as a position. Every filter and shift is
# circular, so the loop still wraps without a click.

PROFILES = ('speakers', 'headphones')
# A position is one of nine steps (index -4 left .. 4 right). `ild` is the level difference and `delay_ms` the
# interaural delay at each distance from the centre. They agree, and they are tied together on purpose: a delayed
# copy cancels itself in the mono fold-down at the frequencies where the delay is half a period, unless the level
# difference is large enough (12 dB or more here) that the quieter copy cannot take more than about 6 dB off the
# louder one in the (L+R)/sqrt2 fold-down. So the steps with a delay of 0.2 ms or more carry 12 to 13 dB, and the
# steps near the centre (0 to 3 dB) carry a delay of at most one sample, too short to cancel anything below 12 kHz.
SPATIAL = {
    'headphones': {'match': True, 'ild': (0, 3.0, 12.0, 12.5, 13.0), 'delay_ms': (0, .04, .21, .42, .75), 'weights': (.3, .3, .2, .1, .1),
                   'bias': .4, 'drift_bias': .6, 'swing_db': 2.5, 'mid': .7, 'talker_db': 3.5, 'drift_beds': {'distant-thunder': -9.0},
                   'forward_beds': {'train-carriage': 2.65, 'rain-glass': 3.2}, 'lift_beds': {'train-carriage': 2.8},
                   'mid_beds': {'train-carriage': .5, 'cafe-murmur': .5, 'rain-glass': .45, 'fireplace': .20, 'distant-thunder': .8},
                   'weights_beds': {'train-carriage': (.2, .25, .25, .15, .15), 'distant-thunder': (.6, .3, .1, 0, 0)}, 'air': {'train-carriage': .12, 'forest-wind': .3},
                   'talkers': ((-4.0, .17), (4.0, .17), (-2.0, .17), (2.0, .17))},
    'speakers': {'match': False, 'ild': (0, .4, .8, 1.2, 1.6), 'delay_ms': (0, 0, 0, 0, 0), 'weights': (.35, .45, .2, 0, 0),
                 'bias': .1, 'drift_bias': .12, 'swing_db': .6, 'mid': .97, 'talker_db': 1.5, 'drift_beds': {}, 'forward_beds': {'cafe-murmur': 1.5}, 'lift_beds': {'cafe-murmur': 1.5}, 'mid_beds': {}, 'weights_beds': {}, 'air': {},
                 'talkers': ((-1.0, 0), (.8, 0), (-.4, 0), (.4, 0))},
}
ORBIT_WHOLE = {'rain-glass': 2, 'fireplace': 4, 'distant-thunder': 1, 'forest-wind': 1,
               'train-carriage': 3, 'cafe-murmur': 2}      # whole orbits per loop, so the swing is periodic
STEPS = 9
DRIFT_HOLD = (3.0, 7.0)  # seconds a drifting sound keeps its place
HOLD = (.15, .4)        # seconds an event position is held before the next event may sit elsewhere


def spatial_profile(spatial):
    if spatial not in SPATIAL:
        raise ValueError('Choose headphones or speakers')
    return SPATIAL[spatial]


def circular_filter(np, x, response):
    return np.fft.irfft(np.fft.rfft(x) * response, len(x))


def decorrelator(np, n, rate, rng):
    """Frequency response of a short random-phase all-pass (about 40 ms, so envelopes survive) times a
    high-pass crossover: below 150 Hz nothing, above 500 Hz everything."""
    size = 1024
    phase = np.exp(1j * rng.uniform(-np.pi, np.pi, size // 2 + 1))
    phase[0] = phase[-1] = 1
    h = np.fft.irfft(phase, size)
    freqs = np.fft.rfftfreq(n, 1 / rate)
    x = np.clip((freqs - 150) / 350, 0, 1)
    return np.fft.rfft(h, n) * (x * x * (3 - 2 * x))


def a_power_np(np, x, rate):
    f2 = np.fft.rfftfreq(len(x), 1 / rate) ** 2
    ra = (12194 ** 2 * f2 ** 2) / ((f2 + 20.6 ** 2) * np.sqrt((f2 + 107.7 ** 2) * (f2 + 737.9 ** 2)) * (f2 + 12194 ** 2))
    return float(np.sum(2 * np.abs(np.fft.rfft(x)) ** 2 / len(x) ** 2 * ra ** 2 * 10 ** .4))


def event_steps(np, rng, n, rate, spec, orbit, hold=None, fade=.008, bias=None):
    """Weights (STEPS, n), summing to one at every sample: the step each stretch of events sits at, with soft joins.
    The side of a stretch follows the slow orbit (`orbit(t)` in -1..1, left positive) with probability, so the image
    swings over the loop while single events still land on both sides."""
    weights = np.zeros((STEPS, n))
    magnitude = np.array(spec['weights']) / sum(spec['weights'])
    at = 0
    while at < n:
        length = max(8, int(rng.uniform(*(hold or HOLD)) * rate))
        distance = int(rng.choice(len(magnitude), p=magnitude))
        left = rng.random() < .5 + (spec['bias'] if bias is None else bias) * orbit((at + length / 2) / rate)
        weights[4 + (distance if left else -distance), at:at + length] = 1.0
        at += length
    width = max(3, int(fade * rate))
    kernel = np.zeros(n)
    kernel[:width] = np.hanning(width + 2)[1:-1]
    kernel /= kernel.sum()
    spectrum = np.fft.rfft(np.roll(kernel, -(width // 2)))
    return np.fft.irfft(np.fft.rfft(weights, axis=1) * spectrum, n, axis=1)


def place_at(np, signal, rate, ild, delay_ms):
    """The signal with a level difference (dB, left minus right) and an interaural delay (ms), the louder side
    being the earlier one: (left, right)."""
    delay = int(round(delay_ms * rate / 1000))
    delayed = np.roll(signal, delay) if delay else signal
    return (10 ** (ild / 40) * (signal if ild >= 0 else delayed),
            10 ** (-ild / 40) * (signal if ild <= 0 else delayed))


def place_step(np, signal, spec, rate, step):
    """The signal at one of the nine steps. Positive steps are on the left."""
    return place_at(np, signal, rate, math.copysign(spec['ild'][abs(step)], step), spec['delay_ms'][abs(step)])


def match_character(np, stereo, reference, rate, limit_db=6.0):
    """One gentle gain curve (third-octave bands, at most `limit_db` either way, no overall level change) on both
    channels that brings the long-term spectrum of the mono fold-down to the reference bed's: a placed bed keeps its
    character. Every band's level difference between the channels, their delays and their timing are kept, because the
    curve is the same on both; only the broadband correlation moves, as it does with any filter."""
    n = len(reference)
    freqs = np.fft.rfftfreq(n, 1 / rate)
    fold = np.abs(np.fft.rfft(stereo.mean(axis=1))) ** 2
    want = np.abs(np.fft.rfft(reference)) ** 2
    edges = 20 * 2 ** (np.arange(0, 40) / 3)
    edges = np.append(edges[edges < rate / 2], rate / 2 + 1)    # the last band reaches the Nyquist frequency
    centres, gains = [], []
    for low, high in zip(edges[:-1], edges[1:]):
        band = (freqs >= low) & (freqs < high)
        if band.any():
            centres.append(math.sqrt(low * high))
            gains.append(10 * math.log10(max(want[band].sum(), 1e-30) / max(fold[band].sum(), 1e-30)))
    gains = np.array(gains) - np.median(gains)
    gains = np.clip(gains, -limit_db, limit_db)
    curve = np.interp(np.log(np.maximum(freqs, 1.0)), np.log(centres), gains)
    return np.stack([circular_filter(np, stereo[:, k], 10 ** (curve / 20)) for k in (0, 1)], axis=1)


def spatialise(identity, profile, rate=RATE, seconds=SECONDS):
    """Float stereo (n, 2) for the bed in the profile, before levelling."""
    import numpy as np
    spec = spatial_profile(profile)
    spec = dict(spec, weights=spec['weights_beds'].get(identity, spec['weights']))
    layers = layers_of(identity, rate, seconds)
    n = len(layers['wash'])
    # the same random stream serves both profiles: events sit on the same steps, with different distances
    rng = np.random.default_rng(int.from_bytes(hashlib.sha256(('spatial:' + identity).encode()).digest()[:8], 'big'))
    whole, start = ORBIT_WHOLE.get(identity, 1), float(rng.uniform(0, math.tau))
    orbit = lambda t: math.sin(math.tau * whole * t / seconds + start)
    # placed sounds a little ahead of the diffuse part, per bed where the fold-down needs it (the rain's drops on
    # headphones, the train's clacks, the cafe's clinks on speakers): without it the fold-down loses them
    forward = 10 ** (spec['forward_beds'].get(identity, 0.0) / 20)
    wash = np.asarray(layers['wash'], float)
    lift = 10 ** (spec['lift_beds'].get(identity, 0.0) / 20)
    if lift != 1:
        # placed sounds carry more power than their wash once they are placed (a level difference adds power on
        # the louder side), and levelling takes that from everything else, the low roar and the slow sway first
        # (they carry little A-weighted level): the wash below 300 Hz gets it back
        freqs = np.fft.rfftfreq(n, 1 / rate)
        low = 1 - np.clip((freqs - 300) / 300, 0, 1)
        wash = circular_filter(np, wash, 1 + (lift - 1) * low * low * (3 - 2 * low))
    side = circular_filter(np, wash, decorrelator(np, n, rate, rng))
    mid = spec['mid_beds'].get(identity, spec['mid'])
    a, b = math.sqrt(mid), math.sqrt(1 - mid)
    swing = spec['swing_db'] * np.sin(math.tau * whole * np.arange(n) / n + start)
    # the scene sways as a whole: the diffuse part and the talkers; placed events keep their steps (a swing on
    # top of a step would take the level difference below what keeps their delay safe in the fold-down)
    sway = (10 ** (swing / 40), 10 ** (-swing / 40))
    left, right = (a * wash + b * side) * sway[0], (a * wash - b * side) * sway[1]
    placed = forward * np.asarray(layers['events'], float)
    steps = event_steps(np, rng, n, rate, spec, orbit)
    for index in range(STEPS):
        l, r = place_step(np, placed, spec, rate, index - 4)
        # Keep close impacts at the same power as they move across the stereo image.
        if identity in ('train-carriage', 'rain-glass', 'fireplace'):
            gain = math.sqrt(math.cosh(math.log(10) * spec['ild'][abs(index - 4)] / 20))
            l /= gain
            r /= gain
        left += steps[index] * l
        right += steps[index] * r
    drift = 10 ** (spec['drift_beds'].get(identity, 0.0) / 20) * np.asarray(layers['drift'], float)
    steps = event_steps(np, rng, n, rate, spec, orbit, hold=DRIFT_HOLD, fade=.8, bias=spec['drift_bias'])
    for index in range(STEPS):
        l, r = place_step(np, drift, spec, rate, index - 4)
        left += steps[index] * l
        right += steps[index] * r
    air = spec['air'].get(identity, 0)
    if air:
        # a little decorrelated air around the placed sounds, in opposite phase on the two sides: the fold-down
        # never hears it, and a bed that is all events (the train's clacks) is no longer a single point
        halo = circular_filter(np, placed + drift, decorrelator(np, n, rate, rng)) * math.sqrt(air)
        left += halo
        right -= halo
    # the talkers sit where they are; their voices are below 3 kHz, where the short delays used here cannot
    # comb the fold-down, so a smaller level difference is enough
    for source, (ild, delay) in zip(layers['sources'], spec['talkers']):
        l, r = place_at(np, 10 ** (spec['talker_db'] / 20) * np.asarray(source, float), rate, ild, delay)
        left += l * sway[0]
        right += r * sway[1]
    stereo = np.stack([left, right], axis=1)
    if spec['match']:
        reference = spatialise(identity, 'speakers', rate, seconds).mean(axis=1)
        stereo = match_character(np, stereo, reference, rate)
    return stereo


def level_stereo(np, stereo, target_power, rate):
    """Common gain to the mono bed's A-weighted power (mean over the channels), then a soft limiter, repeated."""
    knee = PEAK_CEILING * .78
    span = PEAK_CEILING - knee
    out = stereo - stereo.mean(axis=0)
    for _ in range(4):
        power = np.mean([a_power_np(np, out[:, c], rate) for c in range(2)])
        out = out * math.sqrt(target_power / max(power, 1e-20))
        over = np.abs(out) > knee
        out[over] = np.sign(out[over]) * (knee + span * np.tanh((np.abs(out[over]) - knee) / span))
    return out - out.mean(axis=0)


def render_spatial(identity, profile, rate=RATE, seconds=SECONDS):
    """Interleaved 16-bit stereo samples (array 'h') for the bed in the profile."""
    import numpy as np
    spatial_profile(profile)
    mono = np.asarray(render(identity, rate, seconds), float) / 32768
    stereo = level_stereo(np, spatialise(identity, profile, rate, seconds), a_power_np(np, mono, rate), rate)
    pcm = np.round(stereo * 32767).astype('<i2')
    out = array('h')
    out.frombytes(pcm.tobytes())
    return out


def write_wav(path, samples, rate, channels):
    if sys.byteorder != 'little':
        samples.byteswap()
    with wave.open(str(path), 'wb') as output:
        output.setparams((channels, 2, rate, 0, 'NONE', 'not compressed'))
        output.writeframes(samples.tobytes())


def unpack_night(identity, profile, path):
    import soundfile as sf

    masters = Path(__file__).with_name('night')
    if profile == 'headphones':
        masters /= profile
    source = masters / (identity + '.flac')
    samples, rate = sf.read(source, dtype='int32')
    if rate != NIGHT_RATE or samples.shape != (NIGHT_RATE * SECONDS, 2):
        raise ValueError(f'Invalid Night master: {source}')
    sf.write(path, samples, rate, subtype='PCM_24')


def write_assets(directory, rate=RATE, seconds=SECONDS, spatial=None, *, night=False):
    """Write procedural test beds or unpack the fixed-format Night masters. `spatial` is a profile ('headphones' or 'speakers'): its beds go to
    atmospheres/<id>.wav. Without it both are written: speakers there and headphones in atmospheres/headphones/."""
    wanted = PROFILES if spatial is None else (spatial,)
    if spatial is not None:
        spatial_profile(spatial)
    directory = Path(directory) / 'atmospheres'
    directory.mkdir(parents=True, exist_ok=True)
    manifest = {'license': 'CC0-1.0', 'source': 'render_atmospheres.py',
                'provenance': 'Original deterministic procedural synthesis; no third-party samples or recorded voices',
                'sample_rate': rate, 'seconds': seconds, 'channels': 2, 'profiles': list(wanted), 'sounds': []}
    if night:
        manifest.update(license='NOASSERTION', source='src/night', provenance=NIGHT_PROVENANCE,
                        sample_rate=NIGHT_RATE, seconds=SECONDS)
    for item in SOUNDS:
        for profile in wanted:
            folder = directory / 'headphones' if spatial is None and profile == 'headphones' else directory
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / (item['id'] + '.wav')
            if night:
                unpack_night(item['id'], profile, path)
            else:
                write_wav(path, render_spatial(item['id'], profile, rate, seconds), rate, 2)
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if profile == wanted[0]:
                manifest['sounds'].append(dict(item, file=path.name, sha256=digest, profile=profile))
            else:
                manifest['sounds'][-1].setdefault('other_profiles', {})[profile] = {
                    'file': str(path.relative_to(directory)), 'sha256': digest}
    (directory / 'provenance.json').write_text(json.dumps(manifest, indent=2) + '\n')
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory')
    parser.add_argument('--spatial', choices=PROFILES, help='write only this profile into atmospheres/ (default: both)')
    parser.add_argument('--procedural', action='store_true', help='render the CC0 reference set instead of Night')
    args = parser.parse_args()
    write_assets(args.directory, spatial=args.spatial, night=not args.procedural)
