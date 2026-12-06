"""Stations that cross the network: the vocabulary the MCP service composes and the desktop accepts.

A station composed on the service, or received by the desktop over its link or a Play here link, uses only:

* `library` with a Jellyfin reference;
* `youtube-video` with a youtube.com or youtu.be link, or `twitch-channel` with a twitch.tv link.

Nothing else passes: no other stream URL, no resolver flag of the sender's choosing, no presenter clips (their
`audio` names a local file) and no presenter settings. The service and the desktop run this same code, and the
desktop also refuses any link to this machine or a private network (`non_public`). GTK-free.
"""
import ipaddress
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


def source(value):
    """The source in the app's vocabulary, rebuilt from the allowed fields; ValueError otherwise."""
    if not isinstance(value, dict):
        raise ValueError('each source is an object with a source_id')
    source_id = value.get('source_id')
    if source_id == 'library':
        if not isinstance(value.get('reference'), dict) or value.get('url'):
            raise ValueError('a library source needs a Jellyfin reference (from search_library)')
        return {'source_id': 'library', 'reference': value['reference']}
    if source_id not in LINK_HOSTS:
        raise ValueError('source_id is library, youtube-video or twitch-channel')
    url = value.get('url')
    try:
        parts = urllib.parse.urlsplit(url) if isinstance(url, str) else None
        port = parts.port if parts else None
    except ValueError:
        parts = port = None
    name = host(url)
    if (not parts or parts.scheme not in ('http', 'https') or port is not None or parts.username or parts.password
            or non_public(url) or not any(name == h or name.endswith('.' + h) for h in LINK_HOSTS[source_id])):
        raise ValueError('a %s source needs a public %s link' % (source_id, LINK_HOSTS[source_id][0]))
    label = value.get('name') if isinstance(value.get('name'), str) and value.get('name').strip() else NAMES[source_id]
    return {'source_id': source_id, 'id': source_id, 'url': url, 'kind': 'radio', 'resolver': True, 'name': label}


def station(identity, name, sources):
    """A normalized station built only from an id, a name and allowed sources."""
    if not isinstance(sources, list) or not sources:
        raise ValueError('choose one or more sources')
    return station_engine.normalize({'id': identity, 'name': name, 'sources': [source(s) for s in sources]})


def received(definition):
    """A station definition from the service (link or Play here), re-checked on this machine."""
    if not isinstance(definition, dict):
        raise ValueError('a station is an object')
    return station(definition.get('id'), definition.get('name'), definition.get('sources'))
