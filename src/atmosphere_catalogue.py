"""Original, offline procedural sound beds packaged with Listening Room.

These are synthesized textures, never recordings of people or licensed samples.
"""
import os
from pathlib import Path

SOUNDS = (
    {'id': 'rain-glass', 'name': 'Rain on glass', 'outdoor': True,
     'description': 'Dense small droplets on sheltered glass, with a few larger drops and runnels over a soft wash.'},
    {'id': 'fireplace', 'name': 'Fireplace', 'outdoor': False,
     'description': 'A low warm roar with irregular crackles and pops, and an occasional hiss.'},
    {'id': 'distant-thunder', 'name': 'Distant thunder', 'outdoor': True,
     'description': 'Low, slow rumbles that roll and fade at irregular intervals over light rain.'},
    {'id': 'forest-wind', 'name': 'Forest wind', 'outdoor': True,
     'description': 'Slow gusts with leaf rustle that rises and falls with them; no bird calls or voices.'},
    {'id': 'train-carriage', 'name': 'Train carriage', 'outdoor': False,
     'description': 'A low carriage rumble with a gentle sway and rail-joint clacks in pairs.'},
    {'id': 'cafe-murmur', 'name': 'Café · nonverbal murmur', 'outdoor': False,
     'description': 'Synthetic, unintelligible babble with soft cup clinks and the odd chair movement; no recorded voices.'},
)


def asset_directory():
    return Path(os.environ.get('LISTENING_HUB_ASSETS', Path(__file__).parent / 'assets')) / 'atmospheres'


def presets():
    return [dict(item, kind='local', source_id=item['id'],
                 url=str(asset_directory() / (item['id'] + '.wav')),
                 available=(asset_directory() / (item['id'] + '.wav')).is_file(),
                 license='CC0-1.0', provenance='Original procedural synthesis; no sampled recordings')
            for item in SOUNDS]


def scores():
    """Every built-in room's own generative score (room_score.py), made on first use.

    Listed without rendering: `url` is where the score will be cached."""
    import room_catalogue
    import room_score
    items = room_score.presets([(recipe['id'], recipe['name']) for recipe in room_catalogue.RECIPES])
    return [dict(item, url=str(room_score.path_for(item['id'].removeprefix(room_score.SOURCE_PREFIX)))) for item in items]


def _room_name(room_id):
    """A room's name for its score: a built-in or local room's own, else its id in words."""
    import room_catalogue
    recipe = next((r for r in room_catalogue.RECIPES if r['id'] == room_id), None)
    if recipe:
        return recipe['name']
    try:
        import scene_import
        local = next((r for r in scene_import.local_rooms() if r.get('id') == room_id), None)
        if local and local.get('name'):
            return local['name']
    except Exception:   # noqa: BLE001 - a name is cosmetic; never fail a score for it
        pass
    words = room_id.removeprefix('local-').removeprefix('scene-').replace('-', ' ').strip()
    return words[:1].upper() + words[1:] if words else 'This room'


def find(identity):
    """A preset or room score by id, without rendering anything. Any room has a score."""
    item = next((item for item in presets() if item['id'] == identity), None)
    if item is None and isinstance(identity, str) and identity.startswith('score-'):
        import room_score
        try:
            room = room_score.room_identity(identity.removeprefix('score-'))
        except ValueError:
            return None
        item = dict(room_score.presets([(room, _room_name(room))])[0], url=str(room_score.path_for(room)))
    return item


def source(identity, cancel_event=None):
    if isinstance(identity, str) and identity.startswith('score-'):
        import room_score
        item = find(identity)
        if item is None:
            raise ValueError('Choose a room for its score')
        return dict(item, url=str(room_score.ensure(identity.removeprefix('score-'), cancel_event)))
    item = next((item for item in presets() if item['id'] == identity), None)
    if item is None:
        raise ValueError('Choose an atmosphere from the offline collection')
    if not item['available']:
        raise ValueError('This offline atmosphere is unavailable; reinstall Listening Room')
    return item
