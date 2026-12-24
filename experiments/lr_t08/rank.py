"""Frozen ranking policy, independent of the oracle and technical veto."""
import numpy as np


def rules(card, obs):
    """A deterministic brief-aware baseline in addition to the incumbent pass/fail check."""
    target = obs['track']
    if card['cycles'] != target['cycles'] or card['forward'] <= 0:
        return 0.
    chase = target['kind'].startswith('chase')
    base = np.percentile(obs['base'], 10 if chase else 50, axis=0)
    expected = np.abs(target['color']-base)*target['opacity']*(.44 if chase else 1)
    actual = np.ptp(obs['rgb'], axis=0).mean(axis=0)
    error = np.linalg.norm(actual-expected)/max(8, np.linalg.norm(expected))
    spatial = np.mean([card[k] for k in ('forward', 'consistency', 'continuity', 'coverage')])
    return max(0., float(spatial - .65*error - .35*max(0., .6-card['smoothness'])))


def choose(scores, threshold):
    best = max(sorted(scores), key=scores.get)
    return best if scores[best] >= threshold else 'pass'


def rank(options, model_threshold, graph_threshold):
    # No incoming flag, ground truth, audit result or intervention label here.
    thresholds = {'Rules': .78, 'Vision': model_threshold, 'Graph': graph_threshold}
    return {name: choose({k: row[name] for k, row in options.items()}, cut)
            for name, cut in thresholds.items()}
