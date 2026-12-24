"""Read-only comparison on a registered native project. No shadow edits."""
import argparse
import json
from pathlib import Path

from evaluate import authoring, classify, observe


def review(pack, brief_path):
    _, scene = authoring.documents.open_scene(pack)
    brief = authoring.read_brief(brief_path, [scene.width, scene.height])
    results = {}
    for track in brief['tracks']:
        if track['kind'] not in ('rain', 'flow', 'embers', 'bubbles'):
            results[track['id']] = dict(unsupported=True)
            continue
        results[track['id']] = classify(observe(scene, track))
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('painting', type=Path)
    parser.add_argument('brief', type=Path)
    args = parser.parse_args()
    print(json.dumps(review(args.painting, args.brief), indent=2, allow_nan=False))
