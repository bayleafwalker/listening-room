"""Stations that cross the network: the vocabulary the MCP service composes and the desktop accepts.

A station composed on the service, or received by the desktop over its link or a Play here link, uses only:

* `library` with a Jellyfin reference;
* `youtube-video` with a youtube.com or youtu.be link, or `twitch-channel` with a twitch.tv link.

Nothing else passes: no other stream URL, no resolver flag of the sender's choosing, no presenter clips (their
`audio` names a local file) and no presenter settings. The service and the desktop run this same code, and the
desktop also refuses any link to this machine or a private network (`non_public`). GTK-free.
"""
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import urllib.parse

import station_engine

LINK_HOSTS = {'youtube-video': ('youtube.com', 'youtu.be'), 'twitch-channel': ('twitch.tv',)}
HOSTNAME = re.compile(r'[a-z0-9.-]+')
NAMES = {'youtube-video': 'YouTube audio', 'twitch-channel': 'Twitch channel'}


def host(value):
    try:
        return (urllib.parse.urlsplit(str(value)).hostname or '').lower()
    except ValueError:
        return ''


def non_public(value):
    """True when the link's host is this machine or a private network: localhost, loopback,
    private, link-local, unspecified or `.local` names, including odd numeric spellings."""
    name = host(value).strip('[]').rstrip('.')
    if not name:
        return True
    if name == 'localhost' or name.endswith(('.localhost', '.local', '.internal', '.lan', '.home.arpa')):
        return True
    if '.' not in name and ':' not in name and not name.isdigit() and not name.startswith('0x'):
        return True   # a bare machine name such as `intranet`
    address = None
    try:
        address = ipaddress.ip_address(name.split('%', 1)[0])
    except ValueError:
        try:
            address = ipaddress.ip_address(socket.inet_aton(name))
        except (OSError, ValueError):
            return False
    if getattr(address, 'ipv4_mapped', None):
        address = address.ipv4_mapped
    return not address.is_global


# ---------------------------------------------------------------------------------- what a pasted link answers with

AUDIO_TYPES = ('audio/', 'application/ogg', 'application/vnd.apple.mpegurl', 'application/x-mpegurl',
               'application/pls+xml', 'application/x-scpls')


def audio_type(content_type):
    """True when a Content-Type names sound or a playlist of it."""
    return str(content_type or '').split(';', 1)[0].strip().lower().startswith(AUDIO_TYPES)


def unclassified(preview):
    """True for a previewed link whose address says nothing about what it is (no file extension, not YouTube or
    Twitch): only its server can say whether it is a stream."""
    preview = preview if isinstance(preview, dict) else {}
    return bool(preview.get('kind') == 'browser' and preview.get('url')
                and not host(preview['url']).endswith(('youtube.com', 'youtu.be', 'twitch.tv')))


def stream_preview(preview):
    """The preview of a link whose server answered with audio: it plays, like a stream with an extension."""
    return dict(preview, kind='stream', original=preview.get('url'), actions=['music', 'atmosphere', 'original'])


def stream_answer(url, timeout=6):
    """Ask the link's server what it serves, reading the answer's headers only: {'audio': bool, 'type': text}.
    For a link without a file extension, which the address alone cannot classify. A redirect is followed only to
    another HTTP(S) address, and never from a public host to a private one. Raises OSError when the server cannot
    be asked. Starts nothing."""
    import http.client
    import urllib.error
    import urllib.request
    private_start = non_public(url)

    class Careful(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, request, fp, code, message, headers, new_url):
            if urllib.parse.urlsplit(new_url).scheme not in ('http', 'https') or (non_public(new_url) and not private_start):
                return None
            return super().redirect_request(request, fp, code, message, headers, new_url)

    request = urllib.request.Request(url, headers={'User-Agent': 'ListeningRoom', 'Icy-MetaData': '1', 'Accept': '*/*'})
    try:
        with urllib.request.build_opener(Careful()).open(request, timeout=timeout) as response:
            kind = response.headers.get('Content-Type') or ''
            icy = any(name.lower().startswith('icy-') for name in response.headers.keys())
    except http.client.BadStatusLine as error:
        if str(error).strip('\'" ').startswith('ICY 200'):     # an old Shoutcast server: a stream, in its own words
            return {'audio': True, 'type': 'audio/mpeg'}
        raise OSError('the server did not answer in HTTP') from None
    except urllib.error.HTTPError as error:
        error.close()
        raise OSError('the server answered %s' % error.code) from None
    except (ValueError, http.client.HTTPException) as error:
        raise OSError(str(error) or 'the server could not be asked') from None
    kind = kind.split(';', 1)[0].strip().lower()
    return {'audio': audio_type(kind) or (icy and not kind.startswith(('text/', 'video/'))), 'type': kind}


def _link(source_id, url):
    """True for an https link on the source's own host (youtube.com, youtu.be, twitch.tv), never a private one.
    Parsers disagree about backslashes, spaces, control characters, userinfo and odd host names, so none pass."""
    if not isinstance(url, str) or '\\' in url or any(c.isspace() or not c.isprintable() for c in url):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port if parts else None
    except ValueError:
        return False
    name = host(url)
    return bool(parts.scheme == 'https' and port is None and '@' not in parts.netloc and HOSTNAME.fullmatch(name)
                and not non_public(url) and any(name == h or name.endswith('.' + h) for h in LINK_HOSTS[source_id]))


def source(value):
    """A source the service composes, rebuilt from the allowed fields; ValueError otherwise."""
    if not isinstance(value, dict):
        raise ValueError('each source is an object with a source_id')
    source_id = value.get('source_id')
    if source_id == 'library':
        if not isinstance(value.get('reference'), dict) or value.get('url'):
            raise ValueError('a library source needs a Jellyfin reference (from search_library)')
        return {'source_id': 'library', 'reference': value['reference']}
    if source_id not in LINK_HOSTS:
        raise ValueError('source_id is library, youtube-video or twitch-channel')
    if not _link(source_id, value.get('url')):
        raise ValueError('a %s source needs an https %s link' % (source_id, LINK_HOSTS[source_id][0]))
    label = value.get('name') if isinstance(value.get('name'), str) and value.get('name').strip() else NAMES[source_id]
    result = {'source_id': source_id, 'id': source_id, 'url': value['url'], 'name': label}
    if source_id == 'youtube-video' and isinstance(value.get('artist'), str) and value['artist'].strip():
        result['artist'] = value['artist']
    return result


def generation(sources, current=None):
    """How a station from the service plays: several tracks (library tracks, albums and playlists, YouTube videos)
    one after another, in the order given. Anything else as before (`current`, a collection by default)."""
    if current in (None, 'collection') and isinstance(sources, list) and len(sources) > 1 \
            and all(station_engine.track(source) for source in sources):
        return {'kind': 'sequence'}
    return {'kind': current or 'collection'}


def ordered(station):
    """A normalized station of several tracks saved before stations could play in order, made to."""
    return dict(station, generation=generation(station['sources'], station['generation']['kind']))


def station(identity, name, sources, presenter=None, end_policy=None):
    """A normalized station built only from an id, a name, allowed sources and, when given, the presenter setting
    ({enabled, budget: {every_tracks, max_seconds}}) and the end policy (stop or repeat)."""
    if not isinstance(sources, list) or not sources:
        raise ValueError('choose one or more sources')
    value = {'id': identity, 'name': name, 'sources': [source(s) for s in sources]}
    value['generation'] = generation(value['sources'])
    if presenter is not None:
        if (not isinstance(presenter, dict) or set(presenter) - {'enabled', 'budget'}
                or not isinstance(presenter.get('budget') or {}, dict)):
            raise ValueError('presenter is {enabled, budget: {every_tracks, max_seconds}}')
        value['presenter'] = presenter
    if end_policy is not None:
        value['end_policy'] = end_policy
    return station_engine.normalize(value)


# ------------------------------------------------------------------------------------------------ the desktop side

STATION_KEYS = {'id', 'name', 'sources', 'fallbacks', 'preferences', 'end_policy', 'arc', 'generation', 'presenter',
                'speech'}
SOURCE_KEYS = {'source_id', 'id', 'name', 'artist', 'reference', 'url', 'kind'}


def catalogue_ids():
    path = os.environ.get('LISTENING_HUB_CATALOG') or str(Path(__file__).with_name('catalogue.json'))
    try:
        values = json.loads(Path(path).read_text()).get('sources', [])
    except (OSError, ValueError, AttributeError):
        return set()
    return {value['id'] for value in values if isinstance(value, dict) and isinstance(value.get('id'), str)}


def _accepted(value, catalogue):
    """One source of a received station, checked as it came: anything outside the vocabulary refuses it."""
    if not isinstance(value, dict) or set(value) - SOURCE_KEYS:
        raise ValueError('a station source carries fields this desktop does not accept')
    source_id = value.get('source_id') or value.get('id')
    if source_id == 'library' or ('reference' in value and value.get('source_id') in (None, 'library')):
        if not isinstance(value.get('reference'), dict) or 'url' in value:
            raise ValueError('a library source has a Jellyfin reference and no url')
        return
    if 'reference' in value:
        raise ValueError('only a library source has a reference')
    if source_id in LINK_HOSTS:
        if not _link(source_id, value.get('url')):
            raise ValueError('a %s source must be an https link on its own host' % source_id)
        return
    if source_id in catalogue and 'url' not in value and value.get('id', source_id) == source_id:
        return
    raise ValueError('a station source must be from the library, the built-in catalogue, YouTube or Twitch')


def received(definition):
    """A station definition from the service (link or Play here), checked whole on this machine before anything
    happens: library sources, built-in catalogue ids or https YouTube/Twitch links, in sources and fallbacks, and no
    presenter clips. Anything else refuses the whole definition (ValueError)."""
    if not isinstance(definition, dict) or set(definition) - STATION_KEYS:
        raise ValueError('a station carries fields this desktop does not accept')
    preferences = definition.get('preferences') or {}
    if not isinstance(preferences, dict) or 'presenter_clips' in preferences:
        raise ValueError('a station from the service carries no presenter clips')
    sources, fallbacks = definition.get('sources'), definition.get('fallbacks') or []
    if not isinstance(sources, list) or not sources or not isinstance(fallbacks, list):
        raise ValueError('a station needs sources')
    catalogue = catalogue_ids()
    for value in sources + fallbacks:
        _accepted(value, catalogue)
    return ordered(station_engine.normalize(definition))
