#!/usr/bin/env python3
"""Offline scene recognition for 40-second stereo ambience loops. No network or playback."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import onnxruntime as ort
import soundfile as sf
from scipy.signal import resample_poly

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from atmosphere_catalogue import SOUNDS, valid_loop

HASHES = {
    'audio_model.onnx': 'a1c2b43c44f71e0fa841a4b86700886c199bf87699ea45632c4d831bc6c88957',
    'text_model.onnx': '6df7c51f2d78e236a03f2b816e613d538c815639d13644fe7c2124f439da9648',
    'tokenizer.json': 'dc239041d98de27ffc3975473a1a23e3db4c937b23c138c38bbc66588bd247e5',  # SHA-256 of the public tokenizer file. gitleaks:allow
    'yamnet.onnx': '844ee869ca5426d12c6aa1876280c40099487bda74827da1ccbeeaffbe7143dd',
    'yamnet_class_map.csv': 'cdf24d193e196d9e95912a2667051ae203e92a2ba09449218ccb40ef787c6df2',
}
# The same alternatives compete on every clip. Include common confusions.
PROMPTS = {
    'rain-glass': 'steady rain pattering against a window pane',
    'fireplace': 'wood burning and crackling in a fireplace',
    'distant-thunder': 'distant thunder rumbling during a rainstorm',
    'forest-wind': 'wind blowing through trees and rustling leaves',
    'train-carriage': 'riding inside a moving train with rhythmic wheel clacks',
    'cafe-murmur': 'people chatting in a busy cafe with clinking dishes',
    'water': 'water pouring and trickling in a stream',
    'noise': 'continuous static white noise',
    'traffic': 'cars driving on a road',
    'music': 'instrumental music',
}
# A second pass changes the phrasing and starts halfway through the first window.
CHECK_PROMPTS = {
    'rain-glass': 'a rain shower falling on glass',
    'fireplace': 'a quiet campfire popping and hissing',
    'distant-thunder': 'a storm with low rolls of thunder',
    'forest-wind': 'a leafy forest on a breezy day',
    'train-carriage': 'a passenger carriage travelling down a railway',
    'cafe-murmur': 'muffled conversations in a crowded restaurant',
    'water': 'a babbling brook',
    'noise': 'hissing noise from a radio',
    'traffic': 'motor vehicles passing in the street',
    'music': 'a band playing a song',
}
TAGS = {'rain-glass': (283, 284, 285), 'fireplace': (292, 293), 'distant-thunder': (280, 281),
        'forest-wind': (277, 278), 'train-carriage': (322, 323, 326), 'cafe-murmur': (63, 64, 65)}


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def unit(vectors):
    return vectors / np.maximum(np.linalg.norm(vectors, axis=-1, keepdims=True), 1e-12)


def session(path):
    options = ort.SessionOptions()
    options.intra_op_num_threads = 3
    return ort.InferenceSession(str(path), options, providers=['CPUExecutionProvider'])


def load_models(directory, prompts):
    try:
        from tokenizers import Tokenizer
    except ImportError:
        raise SystemExit('Install the optional tokenizers dependency as described in docs/runbooks/audio-review.md')
    for name, expected in HASHES.items():
        path = directory / name
        if not path.is_file() or digest(path) != expected:
            raise SystemExit(f'Missing or unexpected model input: {path}')
    tokenizer = Tokenizer.from_file(str(directory / 'tokenizer.json')).compile()
    text = session(directory / 'text_model.onnx')
    # The text graph has no mask input. Encode separately without padding.
    vectors = []
    for prompt in prompts.values():
        ids = np.array([tokenizer.encode('The sound of ' + prompt + '.').ids], dtype=np.int64)
        vectors.append(text.run(None, {'input_ids': ids})[0][0])
    with (directory / 'yamnet_class_map.csv').open(encoding='utf-8') as stream:
        labels = [row['display_name'] for row in csv.DictReader(stream)]
    return session(directory / 'audio_model.onnx'), unit(np.stack(vectors)), session(directory / 'yamnet.onnx'), labels


def features(waveform):
    """CLAP unfused preprocessing for one exact 10 s crop at 48 kHz."""
    import librosa
    mel = librosa.feature.melspectrogram(y=waveform, sr=48000, n_fft=1024, hop_length=480,
                                         n_mels=64, fmin=50, fmax=14000, pad_mode='reflect')
    return librosa.power_to_db(mel, top_db=None).T.astype(np.float32)[None, None]


def analyze(path, identity, models, prompts, offset):
    if not valid_loop(path):
        raise ValueError(f'Unsupported ambience loop: {path}')
    sha = digest(path)
    samples, rate = sf.read(path)
    if sha != digest(path):
        raise ValueError(f'Audio changed during analysis: {path}')
    mono = samples.mean(axis=1)
    mono -= mono.mean()
    rms = np.std(mono)
    if rms < 1e-6:
        raise ValueError(f'No usable mono signal: {path}')
    mono *= min(.05 / rms, .99 / np.abs(mono).max())
    audio, text, yamnet, labels = models
    waveform = resample_poly(mono, 48000, rate, padtype='wrap')
    windows = np.split(np.roll(waveform, -offset * 48000), 4)
    embedding = np.vstack([audio.run(None, {'input_features': features(x)})[0] for x in windows])
    similarity = unit(embedding) @ text.T
    names = list(prompts)
    winners = [names[i] for i in similarity.argmax(axis=1)]
    waveform = resample_poly(mono, 16000, rate).astype(np.float32)
    scores = yamnet.run(['output_0'], {'waveform': waveform})[0]
    mean = scores.mean(axis=0)
    return {'sha256': sha, 'clap_windows': winners, 'matching_windows': winners.count(identity),
            'clap_mean_cosine': dict(zip(names, similarity.mean(axis=0).tolist())),
            'yamnet_top': {labels[i]: float(mean[i]) for i in np.argsort(-mean)[:5]},
            'yamnet_scene_tags': {labels[i]: float(mean[i]) for i in TAGS[identity]}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('models', type=Path)
    parser.add_argument('directories', nargs='+', type=Path)
    parser.add_argument('--cross-check', action='store_true',
                        help='Use alternate descriptions and shift CLAP windows by five seconds')
    args = parser.parse_args()
    prompts = CHECK_PROMPTS if args.cross_check else PROMPTS
    offset = 5 if args.cross_check else 0
    models = load_models(args.models, prompts)
    results = {}
    for folder in args.directories:
        results[str(folder)] = {item['id']: analyze(folder / (item['id'] + '.wav'), item['id'], models, prompts, offset)
                                for item in SOUNDS}
    print(json.dumps({'models': HASHES, 'prompts': prompts, 'offset_seconds': offset, 'results': results}, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
