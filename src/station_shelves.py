"""What New station offers to start from: a few library choices on each shelf, read from Jellyfin. No GTK.

Shelves (docs/plans/listening-room-station-starts.md): the listener's own playlists, the mixes AudioMuse saved to the
library, what was played lately (and the artists given "More like this"), a genre and an artist. A shelf is
{'state', 'choices', 'more', 'note'}: `state` is 'ready', 'empty' (nothing to offer, said why), 'setup' (Jellyfin is
not connected, said where to connect it) or 'failed' (said in words); `choices` are at most SHOWN choices
{'title', 'detail', 'source', 'art'}, where `source` is the library reference a station starts from and `art` the
item whose picture stands for it; `more` holds further choices for "Show others". Every request reads and can be
cancelled; nothing is sent to AudioMuse (its mixes are Jellyfin playlists).
"""
import concurrent.futures
import re

import online_services
import play_history

SHOWN = 8
HISTORY_SHOWN = 6
PLAYABLE_CHECKS = 16          # playlists checked for a music track before the shelf shows
CHECKS_AT_ONCE = 8
# AudioMuse-AI 0.8.8 names the Jellyfin playlists it makes "<name>_automatic", "<name>_automatic (N)" when a
# clustering result is split, and "<name>_instant" when made from its own UI or chat.
AUDIOMUSE_NAME = re.compile(r'^(?P<name>.*\S)_(?:automatic(?: \((?P<chunk>\d+)\))?|instant)$')

SETUP = {
    'history': 'Connect Jellyfin in Preferences › Connections, and the music you play from your library comes back here.',
    'playlists': 'Connect Jellyfin in Preferences › Connections, and your own playlists appear here to start from.',
    'mixes': 'Connect Jellyfin in Preferences › Connections to see the mixes AudioMuse saved to your library.',
    'genres': 'Connect Jellyfin in Preferences › Connections to start from a genre of your library.',
    'artists': 'Connect Jellyfin in Preferences › Connections to start from an artist of your library.',
}
EMPTY = {
    'history': 'Nothing from your library has played here yet. Play an album or a track, and it comes back here.',
    'history_unmatched': 'Nothing you played lately is in your Jellyfin library now.',
    'playlists': 'There are no playlists of your own in the library yet.',
    'mixes': 'There are no AudioMuse mixes in the library yet. AudioMuse saves them to Jellyfin when it makes them.',
    'genres': 'The library has no genres with music in them yet.',
    'artists': 'The library has no artists with music yet.',
}
FAILED = {
    'history': 'Could not look up what you played in Jellyfin. %s',
    'playlists': 'Could not load your playlists from Jellyfin. %s',
    'mixes': 'Could not load the AudioMuse mixes from Jellyfin. %s',
    'genres': 'Could not load the genres from Jellyfin. %s',
    'artists': 'Could not load the artists from Jellyfin. %s',
}


def mix_name(name):
    """The listener-facing name of an AudioMuse playlist ("Chill Evening (2)"), or None for the listener's own."""
    found = AUDIOMUSE_NAME.match(name or '')
    if not found:
        return None
    return found.group('name') + (' (%s)' % found.group('chunk') if found.group('chunk') else '')


def connected():
    """Whether Jellyfin is connected with an account: a config read, never on the GTK thread."""
    try:
        jellyfin = online_services.config()['jellyfin']
    except (KeyError, OSError, ValueError):
        return False
    return bool(jellyfin.get('endpoint') and jellyfin.get('user_id'))


def shelf(choices, empty, shown=SHOWN):
    choices = list(choices)
    if not choices:
        return {'state': 'empty', 'choices': [], 'more': [], 'note': empty}
    return {'state': 'ready', 'choices': choices[:shown], 'more': choices[shown:], 'note': None}


def failed(key, error):
    return {'state': 'failed', 'choices': [], 'more': [], 'note': FAILED[key] % (str(error) or 'Try again later.')}


def setup(key):
    return {'state': 'setup', 'choices': [], 'more': [], 'note': SETUP[key]}


def choice(reference, title, detail):
    source = {key: reference[key] for key in ('provider', 'id', 'type', 'name', 'artist', 'album') if reference.get(key)}
    source['name'] = title
    return {'title': title, 'detail': detail, 'source': source, 'art': reference.get('image_id') or reference.get('id')}


def playlists(cancel):
    """{'playlists', 'mixes'} from one listing; a playlist with no music track is not offered."""
    if not connected():
        return {'playlists': setup('playlists'), 'mixes': setup('mixes')}
    try:
        found = online_services.jellyfin_playlists(cancel_event=cancel)
        own = [item for item in found if not mix_name(item.get('name'))]
        mixes = [item for item in found if mix_name(item.get('name'))]
        # The first of each are checked together, not one after another; the unchecked rest is offered by "Show
        # others", and starting one without music is refused in words.
        heads = {'playlists': own[:PLAYABLE_CHECKS], 'mixes': mixes[:PLAYABLE_CHECKS]}
        with concurrent.futures.ThreadPoolExecutor(max_workers=CHECKS_AT_ONCE, thread_name_prefix='shelf-check') as pool:
            answers = {key: [pool.submit(online_services.jellyfin_playable, item, cancel_event=cancel) for item in head]
                       for key, head in heads.items()}
            kept = {key: [item for item, answer in zip(heads[key], answers[key]) if answer.result()] + items[len(heads[key]):]
                    for key, items in (('playlists', own), ('mixes', mixes))}
    except (OSError, ValueError) as error:
        if cancel.is_set():
            raise
        return {'playlists': failed('playlists', error), 'mixes': failed('mixes', error)}
    return {'playlists': shelf([choice(item, item['name'], 'Your mix of tracks') for item in kept['playlists']],
                               EMPTY['playlists']),
            'mixes': shelf([choice(item, mix_name(item['name']), 'Made by AudioMuse') for item in kept['mixes']],
                           EMPTY['mixes'])}


def names(cancel):
    """{'genres', 'artists'}, the ones with the most music first."""
    if not connected():
        return {'genres': setup('genres'), 'artists': setup('artists')}
    shelves = {}
    for key, kind in (('genres', 'MusicGenre'), ('artists', 'MusicArtist')):
        try:
            found = online_services.jellyfin_names(kind, cancel_event=cancel)
        except (OSError, ValueError) as error:
            if cancel.is_set():
                raise
            shelves[key] = failed(key, error)
            continue
        shelves[key] = shelf([choice(item, item['name'], count(item)) for item in found], EMPTY[key])
    return shelves


def count(item):
    songs = item.get('songs')
    return '%d track%s' % (songs, '' if songs == 1 else 's') if songs else 'Instant Mix'


def history(seeds, cancel):
    """{'history'}: starts from what was played (matched to library tracks by name and artist and confirmed by the
    play's private item key, so a same-named track re-added under another id is never taken for it), their artists,
    and the artists given "More like this"."""
    if not connected():
        return {'history': setup('history')}
    plays = [play for play in (seeds or {}).get('plays') or [] if isinstance(play, dict)]
    liked = [name for name in (seeds or {}).get('liked_artists') or [] if isinstance(name, str)]
    if not plays and not liked:
        return {'history': shelf([], EMPTY['history'])}
    tracks, artists, seen = [], [], set()
    try:
        for play in plays[:12]:
            if len(tracks) >= 4:
                break
            for found in online_services.jellyfin_tracks_named(play['name'], cancel_event=cancel):
                if key_of(found) == play.get('item'):
                    tracks.append(found)
                    break
        for track in tracks:
            for identity, name in track.get('artist_ids') or []:
                if identity not in seen and len(artists) < 2:
                    seen.add(identity)
                    artists.append(({'provider': 'jellyfin', 'id': identity, 'type': 'MusicArtist', 'name': name,
                                     'image_id': identity}, 'Heard lately'))
        for name in liked[:3]:
            found = online_services.jellyfin_artist_named(name, cancel_event=cancel)
            if found and found['id'] not in seen:
                seen.add(found['id'])
                artists.insert(0, (found, 'You asked for more like this'))
    except (OSError, ValueError) as error:
        if cancel.is_set():
            raise
        return {'history': failed('history', error)}
    choices = [choice(track, track['name'], track.get('artist') or 'A track you heard') for track in tracks]
    choices += [choice(reference, reference['name'], why) for reference, why in artists if reference.get('name')]
    return {'history': shelf(choices, EMPTY['history_unmatched'] if plays else EMPTY['history'], HISTORY_SHOWN)}


def key_of(reference):
    """The private item key play_history keeps for a play of this library item."""
    return play_history.describe({'reference': {'provider': 'jellyfin', 'id': reference.get('id')}}, True)['item']
