#!/usr/bin/env python3
"""Check all shipped stereo beds. Prints JSON and exits nonzero for failed checks."""
import argparse
import json
from pathlib import Path
import sys

import numpy as np
import soundfile as sf

import atmosphere_catalogue
import audio_review
import render_atmospheres as beds


def texture(x, rate):
    """Measure worst ear, including windows crossing the loop join."""
    # Round each boundary independently for rates such as 32001 Hz.
    edges = np.rint(np.arange(round(len(x) * 100 / rate) + 1) * rate / 100).astype(int)
    energy = np.add.reduceat(np.square(x), edges[:-1], axis=0) / np.diff(edges)[:, None]
    pairs = (energy + np.roll(energy, -1, axis=0)) / 2
    local = np.lib.stride_tricks.sliding_window_view(np.pad(energy, ((49, 50), (0, 0)), 'wrap'), 100, axis=0)
    contrast = 10 * np.log10((pairs + 1e-12) / (np.median(local, axis=-1) + 1e-12))
    frame, ear = np.unravel_index(contrast.argmax(), contrast.shape)
    mono = np.square(x.mean(axis=1)).mean()
    return {'ac_rms_dbfs': [audio_review.db(value) for value in x.std(axis=0)],
            'burst_db': float(contrast[frame, ear]), 'burst_seconds': float(edges[frame] / rate),
            'near_ceiling_ppm': float(1e6 * np.mean(np.abs(x) >= beds.PEAK_CEILING * .98)),
            'mono_change_db': float(10 * np.log10((mono + 1e-12) / (energy.mean() + 1e-12)))}


def check(path, local=False):
    before = audio_review.identity(path)
    if not atmosphere_catalogue.valid_loop(path):
        raise ValueError(f'Expected a complete 40-second stereo PCM WAV at {path}')
    report = audio_review.measure(path)
    if not local and report['sample_rate_hz'] != atmosphere_catalogue.NIGHT_RATE:
        raise ValueError(f'Expected a {atmosphere_catalogue.NIGHT_RATE} Hz packaged bed at {path}')
    x, rate = sf.read(path)
    if audio_review.identity(path) != before:
        raise ValueError(f'Input changed during review of {path}')
    report.update(texture(x, rate))
    report['failures'] = failures(report)
    return report


def failures(report):
    checks = {
        'signal': all(level is not None and level > -60 for level in report['ac_rms_dbfs']),
        'headroom': report['true_peak_dbtp'] is not None and report['true_peak_dbtp'] <= -1,
        'mono': report['mono_change_db'] >= -4,
        'seam': all((c[key] or 0) < 6 for c in report['channel_metrics']
                    for key in ('seam_step_over_interior_rms', 'seam_curvature_over_interior_rms')),
        'burst': report['burst_db'] <= 16,
        'limiting': report['near_ceiling_ppm'] <= 100,
    }
    return [key for key, passed in checks.items() if not passed]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, help='Rendered atmospheres directory including headphones/')
    parser.add_argument('--local', action='store_true', help='Check one local WAV or a folder of six replacements')
    args = parser.parse_args()
    folders = ('',) if args.local else ('', 'headphones/')
    try:
        if args.local and args.directory.is_file():
            reports = {args.directory.stem: check(args.directory, local=True)}
        else:
            reports = {folder + item['id']: check(args.directory / folder / (item['id'] + '.wav'), args.local)
                       for folder in folders for item in beds.SOUNDS}
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(reports, indent=2, allow_nan=False))
    return int(any(r['failures'] for r in reports.values()))


if __name__ == '__main__':
    sys.exit(main())
