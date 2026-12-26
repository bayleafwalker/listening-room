"""The stations kept by the Listening Room service (what an assistant made over MCP), as this desktop sees them.

The service owns them. The desktop link keeps a copy in online-stations.json, pulled when the link comes up, when the
service says something changed, and every PULL_SECONDS; the session and the window only read it. Every definition is
checked against the shared vocabulary (remote_sources) before it is written and again when it is read, and one that
does not pass is left out alone. A pull that fails keeps the last copy. Nothing here starts playback.
"""
import json
import logging
import re
import threading
import time
import urllib.parse

import listening_hub as hub
import remote_sources
import station_engine

FILE = 'online-stations.json'
SEEN = 'online-seen.json'          # ids the listener opened or played here: the rest are marked New
PULL_SECONDS = 600
SETTLE_SECONDS = .5                # several changes at once are one pull
MAX_ONLINE = 200                   # the service's own limit (mcp_store.MAX_STATIONS)
MAX_BYTES = 8 * 1024 * 1024
IDENTITY = re.compile(r'svc-station-[0-9a-f]{16}')
log = logging.getLogger('listening-desktop-link')


def is_online(identity):
    return isinstance(identity, str) and bool(IDENTITY.fullmatch(identity))


def _entry(value):
    """One checked entry {'station', 'created', 'maker', 'revision'}, or None."""
    try:
        station = remote_sources.received(value['station'])
        if not is_online(station['id']):
            return None
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    created, maker, revision = value.get('created'), value.get('maker'), value.get('revision')
    return {'station': station,
            'created': created if isinstance(created, (int, float)) and not isinstance(created, bool) else None,
            'maker': hub.clean(maker)[:64] if isinstance(maker, str) else '',
            'revision': revision if isinstance(revision, str) and len(revision) <= 64 else ''}


def load(directory):
    """{'service', 'checked', 'ok', 'stations': [entry]} as last pulled, or None when nothing was ever pulled."""
    value = hub.load_json(directory / FILE, None)
    if not isinstance(value, dict):
        return None
    stations, seen = [], set()
    for item in (value.get('stations') if isinstance(value.get('stations'), list) else [])[:MAX_ONLINE]:
        entry = _entry(item) if isinstance(item, dict) else None
        if entry and entry['station']['id'] not in seen:
            seen.add(entry['station']['id'])
            stations.append(entry)
    checked = value.get('checked')
    return {'service': str(value.get('service') or ''), 'ok': value.get('ok') is True, 'stations': stations,
            'checked': checked if isinstance(checked, (int, float)) and not isinstance(checked, bool) else None}


def index(online, seen):
    """What a snapshot says of them: short rows only, never the definitions (a snapshot must stay small)."""
    if online is None:
        return None
    return {'ok': online['ok'], 'checked': online['checked'],
            'items': [{'id': entry['station']['id'], 'name': entry['station']['name'][:300],
                       'count': len(entry['station']['sources']), 'in_order': station_engine.in_order(entry['station']),
                       'created': entry['created'], 'maker': entry['maker'], 'revision': entry['revision'],
                       'new': entry['station']['id'] not in seen} for entry in online['stations']]}


def drop(directory, identity):
    """Leave one station out of the copy, after the service deleted it."""
    online = load(directory)
    if online is not None:
        online['stations'] = [entry for entry in online['stations'] if entry['station']['id'] != identity]
        hub.save_json(directory / FILE, online)


class Mirror:
    """Keeps the copy, on a thread of its own. `ask(path)` is one GET to the service: (HTTP status, answer); it
    raises ValueError or OSError when there is no answer. `service()` names the paired service, None when unpaired."""

    def __init__(self, directory, ask, service):
        self.directory, self.ask, self.service = directory, ask, service
        self.wanted = threading.Event()

    def start(self):
        threading.Thread(target=self.run, name='online-stations', daemon=True).start()

    def want(self):
        self.wanted.set()

    def run(self):
        while True:
            self.wanted.wait(PULL_SECONDS)
            time.sleep(SETTLE_SECONDS)
            self.wanted.clear()
            try:
                self.pull()
            except Exception as error:       # the link must live on, whatever a pull met
                log.info('online stations not updated (%s)', error.__class__.__name__)

    def pull(self):
        service, old = self.service(), load(self.directory)
        if service is None:
            if old is not None:              # unpaired: they are the service's, not this desktop's
                (self.directory / FILE).unlink(missing_ok=True)
            return
        if old is not None and old['service'] != service:
            old = None                       # paired with another service
        try:
            status, answer = self.ask('/desktop/stations')
            rows = answer.get('stations') if status == 200 else None
            if not isinstance(rows, list):
                raise ValueError('the service answered %s' % status)
            known = {entry['station']['id']: entry for entry in (old or {}).get('stations') or []}
            stations = []
            for row in rows[:MAX_ONLINE]:
                entry = self.fetched(row, known) if isinstance(row, dict) else None
                if entry:
                    stations.append(entry)
        except (OSError, ValueError) as error:
            log.info('online stations not updated: %s', error)
            if old is None:
                old = {'service': service, 'checked': None, 'stations': []}
            if old.get('ok') is not False:
                hub.save_json(self.directory / FILE, dict(old, ok=False))
            return
        value = {'service': service, 'checked': time.time(), 'ok': True, 'stations': stations}
        if len(json.dumps(value)) > MAX_BYTES:
            raise ValueError('more stations than this desktop keeps')
        hub.save_json(self.directory / FILE, value)

    def fetched(self, row, known):
        """The entry of one listed station: the copy when its revision did not change, else its definition asked for."""
        identity = row.get('id')
        if not is_online(identity):
            return None
        old = known.get(identity)
        if old and old['revision'] and old['revision'] == row.get('revision'):
            return dict(old, created=row.get('created'), maker=row.get('maker'))
        status, answer = self.ask('/desktop/play?' + urllib.parse.urlencode({'station': identity}))
        if status == 404 or status == 400:
            return None                      # deleted between the two questions
        if status != 200:
            raise ValueError('the service answered %s' % status)
        entry = _entry({'station': answer.get('station'), 'created': row.get('created'), 'maker': row.get('maker'),
                        'revision': row.get('revision')})
        return entry if entry and entry['station']['id'] == identity else None
