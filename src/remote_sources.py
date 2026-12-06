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
import socket
import urllib.parse

import station_engine

LINK_HOSTS = {'youtube-video': ('youtube.com', 'youtu.be'), 'twitch-channel': ('twitch.tv',)}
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


def _link(source_id, url):
    """True for an https link on the source's own host (youtube.com, youtu.be, twitch.tv), never a private one."""
    try:
        parts = urllib.parse.urlsplit(url) if isinstance(url, str) else None
        port = parts.port if parts else None
    except ValueError:
        return False
    name = host(url)
    return bool(parts and parts.scheme == 'https' and port is None and not parts.username and not parts.password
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
    return {'source_id': source_id, 'id': source_id, 'url': value['url'], 'name': label}


def station(identity, name, sources, presenter=None, end_policy=None):
    """A normalized station built only from an id, a name, allowed sources and, when given, the presenter setting
    ({enabled, budget: {every_tracks, max_seconds}}) and the end policy (stop or repeat)."""
    if not isinstance(sources, list) or not sources:
        raise ValueError('choose one or more sources')
    value = {'id': identity, 'name': name, 'sources': [source(s) for s in sources]}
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
SOURCE_KEYS = {'source_id', 'id', 'name', 'reference', 'url', 'kind'}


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
    return station_engine.normalize(definition)
