"""Bounded, local artifact measurements for listening-room ambience reviews."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import tempfile

import numpy as np
import soundfile as sf


FORMATS = {"WAV": "wav", "WAVEX": "wav", "RF64": "wav", "FLAC": "flac", "OGG": "ogg", "MPEG": "mp3", "MP3": "mp3"}
MAX_SECONDS = 600
BLOCK_FRAMES = 65536


def identity(path):
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Not a local regular file: {path.name}")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def db(value):
    return 20 * math.log10(float(value)) if value > 0 else None


def finite_number(value):
    number = float(value)
    return number if math.isfinite(number) else None


def loudness(path, demuxer):
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-loglevel", "info",
               "-protocol_whitelist", "file", "-f", demuxer, "-i", str(path),
               "-map", "0:a:0", "-vn", "-sn", "-dn", "-af", "loudnorm=print_format=json",
               "-f", "null", "-"]
    result = subprocess.run(command, capture_output=True, text=True, timeout=120, check=True)
    values = json.loads(result.stderr[result.stderr.rfind("{"):result.stderr.rfind("}") + 1])
    return {"integrated_lufs": finite_number(values["input_i"]),
            "true_peak_dbtp": finite_number(values["input_tp"]),
            "loudness_range_lu": finite_number(values["input_lra"])}


def measure(path):
    path = Path(path).resolve(strict=True)
    before = identity(path)
    with sf.SoundFile(path) as source:
        frames, rate, channels = source.frames, source.samplerate, source.channels
        if (source.format not in FORMATS or source.format in ("MPEG", "MP3") and source.subtype != "MPEG_LAYER_III"
                or not 1 <= channels <= 2 or not 8000 <= rate <= 192000):
            raise ValueError("Expected mono/stereo WAV, FLAC, Ogg or MP3 audio at 8–192 kHz")
        if not 3 <= frames <= MAX_SECONDS * rate:
            raise ValueError(f"Expected 3 frames to {MAX_SECONDS} seconds of audio")
        demuxer = FORMATS[source.format]
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        edge_count = min(rate // 10, frames)
        first = source.read(edge_count, dtype="float64", always_2d=True)
        source.seek(frames - edge_count)
        last = source.read(edge_count, dtype="float64", always_2d=True)
        source.seek(0)
        squared = np.zeros(channels)
        peak = np.zeros(channels)
        diff_squared = np.zeros(channels)
        curvature_squared = np.zeros(channels)
        previous = np.empty((0, channels))
        count = 0
        for block in source.blocks(blocksize=BLOCK_FRAMES, dtype="float64", always_2d=True):
            if not np.isfinite(block).all():
                raise ValueError("Non-finite samples in input")
            squared += np.square(block).sum(axis=0)
            peak = np.maximum(peak, np.abs(block).max(axis=0))
            joined = np.concatenate((previous, block))
            diff_squared += np.square(np.diff(joined, axis=0)[max(len(previous) - 1, 0):]).sum(axis=0)
            curvature_squared += np.square(np.diff(joined, n=2, axis=0)).sum(axis=0)
            previous = joined[-2:]
            count += len(block)
        if count != frames:
            raise ValueError("Decoded frame count changed")
    if identity(path) != before:
        raise ValueError("Input changed during measurement")
    level = loudness(path, demuxer)
    if identity(path) != before:
        raise ValueError("Input changed during loudness measurement")
    if frames < 0.4 * rate or not np.any(peak):
        level["integrated_lufs"] = None
    if frames < 3 * rate:
        level["loudness_range_lu"] = None
    seam = np.concatenate((last[-2:], first[:2]))
    step = np.abs(seam[2] - seam[1])
    curvature = np.abs(np.diff(seam, n=2, axis=0)).max(axis=0)
    diff_rms = np.sqrt(diff_squared / (frames - 1))
    curvature_rms = np.sqrt(curvature_squared / (frames - 2))
    first_rms = np.sqrt(np.square(first).mean(axis=0))
    last_rms = np.sqrt(np.square(last).mean(axis=0))
    per_channel = []
    for index in range(channels):
        per_channel.append({
            "rms_dbfs": db(np.sqrt(squared[index] / frames)),
            "peak_dbfs": db(peak[index]),
            "seam_step_dbfs": db(step[index]),
            "seam_step_over_interior_rms": float(step[index] / diff_rms[index]) if diff_rms[index] else None,
            "seam_curvature_dbfs": db(curvature[index]),
            "seam_curvature_over_interior_rms": float(curvature[index] / curvature_rms[index]) if curvature_rms[index] else None,
            "first_edge_rms_dbfs": db(first_rms[index]),
            "last_edge_rms_dbfs": db(last_rms[index]),
        })
    return {"filename": path.name, "sha256": digest, "frames": frames, "sample_rate_hz": rate,
            "channels": channels, "duration_seconds": frames / rate,
            "rms_dbfs": db(np.sqrt(squared.sum() / (frames * channels))), "peak_dbfs": db(peak.max()),
            **level, "edge_window_seconds": edge_count / rate, "channel_metrics": per_channel}


def compare(reference, candidates):
    baseline = measure(reference)
    output = []
    for path in candidates:
        candidate = measure(path)
        delta = {}
        for field in ("duration_seconds", "integrated_lufs", "true_peak_dbtp", "rms_dbfs", "peak_dbfs"):
            left, right = candidate[field], baseline[field]
            delta[field] = left - right if left is not None and right is not None else None
        output.append({"artifact": candidate, "difference_from_reference": delta})
    version = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, check=True, timeout=10)
    return {"schema_version": 1, "reference": baseline, "candidates": output,
            "measurement_tools": {"ffmpeg": version.stdout.splitlines()[0], "soundfile": sf.__version__},
            "listening_review": "pending"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidates", nargs="+", type=Path)
    parser.add_argument("--out", required=True, type=Path, help="New JSON report file (must not exist)")
    args = parser.parse_args(argv)
    if args.out.exists():
        parser.error("Output already exists")
    report = compare(args.reference, args.candidates)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.out.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(report, stream, indent=2, allow_nan=False)
            stream.write("\n")
        os.link(temporary, args.out)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return 0
