"""Read-only local critic for a native loop. No inference in the player."""
import argparse
import json
from pathlib import Path
import numpy as np

from signal_features import HERE, KINDS, authoring, extract, observe
import author_critic
import pixel_documents

MODEL = HERE / 'model.json'
SCHEMA = 'lr-t08.critic.v1'


def predict(model, x):
    if model['schema'] != SCHEMA or model['kinds'] != list(KINDS):
        raise ValueError('Different model or material vocabulary')
    mu, sigma, w, b, v, bias = [np.asarray(model[k], dtype=float)
                                for k in ('mean', 'scale', 'input', 'hidden', 'output', 'bias')]
    if (np.any(sigma <= 0) or not 0 < model['threshold'] < 1
            or np.shape(x)[-1] != len(mu)):
        raise ValueError('Invalid critic parameters')
    z = np.clip((x-mu)/sigma, -5, 5)
    logits = np.tanh(z @ w + b) @ v + bias
    if not np.isfinite(logits).all():
        raise ValueError('Invalid critic score')
    return 1/(1+np.exp(-np.clip(logits, -50, 50)))


def inspect(pack, brief_path, model_path=MODEL):
    """Report separate technical requirements and optional local measurements."""
    model = authoring.read_json(model_path)
    _, scene = pixel_documents.open_scene(pack)
    brief = authoring.read_brief(brief_path, [scene.width, scene.height])
    audit = author_critic.evaluate(scene, brief, audit=True)
    scores = {}
    if audit['metrics']:
        for track in brief['tracks']:
            name = track['id']
            if track['kind'] not in KINDS or audit['metrics']['tracks'][name]['hidden']:
                scores[name] = dict(unsupported=True)
                continue
            card, features = extract(observe(scene, track))
            score = float(predict(model, features))
            scores[name] = dict(score=score, below_threshold=score < model['threshold'], measurements=card)
    return dict(shadow=True, technical_pass=audit['passed'], failures=audit['failures'],
                threshold=model['threshold'], tracks=scores)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('painting', type=Path)
    parser.add_argument('brief', type=Path)
    args = parser.parse_args()
    print(json.dumps(inspect(args.painting, args.brief), indent=2))
